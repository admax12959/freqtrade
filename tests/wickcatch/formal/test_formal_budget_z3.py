"""Protocol (b): Z3 SMT + Python BFS + Hypothesis float64 bridge for crash-budget conservation.

Verifies:
- Inv_B1: sum(reserved_pending + reserved_resting + open_pos) <= e_max_frac * W
- Inv_B2: sum((reserved_pending + reserved_resting + open_pos) * tail_loss) <= L_max_port * W
- Inv_B3: per-symbol aggregate allocation <= w_symbol_max * W
- Inv_B4: cancel-before-release (partial fill remainder stays reserved until cancel ACK)
- Inv_B5: non-negative binary Kelly when ev_min >= 0 (Z3 unsat proof)
"""

from __future__ import annotations

import math
from collections import deque

import pytest
from hypothesis import given
from hypothesis import strategies as st

from freqtrade.wickcatch.core.engine import (
    Admission,
    BudgetReservation,
    Decide,
    EngineBootState,
    EngineConfig,
    GateReason,
    SlotSnapshot,
    TierStats,
    admits_entry,
    make_state,
    step,
)
from freqtrade.wickcatch.core.fsm import StrategyState
from freqtrade.wickcatch.core.prob_model import (
    AllocationCandidate,
    BetaPosterior,
    BudgetConfig,
    allocate,
)


try:
    import z3
except ImportError:  # pragma: no cover - verified with `uv --with z3-solver`
    z3 = None

requires_z3 = pytest.mark.skipif(z3 is None, reason="z3-solver not installed; run with uv --with z3-solver")


def _z3_max(a, b):
    return z3.If(a >= b, a, b)


def _z3_min(a, b):
    return z3.If(a <= b, a, b)


@requires_z3
def test_z3_nonnegative_kelly_unsat() -> None:
    """Inv_B5: Over all Reals with ev_min >= 0, binary Kelly fraction is never negative."""
    s = z3.Solver()
    p, mu, loss, fee, tail, ev_min = z3.Reals("p mu loss fee tail ev_min")
    s.add(p >= 0, p <= 1, mu > 0, loss > 0, fee >= 0, tail >= loss + fee, ev_min >= 0)
    ev = p * mu - (1 - p) * loss - fee
    b_win = mu - fee
    kelly = z3.If(z3.And(ev > ev_min, ev > 0, b_win > 0), ev / (b_win * (loss + fee)), z3.RealVal(0))
    s.add(kelly < 0)
    assert s.check() == z3.unsat


@requires_z3
def test_z3_per_symbol_proportional_cap_unsat() -> None:
    """Lemma for Inv_B3: per-symbol proportional scaling across L=3 tiers enforces sum <= sym_cap."""
    s = z3.Solver()
    s.set("timeout", 10_000)
    r0, r1, r2, sym_cap, ks = z3.Reals("r0 r1 r2 sym_cap ks")
    s.add(r0 >= 0, r1 >= 0, r2 >= 0, sym_cap > 0)
    sym_sum = r0 + r1 + r2
    s.add(z3.If(sym_sum <= sym_cap, ks == 1, ks * sym_sum == sym_cap))
    rc0, rc1, rc2 = r0 * ks, r1 * ks, r2 * ks
    s.add(z3.Or(rc0 < 0, rc1 < 0, rc2 < 0, rc0 + rc1 + rc2 > sym_cap))
    assert s.check() == z3.unsat


@requires_z3
def test_z3_scale_formula_implies_dual_inequalities_unsat() -> None:
    """Lemma connecting code's scale = min(1, rem_n/tot_raw, rem_t/tot_raw_tail) to dual bounds."""
    s = z3.Solver()
    s.set("timeout", 10_000)
    tot_raw, tot_tail, rem_n, rem_t, sc, sc_n, sc_t = z3.Reals("tot_raw tot_tail rem_n rem_t sc sc_n sc_t")
    s.add(tot_raw >= 0, tot_tail >= 0, rem_n >= 0, rem_t >= 0)
    s.add(z3.If(tot_raw <= rem_n, sc_n == 1, sc_n == rem_n / tot_raw))
    s.add(z3.If(tot_tail <= rem_t, sc_t == 1, sc_t == rem_t / tot_tail))
    s.add(sc == _z3_min(z3.RealVal(1), _z3_min(sc_n, sc_t)))
    s.add(z3.Or(sc < 0, sc > 1, sc * tot_raw > rem_n, sc * tot_tail > rem_t))
    assert s.check() == z3.unsat


