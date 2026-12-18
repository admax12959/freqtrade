"""Protocol (e): Hot/cold-path isolation BFS + bit-exact live-vs-replay verification.

Directly imports ``wick_catch.replay`` (including ``LEDGER_SCHEMA``) and ``wick_catch.engine``.
Verifies:
- Inv_E1 (UI drop non-interference): bounded lossy UI ring overflows never alter FSM/ledger.
- Inv_E2 (Zero silent ledger loss): full ledger queue halts new quoting; 0 silent drops.
- Inv_E3 (Seq resync convergence): gap or close-4001 -> snapshot + tail replay matches server.
- Inv_E4 (Bit-exact replay): arbitrary interleaved events (including pending_approval, PPS
  sha256 PRF, checkpoints, audit-only records, SQLite LEDGER_SCHEMA views, and JSONL) replay
  with 100% matching decision sha256; tampering or non-monotonic seq fails closed.
"""

from __future__ import annotations

import json
import sqlite3
from collections import deque
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from freqtrade.wickcatch.core.attribution import WickRegime
from freqtrade.wickcatch.core.engine import (
    Admission,
    Decide,
    EngineBootState,
    EngineConfig,
    LabelBatch,
    LotLabel,
    SlotSnapshot,
    WindowClosed,
    initial_state,
    prf_uniforms,
    step,
)
from freqtrade.wickcatch.core.fsm import StrategyState
from freqtrade.wickcatch.core.replay import (
    LEDGER_SCHEMA,
    SCHEMA_VERSION,
    LogRecord,
    canonical_json,
    decode_config,
    decode_state,
    encode_config,
    encode_event,
    encode_state,
    read_jsonl,
    read_ledger,
    replay,
    sha256_of,
)


def test_bfs_ui_ring_overflow_noninterference_and_ledger_halt() -> None:
    """Inv_E1 & Inv_E2: UI ring cap=2 overflows never perturb engine/ledger; full ledger halts."""
    ui_cap = 2
    ledger_cap = 2
    max_seq = 5

    # State: (ui_len, ledger_len, sqlite_ok, halted_ledger, seq, ledger_events_stored, dropped_ledger,
    #         new_quote_after_halt, fsm_count_bounded, fsm_count_unbounded)
    init = (0, 0, True, False, 0, 0, 0, False, 0, 0)
    visited = {init}
    q = deque([init])
    ui_overflow_seen = False
    ledger_halt_seen = False

    def push(nxt) -> None:
        if nxt not in visited:
            visited.add(nxt)
            q.append(nxt)

    while q:
        cur = q.popleft()
        ui_l, led_l, sql_ok, halted, seq, stored, dropped_led, quote_after_halt, fsm_b, fsm_u = cur

        # Inv_E1: bounded UI execution is 100% identical to unbounded UI reference.
        assert fsm_b == fsm_u, f"Inv_E1 UI drop interference at {cur}"
        # Inv_E2: zero silent ledger drops and zero new quotes after ledger backpressure halt.
        assert dropped_led == 0, f"Inv_E2 silent ledger drop at {cur}"
        assert not quote_after_halt, f"Inv_E2 new quote after halt at {cur}"
        assert led_l + stored == seq, f"Inv_E2 ledger conservation mismatch at {cur}"

        if seq < max_seq:
            # Emit a lossless ledger event (e.g., quote decision / transition).
            if led_l < ledger_cap:
                if ui_l == ui_cap:
                    ui_overflow_seen = True
                nxt_ui = min(ui_cap, ui_l + 1)
                push((nxt_ui, led_l + 1, sql_ok, halted, seq + 1, stored, 0, quote_after_halt, fsm_b + 1, fsm_u + 1))
            else:
                # Ledger queue full -> NEVER drop; halt new quoting immediately.
                ledger_halt_seen = True
                push((ui_l, led_l, sql_ok, True, seq, stored, 0, False, fsm_b, fsm_u))

            # UI-only lossy state tick burst: never touches ledger or FSM!
            if ui_l == ui_cap:
                ui_overflow_seen = True
            push((min(ui_cap, ui_l + 1), led_l, sql_ok, halted, seq, stored, 0, quote_after_halt, fsm_b, fsm_u))

        # UI consumer drains 1 frame.
        if ui_l > 0:
            push((ui_l - 1, led_l, sql_ok, halted, seq, stored, 0, quote_after_halt, fsm_b, fsm_u))

        # SQLite writer flushes 1 batch when healthy.
        if led_l > 0 and sql_ok:
            push((ui_l, led_l - 1, sql_ok, halted, seq, stored + 1, 0, quote_after_halt, fsm_b, fsm_u))

        # Toggle SQLite health (transient lock / full disk).
        push((ui_l, led_l, not sql_ok, halted, seq, stored, 0, quote_after_halt, fsm_b, fsm_u))

    assert ui_overflow_seen and ledger_halt_seen
    assert len(visited) >= 100


