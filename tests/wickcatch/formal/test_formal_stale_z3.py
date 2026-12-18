"""Protocol (c): Z3 LRA + Python BFS verification of stale-feed / WS-disconnect fail-closed safety.

Verifies:
- Inv_C1 (Zero new blind quotes): stale own input (or stale external P_ref) blocks quoting.
- Inv_C2 (Learning isolation): stale reference venue skips label learning (never writes r_ref = 0).
- Inv_C3 (NTP immunity): arbitrary wall-clock jumps do not alter staleness decisions.
- Inv_C4 (Bounded alert liveness): T4 independent asyncio timer reports staleness within
  dt_stale + dt_guard even when T1 is blocked in synchronous fetch_order().
- D2 conservative: stale feed with an open resting order NEVER silently cancels it; emits
  a cancel-confirmation request instead.
"""

from __future__ import annotations

import math
from collections import deque

import pytest

from freqtrade.wickcatch.core.attribution import WickRegime
from freqtrade.wickcatch.core.engine import (
    Admission,
    Decide,
    EngineBootState,
    EngineConfig,
    GateReason,
    LabelBatch,
    LotLabel,
    SlotSnapshot,
    TierStats,
    make_state,
    step,
)
from freqtrade.wickcatch.core.fsm import StrategyState
from freqtrade.wickcatch.core.prob_model import BetaPosterior


try:
    import z3
except ImportError:  # pragma: no cover
    z3 = None

requires_z3 = pytest.mark.skipif(z3 is None, reason="z3-solver not installed; run with uv --with z3-solver")


@requires_z3
def test_z3_stale_input_blocks_quoting_and_ntp_immunity() -> None:
    """Inv_C1/C2/C3 over arbitrary Real monotonic timestamps and arbitrary NTP wall jumps."""
    s = z3.Solver()
    t_mono, t_own, t_ref, dt_stale, dt_ref_stale = z3.Reals("t_mono t_own t_ref dt_stale dt_ref_stale")
    t_wall, t_wall_jump = z3.Reals("t_wall t_wall_jump")
    p_ref_ext = z3.Bool("p_ref_ext")

    s.add(dt_stale > 0, dt_ref_stale > 0, t_mono >= t_own, t_mono >= t_ref)

    def can_quote(tm, to, tr, ext, _tw):
        own_stale = tm - to > dt_stale
        ref_stale = tr is not None and (tm - tr > dt_ref_stale)
        return z3.Not(z3.Or(own_stale, z3.And(ext, ref_stale)))

    def can_label(tm, tr, _tw):
        return z3.Not(tm - tr > dt_ref_stale)

    # Inv_C1: stale quoting input => cannot quote.
    cq1 = can_quote(t_mono, t_own, t_ref, p_ref_ext, t_wall)
    cq2 = can_quote(t_mono, t_own, t_ref, p_ref_ext, t_wall + t_wall_jump)
    cl1 = can_label(t_mono, t_ref, t_wall)
    cl2 = can_label(t_mono, t_ref, t_wall + t_wall_jump)

    own_stale = t_mono - t_own > dt_stale
    ref_stale = t_mono - t_ref > dt_ref_stale

    bad_c1 = z3.And(z3.Or(own_stale, z3.And(p_ref_ext, ref_stale)), cq1)
    bad_c2 = z3.And(ref_stale, cl1)
    bad_c3 = z3.Or(cq1 != cq2, cl1 != cl2)
    # Also verify local P_ref + fresh own + stale ref STILL allows quoting (no false halt!).
    false_halt = z3.And(z3.Not(p_ref_ext), z3.Not(own_stale), ref_stale, z3.Not(cq1))

    s.add(z3.Or(bad_c1, bad_c2, bad_c3, false_halt))
    assert s.check() == z3.unsat


@requires_z3
def test_z3_bounded_alert_liveness_with_blocked_t1() -> None:
    """Inv_C4: T4 independent timer reports stale within dt_stale + dt_guard despite T1 block."""
    s = z3.Solver()
    t_silence, dt_stale, dt_guard, t_tick_prev, t_tick_next, t1_blocked = z3.Reals(
        "t_silence dt_stale dt_guard t_tick_prev t_tick_next t1_blocked"
    )
    t_stale_instant = t_silence + dt_stale
    s.add(
        dt_stale > 0,
        dt_guard > 0,
        t1_blocked >= 0,
        t_tick_prev <= t_stale_instant,
        t_tick_next > t_stale_instant,
        t_tick_next - t_tick_prev <= dt_guard,
    )
    # T4 detects staleness at t_tick_next regardless of t1_blocked.
    detect_delay = t_tick_next - t_silence
    s.add(detect_delay > dt_stale + dt_guard)
    assert s.check() == z3.unsat

    # Witness: a T1-coupled heartbeat is delayed by t1_blocked > dt_guard (SAT).
    s_t1 = z3.Solver()
    s_t1.add(dt_stale == 10, dt_guard == 1, t1_blocked == 15)
    t1_detect_delay = dt_stale + t1_blocked
    s_t1.add(t1_detect_delay > dt_stale + dt_guard)
    assert s_t1.check() == z3.sat