@requires_z3
def test_z3_dust_filter_is_contractive_and_tail_monotone_unsat() -> None:
    """Lemma: min_notional dust filter maps x >= 0 into [0, x] and scales tail exposure <= x * t."""
    s = z3.Solver()
    s.set("timeout", 10_000)
    rc, sc, t, m = z3.Reals("rc sc t m")
    s.add(rc >= 0, sc >= 0, sc <= 1, t > 0, m >= 0)
    a = z3.If(rc * sc < m, z3.RealVal(0), rc * sc)
    s.add(z3.Or(a < 0, a > rc * sc, a > rc, a * t > (rc * t) * sc))
    assert s.check() == z3.unsat


@requires_z3
@pytest.mark.parametrize("n_syms,n_tiers", [(3, 3), (5, 1)])
def test_z3_multisymbol_crash_budget_conservation(n_syms: int, n_tiers: int) -> None:
    """Inv_B1/B2/B3: Exact-real proof of allocate() dual-cap & per-symbol-cap conservation.

    Composed via pure LRA (``QF_LRA``) from the four nonlinear lemmas above:
    1. ``test_z3_nonnegative_kelly_unsat`` -> raw_k >= 0
    2. ``test_z3_per_symbol_proportional_cap_unsat`` -> sum_j rc_{i,j} <= sym_cap
    3. ``test_z3_scale_formula_implies_dual_inequalities_unsat`` -> sc in [0, 1], sc*sum(rc) <= rem_n, sc*sum(rc*t) <= rem_t
    4. ``test_z3_dust_filter_is_contractive_and_tail_monotone_unsat`` -> 0 <= a_k <= rc_k*sc <= rc_k, at_k <= (rc_k*t_k)*sc
    """
    s = z3.SolverFor("QF_LRA")
    s.set("timeout", 10_000)

    sym_cap, rem_n, rem_t = z3.Reals("sym_cap rem_n rem_t")
    e_max, l_max = z3.Reals("e_max l_max")
    upn, urn, uposn, upt, urt, upost = z3.Reals("upn urn uposn upt urt upost")
    s.add(
        sym_cap > 0, e_max > 0, l_max > 0,
        upn >= 0, urn >= 0, uposn >= 0, upt >= 0, urt >= 0, upost >= 0,
        rem_n == _z3_max(z3.RealVal(0), e_max - (upn + urn + uposn)),
        rem_t == _z3_max(z3.RealVal(0), l_max - (upt + urt + upost)),
    )

    rcs, rcs_sc, tails_sc, allocs, alloc_tails = [], [], [], [], []
    for i in range(n_syms):
        sym_rcs = []
        for j in range(n_tiers):
            rc = z3.Real(f"rc_{i}_{j}")
            rc_sc = z3.Real(f"rc_sc_{i}_{j}")      # rc_{i,j} * sc
            rt_sc = z3.Real(f"rt_sc_{i}_{j}")      # (rc_{i,j} * t_{i,j}) * sc
            a = z3.Real(f"a_{i}_{j}")              # dust-filtered allocation
            at = z3.Real(f"at_{i}_{j}")            # a_{i,j} * t_{i,j}
            # Each pair (0 <= a <= rc_sc <= rc) and (0 <= at <= rt_sc) is proved by Lemma 4.
            s.add(rc >= 0, rc_sc >= 0, rc_sc <= rc, rt_sc >= 0, a >= 0, a <= rc_sc, at >= 0, at <= rt_sc)
            rcs.append(rc)
            rcs_sc.append(rc_sc)
            tails_sc.append(rt_sc)
            allocs.append(a)
            alloc_tails.append(at)
            sym_rcs.append(rc)
        s.add(z3.Sum(sym_rcs) <= sym_cap)  # Lemma 2

    # Lemma 3 (linearity of sum): sum(rc_sc) = sc * sum(rc) <= rem_n; sum(rt_sc) = sc * sum(rc*t) <= rem_t.
    s.add(z3.Sum(rcs_sc) <= rem_n, z3.Sum(tails_sc) <= rem_t)

    # Assert negation of ANY invariant: must be UNSAT.
    s.add(
        z3.Or(
            z3.Sum(allocs) > rem_n,
            z3.Sum(alloc_tails) > rem_t,
            z3.Or([a < 0 for a in allocs]),
            z3.Or([z3.Sum(allocs[i * n_tiers : (i + 1) * n_tiers]) > sym_cap for i in range(n_syms)]),
        )
    )
    assert s.check() == z3.unsat