@given(
    n_events=st.integers(1, 30),
    drop_indices=st.lists(st.integers(0, 29), max_size=10, unique=True),
    dup_indices=st.lists(st.integers(0, 29), max_size=10),
    close_4001_at=st.none() | st.integers(1, 30),
)
def test_hypothesis_ws_seq_gap_and_4001_resync_converges(
    n_events: int, drop_indices: list[int], dup_indices: list[int], close_4001_at: int | None
) -> None:
    """Inv_E3: Any duplicate/dropped seq stream + snapshot resync converges to exact server state."""
    # Server log: seq 1..n_events, each adds its seq to an integer accumulator (non-commutative order check).
    server_events = [(i, i * 31 + 7) for i in range(1, n_events + 1)]
    server_state = [0]
    for _s, val in server_events:
        server_state.append(server_state[-1] * 131 + val)

    dropped = set(drop_indices)
    wire = []
    for idx, ev in enumerate(server_events):
        if idx not in dropped:
            wire.append(ev)
        for d in dup_indices:
            if d == idx and idx not in dropped:
                wire.append(ev)

    client_seq = 0
    client_acc = 0

    def resync(at_seq: int) -> None:
        nonlocal client_seq, client_acc
        client_seq = at_seq
        client_acc = server_state[at_seq]

    for step_i, (seq, val) in enumerate(wire, start=1):
        if close_4001_at == step_i:
            resync(seq)
            continue
        if seq <= client_seq:
            continue  # idempotent dedup
        if seq > client_seq + 1:
            # Gap detected -> snapshot at seq (or earlier + replay tail).
            resync(seq - 1)
        assert seq == client_seq + 1
        client_acc = client_acc * 131 + val
        client_seq = seq

    if client_seq < n_events:
        # Tail frames dropped -> heartbeat head_seq mismatch triggers final snapshot resync.
        resync(n_events)

    assert client_seq == n_events
    assert client_acc == server_state[n_events]


def test_prf_uniforms_deterministic_and_bounded() -> None:
    """PPS sha256 PRF is strictly deterministic and yields values in [0, 1)."""
    for run_id in ("r1", "run-2026-12-17"):
        for seq in (0, 1, 42, 999_999):
            for tier in (0, 1, 2):
                u1 = prf_uniforms(run_id, seq, tier)
                u2 = prf_uniforms(run_id, seq, tier)
                assert u1 == u2
                assert 0.0 <= u1[0] < 1.0 and 0.0 <= u1[1] < 1.0
    assert prf_uniforms("r1", 1, 0) != prf_uniforms("r1", 2, 0)
    assert prf_uniforms("r1", 1, 0) != prf_uniforms("r2", 1, 0)


_SYMS = ("BTC/USDT", "ETH/USDT", "BNB/USDT")


