"""Isolated SQLite WAL decision ledger (T3 single-writer thread + read-only queries).

Matches the isolation precedent of ``freqtrade/llm/store.py``: separate from
``tradesv3.sqlite`` so ledger writes never contend with order accounting locks.
All writes go through one bounded ``queue.Queue`` owned by the writer thread.
When the queue is full the ledger never drops events silently; it raises
``LedgerOverflowError`` so the caller fails closed to HALT new quotes.
"""

from __future__ import annotations

import itertools
import json
import logging
import queue
import sqlite3
import threading
from collections.abc import Iterator, Mapping
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from freqtrade.wickcatch.core.engine import Admission, EngineConfig, EngineState, initial_state
from freqtrade.wickcatch.core.replay import (
    LEDGER_SCHEMA,
    SCHEMA_VERSION,
    LogRecord,
    canonical_json,
    decode_config,
    decode_event,
    decode_state,
    encode_config,
    encode_state,
    replay,
    sha256_of,
)


logger = logging.getLogger(__name__)

MAX_QUEUE_SIZE = 65536
BATCH_FLUSH_SECS = 0.1
MAX_EXPORT_ROWS = 50000


class LedgerOverflowError(RuntimeError):
    """Raised when the bounded ledger queue cannot accept another event without blocking."""


@dataclass(frozen=True, slots=True)
class _EventItem:
    seq: int
    run_id: str
    ts_ms: int
    symbol: str | None
    kind: str
    payload_json: str
    payload_sha256: str


@dataclass(frozen=True, slots=True)
class _AdmissionItem:
    symbol: str
    state: Admission
    changed_by: str
    ts_ms: int
    run_id: str
    future: Future[int]


@dataclass(frozen=True, slots=True)
class _CheckpointItem:
    seq: int
    run_id: str
    state_json: str
    sha256: str


@dataclass(frozen=True, slots=True)
class _RunItem:
    run_id: str
    engine_sha: str
    config_hash: str
    engine_config_json: str
    mode: str
    started_ms: int


_SENTINEL = object()


def _connect(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(path), check_same_thread=False)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute("PRAGMA busy_timeout=5000")
    con.row_factory = sqlite3.Row
    return con


def ledger_path_for_mode(user_data_dir: Path, mode: str) -> Path:
    if mode not in ("test", "dry_run", "live"):
        raise ValueError(f"invalid wick mode: {mode}")
    return user_data_dir / f"wick_ledger.{mode}.sqlite"