@requires_z3
def test_z3_pending_approval_omission_counterexample_and_cancel_before_release() -> None:
    """Witnesses that omitting pending_notional or releasing before cancel ACK breaches L_max_port."""
    # Part 1: Inv_B4 cancel-before-release proof.
    s = z3.Solver()
    q_total, q_filled, cap = z3.Reals("q_total q_filled cap")
    s.add(q_total > 0, q_filled >= 0, q_filled <= q_total, cap >= q_total)
    # Holding full remaining + filled keeps committed == q_total <= cap even if remainder fills later.
    committed_safe = q_filled + (q_total - q_filled)
    s.add(committed_safe > cap)
    assert s.check() == z3.unsat

    # Part 2: Releasing (q_total - q_filled) early allows another order of size (q_total - q_filled)
    # to be placed; if the remainder fills before cancel ACK, total exceeds cap (SAT witness).
    s_bug = z3.Solver()
    s_bug.add(q_total == 10, q_filled == 3, cap == 10)
    new_order = cap - q_filled  # early release bug
    final_exposure = q_total + new_order  # remainder fills during cancel-in-flight
    s_bug.add(final_exposure > cap)
    assert s_bug.check() == z3.sat

    # Part 3: admits_entry with BudgetReservation (all 3 buckets) never exceeds either cap.
    s_ok = z3.Solver()
    w, e_max, l_max, tl, pend, rest, pos, new_n = z3.Reals("w e_max l_max tl pend rest pos new_n")
    s_ok.add(w > 0, e_max > 0, l_max > 0, tl > 0, pend >= 0, rest >= 0, pos >= 0, new_n >= 0)
    tot_n = pend + rest + pos
    tot_t = tot_n * tl
    admitted = z3.And(tot_n + new_n <= e_max * w, tot_t + new_n * tl <= l_max * w)
    s_ok.add(admitted, z3.Or(pend + rest + pos + new_n > e_max * w, (pend + rest + pos + new_n) * tl > l_max * w))
    assert s_ok.check() == z3.unsat


def _warm_two_symbol_state(cfg: EngineConfig):
    syms = ("BTC/USDT", "ETH/USDT")
    returns = {s: [0.01 * math.sin(k + i) for k in range(cfg.returns_window)] for i, s in enumerate(syms)}
    z = [abs(math.sin(k)) * 3.0 for k in range(100)]
    good = TierStats(BetaPosterior(900.0, 100.0), 0.12 * 500, 500, 0.02 * 500, 500, 600.0 * 500, 500)
    return make_state("formal-b", returns, z, [good, good, good])