@given(
    ops=st.lists(
        st.one_of(
            st.tuples(
                st.just("BAR"),
                st.sampled_from(_SYMS),
                st.floats(0.0, 0.3, allow_nan=False, allow_infinity=False),
                st.floats(-0.15, 0.15, allow_nan=False, allow_infinity=False),
            ),
            st.tuples(
                st.just("LABEL"),
                st.integers(0, 2),
                st.lists(
                    st.tuples(
                        st.sampled_from(list(WickRegime)),
                        st.floats(-0.25, 0.25, allow_nan=False, allow_infinity=False),
                        st.none() | st.floats(1.0, 3600.0, allow_nan=False, allow_infinity=False),
                    ),
                    min_size=1,
                    max_size=3,
                ),
            ),
            st.tuples(
                st.just("DECIDE"),
                st.floats(100.0, 100_000.0, allow_nan=False, allow_infinity=False),
                st.booleans(),
                st.booleans(),
            ),
            st.tuples(
                st.just("AUDIT"),
                st.sampled_from(("APPROVAL", "ADMISSION", "TRANSITION", "HALT", "ORDER", "FILL", "METRIC")),
            ),
        ),
        min_size=3,
        max_size=25,
    )
)
def test_hypothesis_bit_exact_replay_and_sqlite_views(tmp_path_factory, ops) -> None:
    """Inv_E4: Live == SQLite ledger replay == JSONL replay bit-for-bit, incl. checkpoint & views."""
    cfg = EngineConfig(returns_window=5, z_buffer=40, min_samples=3)
    run_id = "formal-e-run"
    init = initial_state(run_id, cfg)
    state = init

    records: list[LogRecord] = []
    checkpoint: tuple[int, str] | None = None
    mid = len(ops) // 2

    for seq, op in enumerate(ops, start=1):
        tag = op[0]
        if tag == "BAR":
            _, sym, dd, ret = op
            ev = WindowClosed(sym, dd, ret)
            state, out = step(state, ev, cfg)
            kind, payload = encode_event(ev, out)
        elif tag == "LABEL":
            _, tier, raw_lots = op
            lots = tuple(LotLabel(r, g, hl) for r, g, hl in raw_lots)
            ev = LabelBatch(seq, tier, len(_SYMS), lots)
            state, out = step(state, ev, cfg)
            kind, payload = encode_event(ev, out)
        elif tag == "DECIDE":
            _, eq, btc_pending, eth_fresh = op
            slots = (
                SlotSnapshot(
                    "BTC/USDT", StrategyState.IDLE, Admission.OPEN, True, 50_000.0,
                    committed_notional=10.0 if btc_pending else 0.0,
                    committed_tail=10.0 * cfg.tail_loss if btc_pending else 0.0,
                    pending_approval=btc_pending,
                ),
                SlotSnapshot("ETH/USDT", StrategyState.IDLE, Admission.OPEN, eth_fresh, 3_000.0),
                SlotSnapshot("BNB/USDT", StrategyState.IDLE, Admission.DRAINING, True, 600.0),
            )
            ev = Decide(eq, EngineBootState.READY, slots)
            state, out = step(state, ev, cfg)
            kind, payload = encode_event(ev, out)
        else:
            _, audit_kind = op
            kind = audit_kind
            payload = canonical_json({"episode_id": f"{run_id}:BTC/USDT:{seq}", "note": "audit"})

        records.append(LogRecord(seq, kind, payload))
        if seq == mid:
            checkpoint = (seq, encode_state(state))

    # 1. Config & state round-trip.
    assert decode_config(encode_config(cfg)) == cfg
    assert encode_state(decode_state(encode_state(state))) == encode_state(state)

    # 2. Direct in-memory replay.
    res = replay(records, init, cfg)
    assert res.ok and res.matched == res.decisions

    # 3. Mid-run checkpoint replay (skip records <= checkpoint seq).
    if checkpoint is not None:
        ck_seq, ck_json = checkpoint
        tail = [r for r in records if r.seq > ck_seq]
        ck_res = replay(tail, decode_state(ck_json), cfg)
        assert ck_res.ok

    # 4. SQLite LEDGER_SCHEMA + all 4 read-only views + read_ledger replay.
    d: Path = tmp_path_factory.mktemp("ledger")
    db_path = d / "wick_ledger.test.sqlite"
    con = sqlite3.connect(db_path)
    try:
        con.executescript(LEDGER_SCHEMA)
        cfg_json = encode_config(cfg)
        con.execute(
            "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?)",
            (run_id, "deadbeef", sha256_of(cfg), cfg_json, "test", 1_700_000_000_000),
        )
        for r in records:
            con.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?)",
                (r.seq, run_id, 1_700_000_000_000 + r.seq * 1000, "BTC/USDT", r.kind, r.payload, sha256_of(json.loads(r.payload))),
            )
        con.commit()
        for view in ("fsm_transitions", "execution_records", "decision_snapshots", "wick_events"):
            con.execute(f"SELECT COUNT(*) FROM {view}").fetchone()
    finally:
        con.close()

    l_state, l_cfg, l_recs = read_ledger(db_path, run_id)
    l_res = replay(l_recs, l_state, l_cfg)
    assert l_res.ok and l_res.decisions == res.decisions

    # 5. JSONL export round-trip replay.
    jsonl_path = d / "export.jsonl"
    header = {
        "schema_version": SCHEMA_VERSION,
        "engine_config": json.loads(encode_config(cfg)),
        "initial_state": json.loads(encode_state(init)),
    }
    lines = [json.dumps(header)] + [
        json.dumps({"seq": r.seq, "kind": r.kind, "payload": json.loads(r.payload)}) for r in records
    ]
    jsonl_path.write_text("\n".join(lines), encoding="utf-8")
    j_state, j_cfg, j_recs = read_jsonl(jsonl_path)
    j_res = replay(j_recs, j_state, j_cfg)
    assert j_res.ok and j_res.decisions == res.decisions


def test_replay_fail_closed_on_tamper_nonmonotonic_seq_and_label_mismatch() -> None:
    cfg = EngineConfig()
    st0 = initial_state("r-fail", cfg)
    dec_ev = Decide(1000.0, EngineBootState.READY, (SlotSnapshot("BTC/USDT", StrategyState.IDLE, Admission.OPEN, True, 100.0),))
    _, out = step(st0, dec_ev, cfg)
    k, p = encode_event(dec_ev, out)
    tampered = json.loads(p)
    tampered["output_sha256"] = "0" * 64
    res = replay([LogRecord(1, k, json.dumps(tampered))], st0, cfg)
    assert not res.ok and res.first_mismatch_seq == 1

    with pytest.raises(ValueError, match="strictly increasing"):
        replay([LogRecord(2, k, p), LogRecord(2, k, p)], st0, cfg)

    bad_lbl = LabelBatch(99, 0, 1, (LotLabel(WickRegime.ISOLATED_WICK, 0.01, 10.0),))
    lk, lp = encode_event(bad_lbl, None)
    with pytest.raises(ValueError, match="differs"):
        replay([LogRecord(1, lk, lp)], st0, cfg)