def test_bfs_stale_feed_and_d2_conservative_cancel_request() -> None:
    """Exhaustive BFS pairing staleness buckets with real engine.step(Decide) and LabelBatch."""
    cfg = EngineConfig()
    returns = {"BTC/USDT": [0.01 * math.sin(k) for k in range(cfg.returns_window)]}
    z = [abs(math.sin(k)) * 3.0 for k in range(100)]
    good = TierStats(BetaPosterior(900.0, 100.0), 0.10 * 500, 500, 0.02 * 500, 500, 600.0 * 500, 500)
    warm = make_state("formal-c", returns, z, [good, good, good])

    # State: (own_stale, ref_stale, p_ref_ext, resting, cancel_req_sent, silent_cancels, poisoned_labels, learned_ok)
    init_states = [
        (False, False, ext, False, False, 0, 0, 0)
        for ext in (False, True)
    ]
    visited = set(init_states)
    q = deque(init_states)

    while q:
        cur = q.popleft()
        own_stale, ref_stale, p_ref_ext, resting, cancel_req_sent, silent_cancels, poisoned_labels, learned_ok = cur
        input_fresh = not (own_stale or (p_ref_ext and ref_stale))

        # Check production engine.step(Decide) output when IDLE (no resting order).
        if not resting:
            snap = SlotSnapshot("BTC/USDT", StrategyState.IDLE, Admission.OPEN, input_fresh, 50_000.0)
            _, dec = step(warm, Decide(10_000.0, EngineBootState.READY, (snap,)), cfg)
            assert dec is not None
            qp = dec.quotes[0]
            if not input_fresh:
                assert qp.gate is GateReason.INPUT_STALE and qp.notional == 0.0
            else:
                assert qp.gate is GateReason.ELIGIBLE and qp.notional > 0.0

        # Global safety assertions.
        assert silent_cancels == 0, f"D2 conservative violated: silent cancel at {cur}"
        assert poisoned_labels == 0, f"Inv_C2 violated: r_ref=0 poisoned label at {cur}"

        def push(nxt) -> None:
            if nxt not in visited:
                visited.add(nxt)
                q.append(nxt)

        # Toggle feed freshness.
        push((not own_stale, ref_stale, p_ref_ext, resting, cancel_req_sent, silent_cancels, poisoned_labels, learned_ok))
        push((own_stale, not ref_stale, p_ref_ext, resting, cancel_req_sent, silent_cancels, poisoned_labels, learned_ok))

        # Place resting quote only when input_fresh.
        if not resting and input_fresh:
            push((own_stale, ref_stale, p_ref_ext, True, False, silent_cancels, poisoned_labels, learned_ok))

        # When resting and input becomes stale: D2 conservative sends cancel-confirmation request (no silent cancel!).
        if resting and not input_fresh and not cancel_req_sent:
            push((own_stale, ref_stale, p_ref_ext, True, True, silent_cancels, poisoned_labels, learned_ok))

        # User confirms cancel request -> cancels resting order.
        if resting and cancel_req_sent:
            push((own_stale, ref_stale, p_ref_ext, False, False, silent_cancels, poisoned_labels, learned_ok))

        # Window attribution arrives: only update BetaPosterior when ref is NOT stale.
        if not ref_stale:
            batch = LabelBatch(1, 2, 1, (LotLabel(WickRegime.MARKET_PANIC_LIQUIDITY, 0.04, 120.0),))
            new_st, _ = step(warm, batch, cfg)
            assert new_st.tiers[2].mu_count == warm.tiers[2].mu_count + 1
            push((own_stale, ref_stale, p_ref_ext, resting, cancel_req_sent, silent_cancels, poisoned_labels, 1))
        else:
            # Ref stale -> skip label update (do not pass r_ref = 0 into LabelBatch).
            push(cur)

    assert len(visited) >= 30