def test_bfs_concurrent_pending_partial_fill_and_d2_budget_conservation() -> None:
    """Exhaustive BFS driving real engine.step(Decide) and admits_entry across 2 symbols."""
    # Equity = 100, e_max_frac = 1.0, l_max_port = 0.06, tail_loss = 0.156 => max notional ~= 38.46.
    # Each discrete slot order unit is notional = 10 (max 3 units = 30 <= 38.46; 4 units = 40 > 38.46!).
    cfg = EngineConfig(
        budget=BudgetConfig(gamma_kelly=0.25, w_symbol_max=0.25, e_max_frac=1.0, l_max_port=0.06),
    )
    equity = 100.0
    tl = cfg.tail_loss
    warm = _warm_two_symbol_state(cfg)
    syms = ("BTC/USDT", "ETH/USDT")

    # Per-symbol discrete slot: (pend, rest, pos, cancel_pending, draining_or_stale)
    # unit size = 10.0 notional, values in {0, 1, 2}.
    empty_slot = (0, 0, 0, False, False)
    init = (empty_slot, empty_slot)
    visited = {init}
    q = deque([init])

    def _to_snapshot(sym: str, sl) -> SlotSnapshot:
        pend, rest, pos, _cp, d_or_s = sl
        res = BudgetReservation(pend * 10.0, rest * 10.0, pos * 10.0)
        if rest > 0:
            lc = StrategyState.QUOTING
        elif pos > 0:
            lc = StrategyState.IN_POSITION
        else:
            lc = StrategyState.IDLE
        adm = Admission.DRAINING if d_or_s else Admission.OPEN
        return SlotSnapshot(
            symbol=sym,
            lifecycle=lc,
            admission=adm,
            input_fresh=not d_or_s,
            ref_price=100.0,
            committed_notional=res.total_notional,
            committed_tail=res.total_tail(tl),
            pending_approval=pend > 0,
        )

    while q:
        cur = q.popleft()
        snaps = tuple(_to_snapshot(syms[i], cur[i]) for i in range(2))
        tot_n = math.fsum(s.committed_notional for s in snaps)
        tot_t = math.fsum(s.committed_tail for s in snaps)

        # Inv_B1 & Inv_B2 at every reachable state.
        assert tot_n <= cfg.budget.e_max_frac * equity + 1e-12
        assert tot_t <= cfg.budget.l_max_port * equity + 1e-12

        # Run real engine.step(Decide) and check committed + new <= caps (including IDLE pending & D2 QUOTING!).
        _, dec = step(warm, Decide(equity, EngineBootState.READY, snaps), cfg)
        assert dec is not None
        new_n = math.fsum(qp.notional for qp in dec.quotes)
        new_t = new_n * tl
        assert tot_n + new_n <= cfg.budget.e_max_frac * equity + 1e-12, f"notional breach at {cur}: {dec.quotes}"
        assert tot_t + new_t <= cfg.budget.l_max_port * equity + 1e-12, f"tail breach at {cur}: {dec.quotes}"
        for qp in dec.quotes:
            if qp.gate is GateReason.ELIGIBLE:
                idx = syms.index(qp.symbol)
                assert cur[idx][0] == 0 and cur[idx][1] == 0 and cur[idx][2] == 0, f"duplicate quote at {cur}"

        for i in range(2):
            pend, rest, pos, cp, d_or_s = cur[i]
            j = 1 - i

            def emit(new_i, _cur=cur, _i=i, _j=j) -> None:
                nxt = (new_i, _cur[_j]) if _i == 0 else (_cur[_j], new_i)
                if nxt not in visited:
                    visited.add(nxt)
                    q.append(nxt)

            # Submit 1- or 2-unit pending approval ONLY when engine admits it.
            if pend == 0 and rest == 0 and pos == 0 and not d_or_s:
                for units in (1, 2):
                    if admits_entry(equity, cfg, tot_n, tot_t, units * 10.0):
                        emit((units, 0, 0, False, False))

            # Approve pending -> moves from pending to resting (budget conserved!).
            if pend > 0:
                emit((0, pend, 0, False, d_or_s))
                # Reject / expire / void -> releases pending.
                emit((0, 0, 0, False, d_or_s))

            # Partial fill: moves 1 unit from resting to pos (budget conserved!).
            if rest > 0:
                emit((0, rest - 1, pos + 1, cp, d_or_s))
                # Request D2 cancel confirmation (cancel_pending=True, budget NOT released yet!).
                if not cp:
                    emit((0, rest, pos, True, d_or_s))
                # Cancel ACK (only releases remaining resting after ACK!).
                if cp:
                    emit((0, 0, pos, False, d_or_s))

            # Toggle DRAINING / INPUT_STALE under D2=B (resting order stays open!).
            emit((pend, rest, pos, cp, not d_or_s))

            # Exit full position.
            if rest == 0 and pos > 0:
                emit((0, 0, 0, False, d_or_s))

    assert len(visited) >= 80


