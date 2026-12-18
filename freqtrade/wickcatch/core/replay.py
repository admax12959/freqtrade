"""Canonical event codec and bit-exact decision replay.

Usage: ``python -m wick_catch.replay <ledger.sqlite | export.jsonl>``

Ledger rows (``events`` table) or JSONL lines carry ``seq``, ``kind`` and a
canonical JSON payload. Engine-relevant kinds are BAR_CLOSED, LABEL and
DECISION; every other kind is audit-only and skipped. A DECISION payload holds
the ``input`` (a Decide event) and the ``output_sha256`` of the Decision the
engine produced live. Replay feeds the same events to ``engine.step`` and
compares hashes.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import sqlite3
import sys
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from .attribution import WickRegime
from .engine import (
    Admission,
    Decide,
    Decision,
    EngineBootState,
    EngineConfig,
    EngineState,
    Event,
    LabelBatch,
    LotLabel,
    SlotSnapshot,
    TierStats,
    WindowClosed,
    initial_state,
    make_state,
    step,
)
from .fsm import StrategyState
from .prob_model import BetaPosterior, BudgetConfig


SCHEMA_VERSION = 1
KIND_OF = {WindowClosed: "BAR_CLOSED", LabelBatch: "LABEL", Decide: "DECISION"}

# Single definition of the decision ledger, shared by the freqtrade adapter (writer) and replay (reader).
# ``events`` is the only fact table; the views are read-only projections for the UI and exports.
LEDGER_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    engine_sha TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    engine_config_json TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('test', 'dry_run', 'live')),
    started_ms INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL,
    ts_ms INTEGER NOT NULL,
    symbol TEXT,
    kind TEXT NOT NULL CHECK (kind IN ('BAR_CLOSED', 'REF_SNAPSHOT', 'DECISION', 'TRANSITION', 'ORDER',
                                       'FILL', 'LABEL', 'ADMISSION', 'HALT', 'METRIC', 'APPROVAL')),
    payload_json TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_kind_seq ON events (kind, seq);
CREATE INDEX IF NOT EXISTS events_symbol_seq ON events (symbol, seq);
CREATE INDEX IF NOT EXISTS events_episode ON events (json_extract(payload_json, '$.episode_id'));
CREATE TABLE IF NOT EXISTS symbol_admission (
    symbol TEXT PRIMARY KEY,
    state TEXT NOT NULL CHECK (state IN ('OPEN', 'DRAINING')),
    changed_seq INTEGER NOT NULL,
    changed_by TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS learner_checkpoints (
    seq INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL,
    state_json TEXT NOT NULL,
    sha256 TEXT NOT NULL
);
CREATE VIEW IF NOT EXISTS fsm_transitions AS
    SELECT seq, run_id, ts_ms, symbol,
           json_extract(payload_json, '$.episode_id') AS episode_id,
           json_extract(payload_json, '$.prev_state') AS prev_state,
           json_extract(payload_json, '$.event') AS event,
           json_extract(payload_json, '$.next_state') AS next_state,
           json_extract(payload_json, '$.reason') AS reason
    FROM events WHERE kind = 'TRANSITION';
CREATE VIEW IF NOT EXISTS execution_records AS
    SELECT seq, run_id, ts_ms, symbol, kind,
           json_extract(payload_json, '$.episode_id') AS episode_id,
           json_extract(payload_json, '$.ft_order_id') AS ft_order_id,
           json_extract(payload_json, '$.side') AS side,
           json_extract(payload_json, '$.tier') AS tier,
           json_extract(payload_json, '$.price') AS price,
           json_extract(payload_json, '$.qty') AS qty,
           json_extract(payload_json, '$.fee') AS fee,
           json_extract(payload_json, '$.status') AS status
    FROM events WHERE kind IN ('ORDER', 'FILL');
CREATE VIEW IF NOT EXISTS decision_snapshots AS
    SELECT e.seq, e.run_id, e.ts_ms,
           json_extract(q.value, '$.symbol') AS symbol,
           json_extract(q.value, '$.gate') AS gate_reason,
           json_extract(q.value, '$.sigma_hat') AS sigma_hat,
           json_extract(q.value, '$.tier') AS tier,
           json_extract(q.value, '$.limit_price') AS rung_price,
           json_extract(q.value, '$.notional') AS alloc,
           json_extract(e.payload_json, '$.input.equity') AS equity,
           json_extract(e.payload_json, '$.output.z_quantiles') AS z_quantiles_json,
           json_extract(e.payload_json, '$.output.tiers') AS tiers_json
    FROM events e, json_each(e.payload_json, '$.output.quotes') q
    WHERE e.kind = 'DECISION';
CREATE VIEW IF NOT EXISTS wick_events AS
    SELECT e.seq, e.run_id, e.ts_ms,
           json_extract(e.payload_json, '$.tier') AS tier,
           json_extract(l.value, '$.audit.symbol') AS symbol,
           json_extract(l.value, '$.audit.episode_id') AS episode_id,
           json_extract(l.value, '$.audit.r_local') AS r_local,
           json_extract(l.value, '$.audit.r_ref') AS r_ref,
           json_extract(l.value, '$.audit.breadth') AS breadth,
           json_extract(l.value, '$.audit.major_z') AS major_z,
           json_extract(l.value, '$.half_life_s') AS half_life,
           json_extract(l.value, '$.audit.end_ratio') AS end_ratio,
           json_extract(l.value, '$.regime') AS regime,
           json_extract(l.value, '$.audit.reason_code') AS reason_code,
           json_extract(l.value, '$.gross') AS gross
    FROM events e, json_each(e.payload_json, '$.lots') l
    WHERE e.kind = 'LABEL';
"""