class WickLedger:
    """Single-writer append-only ledger with monotonic cross-restart ``seq``."""

    def __init__(self, path: Path, *, max_queue_size: int = MAX_QUEUE_SIZE) -> None:
        self.path = path
        self._queue: queue.Queue[Any] = queue.Queue(maxsize=max_queue_size)
        self._seq_lock = threading.Lock()
        self._closed = False
        con = _connect(path)
        try:
            con.executescript(LEDGER_SCHEMA)
            row = con.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM events").fetchone()
            start = int(row["m"]) + 1 if row is not None else 1
            con.commit()
        finally:
            con.close()
        self._seq_counter = itertools.count(start)
        self._head_seq = start - 1
        self._thread = threading.Thread(
            name="wick_ledger_writer", target=self._writer_loop, daemon=True
        )
        self._thread.start()

    @property
    def head_seq(self) -> int:
        with self._seq_lock:
            return self._head_seq

    def next_seq(self) -> int:
        with self._seq_lock:
            seq = next(self._seq_counter)
            self._head_seq = seq
            return seq

    def record_run(
        self,
        *,
        run_id: str,
        engine_sha: str,
        cfg: EngineConfig,
        mode: str,
        started_ms: int,
    ) -> None:
        cfg_json = encode_config(cfg)
        cfg_hash = sha256_of(json.loads(cfg_json))
        self._enqueue(_RunItem(run_id, engine_sha, cfg_hash, cfg_json, mode, started_ms))

    def append_event(
        self,
        *,
        run_id: str,
        ts_ms: int,
        symbol: str | None,
        kind: str,
        payload: Any,
        seq: int | None = None,
    ) -> tuple[int, str]:
        """Enqueue one event without blocking T1. Returns ``(seq, payload_json)``."""
        assigned = self.next_seq() if seq is None else seq
        payload_json = payload if isinstance(payload, str) else canonical_json(payload)
        digest = sha256_of(json.loads(payload_json))
        self._enqueue(_EventItem(assigned, run_id, ts_ms, symbol, kind, payload_json, digest))
        return assigned, payload_json

    def set_admission_sync(
        self,
        *,
        symbol: str,
        state: Admission,
        changed_by: str,
        ts_ms: int,
        run_id: str,
        timeout_s: float = 5.0,
    ) -> int:
        """Atomically update ``symbol_admission`` and append an ``ADMISSION`` event via T3."""
        fut: Future[int] = Future()
        self._enqueue(_AdmissionItem(symbol, state, changed_by, ts_ms, run_id, fut))
        return fut.result(timeout=timeout_s)

    def save_checkpoint(self, *, seq: int, run_id: str, state: EngineState) -> None:
        state_json = encode_state(state)
        self._enqueue(_CheckpointItem(seq, run_id, state_json, sha256_of(json.loads(state_json))))

    def flush(self, timeout_s: float = 5.0) -> None:
        fut: Future[None] = Future()
        self._queue.put(fut, timeout=timeout_s)
        fut.result(timeout=timeout_s)

    def close(self, timeout_s: float = 5.0) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._queue.put(_SENTINEL, timeout=timeout_s)
        except queue.Full:
            logger.error("Wick ledger queue full during shutdown; forcing close")
        self._thread.join(timeout=timeout_s)

    def _enqueue(self, item: Any) -> None:
        if self._closed:
            raise LedgerOverflowError("ledger is closed")
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            raise LedgerOverflowError("wick ledger queue reached bounded capacity") from None

    def _writer_loop(self) -> None:
        con = _connect(self.path)
        try:
            stop = False
            while not stop:
                batch: list[Any] = []
                try:
                    first = self._queue.get(timeout=BATCH_FLUSH_SECS)
                except queue.Empty:
                    continue
                if first is _SENTINEL:
                    break
                batch.append(first)
                while len(batch) < 512:
                    try:
                        nxt = self._queue.get_nowait()
                    except queue.Empty:
                        break
                    if nxt is _SENTINEL:
                        stop = True
                        break
                    batch.append(nxt)
                self._commit_batch(con, batch)
        finally:
            con.close()

    def _commit_batch(self, con: sqlite3.Connection, batch: list[Any]) -> None:  # noqa: C901
        futures: list[tuple[Future[Any], Any]] = []
        try:
            with con:
                for item in batch:
                    if isinstance(item, _RunItem):
                        con.execute(
                            "INSERT OR REPLACE INTO runs (run_id, engine_sha, config_hash, "
                            "engine_config_json, mode, started_ms) VALUES (?, ?, ?, ?, ?, ?)",
                            (
                                item.run_id,
                                item.engine_sha,
                                item.config_hash,
                                item.engine_config_json,
                                item.mode,
                                item.started_ms,
                            ),
                        )
                    elif isinstance(item, _EventItem):
                        con.execute(
                            "INSERT INTO events "
                            "(seq, run_id, ts_ms, symbol, kind, payload_json, payload_sha256) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (
                                item.seq,
                                item.run_id,
                                item.ts_ms,
                                item.symbol,
                                item.kind,
                                item.payload_json,
                                item.payload_sha256,
                            ),
                        )
                    elif isinstance(item, _CheckpointItem):
                        con.execute(
                            "INSERT OR REPLACE INTO learner_checkpoints "
                            "(seq, run_id, state_json, sha256) VALUES (?, ?, ?, ?)",
                            (item.seq, item.run_id, item.state_json, item.sha256),
                        )
                    elif isinstance(item, _AdmissionItem):
                        seq = self.next_seq()
                        payload = canonical_json(
                            {
                                "symbol": item.symbol,
                                "state": item.state.value,
                                "changed_by": item.changed_by,
                            }
                        )
                        digest = sha256_of(json.loads(payload))
                        con.execute(
                            "INSERT INTO symbol_admission (symbol, state, changed_seq, changed_by) "
                            "VALUES (?, ?, ?, ?) "
                            "ON CONFLICT(symbol) DO UPDATE SET "
                            "state=excluded.state, changed_seq=excluded.changed_seq, "
                            "changed_by=excluded.changed_by",
                            (item.symbol, item.state.value, seq, item.changed_by),
                        )
                        con.execute(
                            "INSERT INTO events "
                            "(seq, run_id, ts_ms, symbol, kind, payload_json, payload_sha256) "
                            "VALUES (?, ?, ?, ?, 'ADMISSION', ?, ?)",
                            (seq, item.run_id, item.ts_ms, item.symbol, payload, digest),
                        )
                        futures.append((item.future, seq))
                    elif isinstance(item, Future):
                        futures.append((item, None))
        except Exception as exc:
            logger.exception("Wick ledger batch commit failed")
            for item in batch:
                if isinstance(item, _AdmissionItem) and not item.future.done():
                    item.future.set_exception(exc)
                elif isinstance(item, Future) and not item.done():
                    item.set_exception(exc)
            return
        for fut, val in futures:
            if not fut.done():
                fut.set_result(val)

    def reader(self) -> WickLedgerReader:
        return WickLedgerReader(self.path)