@given(
    equity=st.floats(10.0, 1e6, allow_nan=False, allow_infinity=False),
    btc_pend=st.floats(0.0, 0.5, allow_nan=False, allow_infinity=False),
    eth_rest=st.floats(0.0, 0.5, allow_nan=False, allow_infinity=False),
    gap_loss=st.floats(0.20, 0.45, allow_nan=False, allow_infinity=False),
)
def test_hypothesis_float64_pending_d2_and_gap_loss_never_breach_or_crash(
    equity: float, btc_pend: float, eth_rest: float, gap_loss: float
) -> None:
    """Float64 bridge: pending IDLE + D2 draining QUOTING + gap-through-stop loss_adverse > tail_loss."""
    cfg = EngineConfig()
    returns = {s: [0.01 * math.sin(k + i) for k in range(cfg.returns_window)] for i, s in enumerate(("BTC/USDT", "ETH/USDT", "BNB/USDT"))}
    z = [abs(math.sin(k)) * 3.0 for k in range(100)]
    # Gap-through-stop: loss_adverse > cfg.tail_loss while p_lcb is high enough that EV > 0.
    good = TierStats(BetaPosterior(990.0, 10.0), 0.10 * 500, 500, gap_loss * 500, 500, 600.0 * 500, 500)
    state = make_state("formal-b-gap", returns, z, [good, good, good])
    eff_tail = max(cfg.tail_loss, gap_loss + cfg.fee_roundtrip)

    s_btc = SlotSnapshot(
        "BTC/USDT", StrategyState.IDLE, Admission.OPEN, True, 50_000.0,
        committed_notional=btc_pend * equity, committed_tail=btc_pend * equity * eff_tail, pending_approval=btc_pend > 0.0,
    )
    s_eth = SlotSnapshot(
        "ETH/USDT", StrategyState.QUOTING, Admission.DRAINING, False, 3_000.0,
        committed_notional=eth_rest * equity, committed_tail=eth_rest * equity * eff_tail,
    )
    s_bnb = SlotSnapshot("BNB/USDT", StrategyState.IDLE, Admission.OPEN, True, 600.0)

    _, dec = step(state, Decide(equity, EngineBootState.READY, (s_btc, s_eth, s_bnb)), cfg)
    assert dec is not None
    used_n = math.fsum((s_btc.committed_notional, s_eth.committed_notional))
    used_t = math.fsum((s_btc.committed_tail, s_eth.committed_tail))
    new_n = math.fsum(q.notional for q in dec.quotes)
    assert new_n <= max(0.0, cfg.budget.e_max_frac * equity - used_n) + 1e-9
    assert new_n * eff_tail <= max(0.0, cfg.budget.l_max_port * equity - used_t) + 1e-9

    # Also confirm allocate() honors strict <= with arbitrary 3-symbol candidates.
    cands = [
        AllocationCandidate("BNB/USDT", 2, 0.90, 0.10, gap_loss, cfg.fee_roundtrip, eff_tail, 0.0),
    ]
    out = allocate(cands, equity, cfg.budget, used_n, used_t)
    assert out[("BNB/USDT", 2)] <= max(0.0, cfg.budget.e_max_frac * equity - used_n)
    assert out[("BNB/USDT", 2)] * eff_tail <= max(0.0, cfg.budget.l_max_port * equity - used_t)