def to_jsonable(obj: Any) -> Any:
    if isinstance(obj, Enum):
        return obj.value
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_jsonable(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, Mapping):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (tuple, list)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, float) and math.isnan(obj):
        raise ValueError("NaN is not representable in the ledger")
    return obj


def canonical_json(obj: Any) -> str:
    """repr floats, sorted keys, no whitespace: identical bytes for identical values."""
    return json.dumps(to_jsonable(obj), sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha256_of(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode()).hexdigest()


# ---- decoding ---------------------------------------------------------------


def decode_event(kind: str, payload: Mapping[str, Any]) -> Event:
    if kind == "BAR_CLOSED":
        return WindowClosed(payload["symbol"], float(payload["drawdown"]), float(payload["window_return"]))
    if kind == "LABEL":
        lots = tuple(
            LotLabel(WickRegime(x["regime"]), float(x["gross"]),
                     None if x["half_life_s"] is None else float(x["half_life_s"]))
            for x in payload["lots"]
        )
        return LabelBatch(int(payload["seq"]), int(payload["tier"]), int(payload["n_symbols"]), lots)
    if kind == "DECISION":
        d = payload["input"]
        slots = tuple(
            SlotSnapshot(
                s["symbol"], StrategyState(s["lifecycle"]), Admission(s["admission"]), bool(s["input_fresh"]),
                float(s["ref_price"]), float(s["committed_notional"]), float(s["committed_tail"]),
                float(s["min_notional"]), bool(s.get("pending_approval", False)),
            )
            for s in d["slots"]
        )
        return Decide(float(d["equity"]), EngineBootState(d["boot"]), slots)
    raise ValueError(f"not an engine event kind: {kind}")


def encode_event(event: Event, output: Decision | None = None) -> tuple[str, str]:
    """(kind, canonical payload). DECISION payloads carry the input, the live output and its sha256."""
    kind = KIND_OF[type(event)]
    if kind == "DECISION":
        if output is None:
            raise ValueError("DECISION events must record the live output")
        return kind, canonical_json({"input": event, "output": output, "output_sha256": sha256_of(output)})
    return kind, canonical_json(event)


def encode_state(state: EngineState) -> str:
    return canonical_json(state)


def decode_state(text: str) -> EngineState:
    d = json.loads(text)
    tiers = tuple(
        TierStats(
            BetaPosterior(float(t["posterior"]["alpha"]), float(t["posterior"]["beta"])),
            float(t["mu_sum"]), int(t["mu_count"]), float(t["loss_sum"]), int(t["loss_count"]),
            float(t["half_life_sum"]), int(t["half_life_count"]),
        )
        for t in d["tiers"]
    )
    returns = {k: [float(x) for x in v] for k, v in d["returns"].items()}
    return make_state(d["run_id"], returns, [float(x) for x in d["z_fifo"]], tiers)


def encode_config(cfg: EngineConfig) -> str:
    return canonical_json(cfg)


def decode_config(text: str) -> EngineConfig:
    d = json.loads(text)
    d["alphas"] = tuple(d["alphas"])
    d["trail_tiers"] = tuple(tuple(x) for x in d["trail_tiers"])
    d["budget"] = BudgetConfig(**d["budget"])
    return EngineConfig(**d)


# ---- replay -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LogRecord:
    seq: int
    kind: str
    payload: str


@dataclass(frozen=True, slots=True)
class ReplayResult:
    events: int
    decisions: int
    matched: int
    first_mismatch_seq: int | None

    @property
    def ok(self) -> bool:
        return self.decisions == self.matched


def replay(records: Iterable[LogRecord], state: EngineState, cfg: EngineConfig) -> ReplayResult:
    events = decisions = matched = 0
    first_mismatch = None
    last_seq = None
    for rec in records:
        if last_seq is not None and rec.seq <= last_seq:
            raise ValueError(f"records must be strictly increasing in seq (got {rec.seq} after {last_seq})")
        last_seq = rec.seq
        if rec.kind not in ("BAR_CLOSED", "LABEL", "DECISION"):
            continue
        payload = json.loads(rec.payload)
        if rec.kind == "LABEL" and payload["seq"] != rec.seq:
            raise ValueError(f"LABEL payload seq {payload['seq']} differs from record seq {rec.seq}")
        state, decision = step(state, decode_event(rec.kind, payload), cfg)
        events += 1
        if rec.kind == "DECISION":
            decisions += 1
            if sha256_of(decision) == payload["output_sha256"]:
                matched += 1
            elif first_mismatch is None:
                first_mismatch = rec.seq
    return ReplayResult(events, decisions, matched, first_mismatch)


def read_jsonl(path: Path) -> tuple[EngineState, EngineConfig, Iterator[LogRecord]]:
    """First line is a header: schema_version, engine_config, initial_state."""
    lines = path.read_text().splitlines()
    header = json.loads(lines[0])
    if header.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("unsupported schema_version")
    cfg = decode_config(json.dumps(header["engine_config"]))
    state = decode_state(json.dumps(header["initial_state"]))
    recs = (LogRecord(int(d["seq"]), d["kind"], canonical_json(d["payload"])) for d in map(json.loads, lines[1:]))
    return state, cfg, recs


def read_ledger(path: Path, run_id: str | None = None) -> tuple[EngineState, EngineConfig, list[LogRecord]]:
    """One run of a ledger: its config from ``runs``, its start state from the latest checkpoint before it."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        row = con.execute(
            "SELECT run_id, engine_config_json FROM runs WHERE (? IS NULL OR run_id = ?) "
            "ORDER BY started_ms DESC LIMIT 1", (run_id, run_id)).fetchone()
        if row is None:
            raise ValueError("no run found in ledger")
        rid, cfg_json = row
        recs = [LogRecord(s, k, p) for s, k, p in con.execute(
            "SELECT seq, kind, payload_json FROM events WHERE run_id = ? ORDER BY seq", (rid,))]
        first = recs[0].seq if recs else 0
        ck = con.execute("SELECT state_json FROM learner_checkpoints WHERE run_id = ? AND seq <= ? "
                         "ORDER BY seq DESC LIMIT 1", (rid, first)).fetchone()
    finally:
        con.close()
    cfg = decode_config(cfg_json)
    state = decode_state(ck[0]) if ck else initial_state(rid, cfg)
    return state, cfg, recs


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python -m wick_catch.replay <ledger.sqlite | export.jsonl>")
        return 2
    path = Path(args[0])
    state, cfg, recs = read_jsonl(path) if path.suffix == ".jsonl" else read_ledger(path)
    res = replay(recs, state, cfg)
    print(f"events={res.events} decisions={res.decisions} matched={res.matched} "
          f"first_mismatch_seq={res.first_mismatch_seq} verdict={'MATCH' if res.ok else 'MISMATCH'}")
    return 0 if res.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