class WickLedgerReader:
    """Read-only projection and replay helper (usable from webserver mode when rpc is None)."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def exists(self) -> bool:
        return self.path.exists()

    def _open(self) -> sqlite3.Connection:
        return _connect(self.path, readonly=True)

    def load_admissions(self) -> dict[str, Admission]:
        if not self.exists():
            return {}
        con = self._open()
        try:
            rows = con.execute("SELECT symbol, state FROM symbol_admission").fetchall()
            return {str(r["symbol"]): Admission(str(r["state"])) for r in rows}
        finally:
            con.close()

    def load_latest_checkpoint(self, run_id: str | None = None) -> tuple[int, EngineState] | None:
        if not self.exists():
            return None
        con = self._open()
        try:
            if run_id is None:
                row = con.execute(
                    "SELECT seq, state_json FROM learner_checkpoints ORDER BY seq DESC LIMIT 1"
                ).fetchone()
            else:
                row = con.execute(
                    "SELECT seq, state_json FROM learner_checkpoints "
                    "WHERE run_id = ? ORDER BY seq DESC LIMIT 1",
                    (run_id,),
                ).fetchone()
            if row is None:
                return None
            return int(row["seq"]), decode_state(str(row["state_json"]))
        finally:
            con.close()

    def load_run_start_state(self, run_id: str, cfg: EngineConfig, first_seq: int) -> EngineState:
        """Load starting checkpoint for ``run_id`` at ``seq <= first_seq`` (else empty state)."""
        if not self.exists():
            return initial_state(run_id, cfg)
        con = self._open()
        try:
            row = con.execute(
                "SELECT state_json FROM learner_checkpoints "
                "WHERE run_id = ? AND seq <= ? ORDER BY seq DESC LIMIT 1",
                (run_id, first_seq),
            ).fetchone()
            return (
                decode_state(str(row["state_json"]))
                if row is not None
                else initial_state(run_id, cfg)
            )
        finally:
            con.close()

    def load_tail_state_events(self, after_seq: int) -> list[tuple[int, str, Any]]:
        """Return ordered (seq, kind, event) for BAR_CLOSED/LABEL after after_seq."""
        if not self.exists():
            return []
        con = self._open()
        try:
            rows = con.execute(
                "SELECT seq, kind, payload_json FROM events "
                "WHERE seq > ? AND kind IN ('BAR_CLOSED', 'LABEL') ORDER BY seq ASC",
                (after_seq,),
            ).fetchall()
            return [
                (
                    int(r["seq"]),
                    str(r["kind"]),
                    decode_event(str(r["kind"]), json.loads(str(r["payload_json"]))),
                )
                for r in rows
            ]
        finally:
            con.close()

    def list_events(
        self, *, after_seq: int = 0, limit: int = 500
    ) -> tuple[list[dict[str, Any]], int]:
        if not self.exists():
            return [], 0
        clamped = max(1, min(limit, 5000))
        con = self._open()
        try:
            head_row = con.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM events").fetchone()
            head = int(head_row["m"]) if head_row is not None else 0
            rows = con.execute(
                "SELECT seq, run_id, ts_ms, symbol, kind, payload_json "
                "FROM events WHERE seq > ? ORDER BY seq ASC LIMIT ?",
                (after_seq, clamped),
            ).fetchall()
        finally:
            con.close()
        items = [
            {
                "kind": "event",
                "seq": int(r["seq"]),
                "run_id": str(r["run_id"]),
                "ts_ms": int(r["ts_ms"]),
                "symbol": r["symbol"],
                "event_kind": str(r["kind"]),
                "payload": json.loads(str(r["payload_json"])),
            }
            for r in rows
        ]
        return items, head

    def list_episodes(
        self,
        *,
        symbols: list[str] | None = None,
        regimes: list[str] | None = None,
        outcomes: list[str] | None = None,
        mode: str | None = None,
        from_ms: int | None = None,
        to_ms: int | None = None,
        cursor: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        if not self.exists():
            return {"items": [], "next_cursor": None, "total": 0}
        con = self._open()
        try:
            rows = self._build_episode_rows(con)
        finally:
            con.close()
        filtered = [
            r
            for r in rows
            if _matches_filter(
                r,
                symbols=symbols,
                regimes=regimes,
                outcomes=outcomes,
                mode=mode,
                from_ms=from_ms,
                to_ms=to_ms,
            )
        ]
        total = len(filtered)
        cursor_seq = int(cursor) if cursor and cursor.isdigit() else None
        if cursor_seq is not None:
            filtered = [r for r in filtered if r["origin_seq"] < cursor_seq]
        page_size = max(1, min(limit, 500))
        page = filtered[:page_size]
        next_cursor = str(page[-1]["origin_seq"]) if len(filtered) > page_size else None
        return {"items": page, "next_cursor": next_cursor, "total": total}

    def get_episode(self, episode_id: str) -> dict[str, Any] | None:
        if not self.exists():
            return None
        con = self._open()
        try:
            rows = self._build_episode_rows(con)
            match = next((r for r in rows if r["episode_id"] == episode_id), None)
            if match is None:
                return None
            ev_rows = con.execute(
                "SELECT seq, run_id, ts_ms, symbol, kind, payload_json FROM events "
                "WHERE json_extract(payload_json, '$.episode_id') = ? OR seq = ? "
                "ORDER BY seq ASC",
                (episode_id, match["origin_seq"]),
            ).fetchall()
            events = []
            snapshot: dict[str, Any] = {}
            for r in ev_rows:
                payload = json.loads(str(r["payload_json"]))
                events.append(
                    {
                        "kind": "event",
                        "seq": int(r["seq"]),
                        "run_id": str(r["run_id"]),
                        "ts_ms": int(r["ts_ms"]),
                        "symbol": r["symbol"],
                        "event_kind": str(r["kind"]),
                        "payload": payload,
                    }
                )
                if str(r["kind"]) == "DECISION":
                    snapshot = payload
            return {"row": match, "events": events, "snapshot": snapshot}
        finally:
            con.close()

    def iter_export_jsonl(self, filt: Mapping[str, Any]) -> Iterator[str]:
        """Yield NDJSON lines: schema header followed by raw engine/decision records."""
        if not self.exists():
            yield (
                canonical_json({"schema_version": SCHEMA_VERSION, "count": 0, "filter": dict(filt)})
                + "\n"
            )
            return
        con = self._open()
        try:
            run_row = con.execute(
                "SELECT run_id, engine_config_json, config_hash, mode FROM runs "
                "ORDER BY started_ms DESC LIMIT 1"
            ).fetchone()
            if run_row is None:
                yield (
                    canonical_json(
                        {"schema_version": SCHEMA_VERSION, "count": 0, "filter": dict(filt)}
                    )
                    + "\n"
                )
                return
            run_id = str(run_row["run_id"])
            cfg = decode_config(str(run_row["engine_config_json"]))
            ev_rows = con.execute(
                "SELECT seq, kind, payload_json FROM events WHERE run_id = ? "
                "ORDER BY seq ASC LIMIT ?",
                (run_id, MAX_EXPORT_ROWS + 1),
            ).fetchall()
            if len(ev_rows) > MAX_EXPORT_ROWS:
                raise ValueError(f"export exceeds limit of {MAX_EXPORT_ROWS} rows")
            first_seq = int(ev_rows[0]["seq"]) if ev_rows else 0
            start_state = self.load_run_start_state(run_id, cfg, first_seq)
            header = {
                "schema_version": SCHEMA_VERSION,
                "run_id": run_id,
                "config_hash": str(run_row["config_hash"]),
                "mode": str(run_row["mode"]),
                "filter": dict(filt),
                "count": len(ev_rows),
                "engine_config": json.loads(encode_config(cfg)),
                "initial_state": json.loads(encode_state(start_state)),
            }
            yield canonical_json(header) + "\n"
            for r in ev_rows:
                yield (
                    canonical_json(
                        {
                            "seq": int(r["seq"]),
                            "kind": str(r["kind"]),
                            "payload": json.loads(str(r["payload_json"])),
                        }
                    )
                    + "\n"
                )
        finally:
            con.close()

    def run_replay(self, filt: Mapping[str, Any]) -> dict[str, Any]:
        del filt
        if not self.exists():
            return {"total": 0, "identical": 0, "diverged": 0, "first_diverged_episode_id": None}
        con = self._open()
        try:
            run_row = con.execute(
                "SELECT run_id, engine_config_json FROM runs ORDER BY started_ms DESC LIMIT 1"
            ).fetchone()
            if run_row is None:
                return {
                    "total": 0,
                    "identical": 0,
                    "diverged": 0,
                    "first_diverged_episode_id": None,
                }
            run_id = str(run_row["run_id"])
            cfg = decode_config(str(run_row["engine_config_json"]))
            ev_rows = con.execute(
                "SELECT seq, symbol, kind, payload_json FROM events "
                "WHERE run_id = ? ORDER BY seq ASC",
                (run_id,),
            ).fetchall()
        finally:
            con.close()
        recs = [LogRecord(int(r["seq"]), str(r["kind"]), str(r["payload_json"])) for r in ev_rows]
        first_seq = recs[0].seq if recs else 0
        start_state = self.load_run_start_state(run_id, cfg, first_seq)
        res = replay(recs, start_state, cfg)
        first_ep: str | None = None
        if res.first_mismatch_seq is not None:
            first_ep = f"{run_id}:*:{res.first_mismatch_seq}"
        return {
            "total": res.decisions,
            "identical": res.matched,
            "diverged": res.decisions - res.matched,
            "first_diverged_episode_id": first_ep,
        }

    def _build_episode_rows(self, con: sqlite3.Connection) -> list[dict[str, Any]]:  # noqa: C901
        run_modes = {
            str(r["run_id"]): str(r["mode"])
            for r in con.execute("SELECT run_id, mode FROM runs").fetchall()
        }
        ev_rows = con.execute(
            "SELECT seq, run_id, ts_ms, symbol, kind, payload_json FROM events ORDER BY seq ASC"
        ).fetchall()
        episodes: dict[str, dict[str, Any]] = {}
        for r in ev_rows:
            seq = int(r["seq"])
            run_id = str(r["run_id"])
            ts_ms = int(r["ts_ms"])
            kind = str(r["kind"])
            payload = json.loads(str(r["payload_json"]))
            mode = run_modes.get(run_id, "dry_run")
            if kind == "DECISION":
                out = payload.get("output") or {}
                tiers = {int(t["tier"]): t for t in out.get("tiers") or []}
                for q in out.get("quotes") or []:
                    sym = str(q["symbol"])
                    gate = str(q["gate"])
                    ep_id = q.get("episode_id") or f"{run_id}:{sym}:{seq}"
                    tier_idx = q.get("tier")
                    tv = tiers.get(int(tier_idx)) if tier_idx is not None else None
                    ev_lcb = tv.get("ev_lcb") if tv else None
                    if ep_id not in episodes:
                        episodes[ep_id] = {
                            "episode_id": ep_id,
                            "origin_seq": seq,
                            "ts_ms": ts_ms,
                            "symbol": sym,
                            "mode": mode,
                            "regime": None,
                            "outcome": "OPEN" if gate == "ELIGIBLE" else "REJECTED",
                            "gate_reason": gate,
                            "p_lcb": tv.get("p_lcb") if tv else None,
                            "ev_lcb_bps": float(ev_lcb) * 10000.0 if ev_lcb is not None else None,
                            "rho_venue": None,
                            "result_bps": None,
                            "approval_channel": None,
                        }
            elif kind == "APPROVAL":
                ep_id = str(payload.get("episode_id") or "")
                ep = episodes.get(ep_id)
                if ep is not None:
                    status = str(payload.get("status") or "")
                    if payload.get("channel"):
                        ep["approval_channel"] = str(payload["channel"])
                    if status == "rejected":
                        ep["outcome"] = "APPROVAL_REJECTED"
                    elif status in ("expired", "voided_by_halt", "failed"):
                        ep["outcome"] = "APPROVAL_EXPIRED"
            elif kind == "TRANSITION":
                ep_id = str(payload.get("episode_id") or "")
                ep = episodes.get(ep_id)
                if ep is not None:
                    nxt = str(payload.get("next_state") or "")
                    if nxt == "HALTED":
                        ep["outcome"] = "HALTED"
                    elif str(payload.get("event") or "") == "QUOTE_CANCELED":
                        ep["outcome"] = "UNFILLED"
            elif kind == "FILL":
                ep_id = str(payload.get("episode_id") or "")
                ep = episodes.get(ep_id)
                if ep is not None and payload.get("result_bps") is not None:
                    bps = float(payload["result_bps"])
                    ep["result_bps"] = bps
                    ep["outcome"] = "EXITED_PROFIT" if bps >= 0.0 else "EXITED_LOSS"
            elif kind == "LABEL":
                for lot in payload.get("lots") or []:
                    audit = lot.get("audit") or {}
                    ep_id = str(audit.get("episode_id") or "")
                    ep = episodes.get(ep_id)
                    if ep is not None:
                        ep["regime"] = str(lot.get("regime"))
                        r_local = audit.get("r_local")
                        r_ref = audit.get("r_ref")
                        if r_local and r_ref is not None:
                            ep["rho_venue"] = float(r_ref) / float(r_local)
        return sorted(episodes.values(), key=lambda x: x["origin_seq"], reverse=True)


def _matches_filter(
    row: Mapping[str, Any],
    *,
    symbols: list[str] | None,
    regimes: list[str] | None,
    outcomes: list[str] | None,
    mode: str | None,
    from_ms: int | None,
    to_ms: int | None,
) -> bool:
    if symbols and row["symbol"] not in symbols:
        return False
    if regimes and row["regime"] not in regimes:
        return False
    if outcomes and row["outcome"] not in outcomes:
        return False
    if mode and row["mode"] != mode:
        return False
    if from_ms is not None and int(row["ts_ms"]) < from_ms:
        return False
    return not (to_ms is not None and int(row["ts_ms"]) > to_ms)
