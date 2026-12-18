import math
from dataclasses import replace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from freqtrade.wickcatch.core.attribution import WickRegime
from freqtrade.wickcatch.core.engine import (
    APPROVAL_TERMINAL,
    APPROVAL_TRANSITIONS,
    BOOT_TRANSITIONS,
    QUOTABLE_STATES,
    Admission,
    ApprovalChannel,
    ApprovalState,
    BudgetReservation,
    Decide,
    EngineBootState,
    EngineConfig,
    GateReason,
    LabelBatch,
    LotLabel,
    ObservedLifecycle,
    SlotObservation,
    SlotSnapshot,
    TierStats,
    WindowClosed,
    admits_entry,
    approval_reserves_budget,
    initial_state,
    make_state,
    next_approval_state,
    next_boot_state,
    reconcile_slot,
    sigma_hat,
    step,
    tier_views,
)
from freqtrade.wickcatch.core.fsm import (
    TRANSITIONS,
    InvalidTransitionError,
    StrategyEvent,
    StrategyState,
    next_state,
)
from freqtrade.wickcatch.core.prob_model import BetaPosterior, BudgetConfig, robust_sigma


CFG = EngineConfig()
SYMBOLS = ("BTC/USDT", "ETH/USDT", "BNB/USDT", "SOL/USDT")


def warm_state(cfg: EngineConfig = CFG, strong: bool = True):
    """A state with enough samples; ``strong`` makes the deepest tier clearly EV-positive."""
    returns = {s: [0.01 * math.sin(k + i) for k in range(cfg.returns_window)] for i, s in enumerate(SYMBOLS)}
    z = [abs(math.sin(k)) * 3.0 for k in range(200)]
    good = TierStats(BetaPosterior(900.0, 100.0), 0.05 * 500, 500, 0.02 * 500, 500, 600.0 * 500, 500)
    weak = TierStats(BetaPosterior(2.0, 8.0), 0.01 * 10, 10, 0.05 * 10, 10)
    tiers = [weak, weak, good if strong else weak]
    return make_state("t", returns, z, tiers)


# ---- boot state -------------------------------------------------------------------

def test_boot_transitions_are_closed():
    for a in EngineBootState:
        for b in EngineBootState:
            if (a, b) in BOOT_TRANSITIONS:
                assert next_boot_state(a, b) is b
            else:
                with pytest.raises(ValueError):
                    next_boot_state(a, b)


# ---- window and label events ------------------------------------------------------------

windows = st.lists(
    st.tuples(st.sampled_from(SYMBOLS), st.floats(0.0, 0.5), st.floats(-0.2, 0.2)), max_size=80
)


@given(windows)
def test_window_events_keep_derived_state_consistent(evs):
    cfg = EngineConfig(returns_window=10, z_buffer=30)
    state = initial_state("t", cfg)
    for sym, dd, ret in evs:
        before = sigma_hat(state, sym)
        new, out = step(state, WindowClosed(sym, dd, ret), cfg)
        assert out is None
        assert len(new.z_fifo) == min(len(state.z_fifo) + (before is not None), cfg.z_buffer)
        state = new
        assert list(state.z_sorted) == sorted(state.z_fifo)
        assert all(len(r) <= cfg.returns_window for r in state.returns.values())
        for s, r in state.returns.items():
            assert state.sigmas.get(s) == (robust_sigma(r) if len(r) >= 2 else None)


lots = st.lists(
    st.builds(LotLabel, st.sampled_from(list(WickRegime)), st.floats(-0.3, 0.3),
              st.none() | st.floats(0.0, 3600.0)),
    min_size=1, max_size=16,
)


@given(lots, st.integers(0, 10**9), st.integers(0, 2))
def test_label_batch_is_deterministic_and_counts_each_cluster_at_most_once(batch, seq, tier):
    state = initial_state("run", CFG)
    ev = LabelBatch(seq, tier, 16, tuple(batch))
    a, _ = step(state, ev, CFG)
    b, _ = step(state, ev, CFG)
    assert a == b
    before, after = state.tiers[tier], a.tiers[tier]
    gained = (after.posterior.alpha + after.posterior.beta) - (before.posterior.alpha + before.posterior.beta)
    assert gained in (0.0, 1.0)
    assert after.mu_count + after.loss_count == len(batch)
    assert all(x == y for i, (x, y) in enumerate(zip(state.tiers, a.tiers, strict=False)) if i != tier)


def test_label_batch_rejects_more_lots_than_symbols():
    with pytest.raises(ValueError):
        step(initial_state("r", CFG), LabelBatch(1, 0, 1, (LotLabel(WickRegime.ISOLATED_WICK, 0.01, 1.0),) * 2), CFG)


# ---- decisions -----------------------------------------------------------------------

slot = st.builds(
    SlotSnapshot,
    symbol=st.sampled_from(SYMBOLS),
    lifecycle=st.sampled_from(list(StrategyState)),
    admission=st.sampled_from(list(Admission)),
    input_fresh=st.booleans(),
    ref_price=st.floats(1.0, 1e5),
    committed_notional=st.floats(0.0, 0.5),
    committed_tail=st.floats(0.0, 0.05),
    min_notional=st.floats(0.0, 0.02),
)


def _unique(slots):
    return tuple({s.symbol: s for s in slots}.values())


@given(st.lists(slot, min_size=1, max_size=4).map(_unique), st.sampled_from(list(EngineBootState)),
       st.floats(0.5, 10.0), st.booleans())
def test_decision_gates_and_budget(slots, boot, equity, strong):
    state = warm_state(strong=strong)
    _, d = step(state, Decide(equity, boot, slots), CFG)
    quotable = [
        s for s in slots
        if s.lifecycle in QUOTABLE_STATES and not s.pending_approval
        and s.committed_notional == 0.0 and s.committed_tail == 0.0
    ]
    assert [q.symbol for q in d.quotes] == [s.symbol for s in quotable]
    best = max((v for v in d.tiers if v.ev_lcb is not None and v.ev_lcb > 0.0),
               key=lambda v: (v.ev_lcb, v.tier), default=None)
    for s, q in zip(quotable, d.quotes, strict=False):
        assert (q.notional > 0.0) == (q.gate is GateReason.ELIGIBLE)
        if boot is not EngineBootState.READY:
            assert q.gate is GateReason.HALTED
        elif s.admission is Admission.DRAINING:
            assert q.gate is GateReason.DRAINING
        elif not s.input_fresh:
            assert q.gate is GateReason.INPUT_STALE
        if q.gate is GateReason.ELIGIBLE:
            assert q.tier == best.tier and q.notional >= s.min_notional
            assert math.isclose(q.limit_price, s.ref_price * (1.0 - q.ladder_depths[q.tier]))
            assert list(q.ladder_depths) == sorted(q.ladder_depths)
    used_tail = math.fsum(s.committed_tail for s in slots)
    used_notional = math.fsum(s.committed_notional for s in slots)
    new_tail = math.fsum(q.notional * CFG.tail_loss for q in d.quotes)
    new_notional = math.fsum(q.notional for q in d.quotes)
    assert new_tail <= max(0.0, CFG.budget.l_max_port * equity - used_tail) + 1e-12
    assert new_notional <= max(0.0, CFG.budget.e_max_frac * equity - used_notional) + 1e-12


@given(st.sampled_from([StrategyState.IDLE, StrategyState.QUOTING]),
       st.sampled_from(list(Admission)), st.booleans(), st.floats(100.0, 1e6),
       st.floats(0.01, 0.2), st.floats(0.0, 1.5))
def test_pending_or_uncancelled_quotable_slot_counts_against_budget(lc, adm, pending, equity, l_max, used_frac):
    """Regression (#48 P0): pending-approval IDLE or D2-B resting QUOTING must reserve global budget."""
    cfg = EngineConfig(budget=BudgetConfig(l_max_port=l_max, e_max_frac=1.0, w_symbol_max=1.0))
    cap = l_max * equity
    held_tail = used_frac * cap
    btc = SlotSnapshot("BTC/USDT", lc, adm, False, 100.0, held_tail / cfg.tail_loss, held_tail,
                       pending_approval=pending)
    eth = SlotSnapshot("ETH/USDT", StrategyState.IDLE, Admission.OPEN, True, 100.0)
    _, d = step(warm_state(cfg), Decide(equity, EngineBootState.READY, (btc, eth)), cfg)
    eth_quote = next(q for q in d.quotes if q.symbol == "ETH/USDT")
    if held_tail > 0.0 or pending:
        assert [q.symbol for q in d.quotes] == ["ETH/USDT"]
    else:
        assert [q.symbol for q in d.quotes] == ["BTC/USDT", "ETH/USDT"]
        expected_gate = GateReason.DRAINING if adm is Admission.DRAINING else GateReason.INPUT_STALE
        assert d.quotes[0].gate is expected_gate
    if held_tail >= cap:
        assert eth_quote.notional == 0.0 and eth_quote.gate is GateReason.BUDGET_EXHAUSTED
    else:
        assert held_tail + eth_quote.notional * cfg.tail_loss <= cap + 1e-9


def test_gap_through_loss_above_tail_loss_does_not_crash_decide():
    """Regression (#48 P1): observed adverse loss > cfg.tail_loss lifts effective tail_loss instead of raising."""
    cfg = EngineConfig()
    returns = {s: [0.01 * math.sin(k + i) for k in range(cfg.returns_window)] for i, s in enumerate(SYMBOLS)}
    z = [abs(math.sin(k)) * 3.0 for k in range(200)]
    gapped = TierStats(BetaPosterior(990.0, 10.0), 0.10 * 990, 990, 0.30 * 10, 10, 300.0 * 990, 990)
    weak = TierStats(BetaPosterior(2.0, 8.0), 0.01 * 10, 10, 0.05 * 10, 10)
    state = make_state("gap", returns, z, [weak, weak, gapped])
    slot = SlotSnapshot("BTC/USDT", StrategyState.IDLE, Admission.OPEN, True, 100.0)
    _, d = step(state, Decide(1000.0, EngineBootState.READY, (slot,)), cfg)
    assert d.quotes[0].notional * (0.30 + cfg.fee_roundtrip) <= cfg.budget.l_max_port * 1000.0 + 1e-9


@pytest.mark.parametrize("kw", [
    {"ref_price": 0.0}, {"ref_price": -1.0}, {"ref_price": math.nan},
    {"committed_notional": -0.1}, {"committed_tail": -0.1}, {"min_notional": -0.1},
    {"committed_notional": math.inf},
])
def test_slot_snapshot_rejects_invalid_numbers(kw):
    """Regression (#48 P1): SlotSnapshot validates finiteness and bounds fail-closed."""
    base = {"symbol": "BTC/USDT", "lifecycle": StrategyState.IDLE, "admission": Admission.OPEN,
                "input_fresh": True, "ref_price": 100.0}
    base.update(kw)
    with pytest.raises(ValueError):
        SlotSnapshot(**base)


def test_approval_lifecycle_and_budget_reservation():
    assert {c.value for c in ApprovalChannel} == {"web", "discord", "telegram", "system"}
    for a in ApprovalState:
        for b in ApprovalState:
            if (a, b) in APPROVAL_TRANSITIONS:
                assert next_approval_state(a, b) is b
            else:
                with pytest.raises(ValueError):
                    next_approval_state(a, b)
        if a in APPROVAL_TERMINAL:
            assert not approval_reserves_budget(a)
        else:
            assert approval_reserves_budget(a)
    res = BudgetReservation(100.0, 200.0, 300.0)
    assert math.isclose(res.total_notional, 600.0)
    with pytest.raises(ValueError):
        BudgetReservation(-1.0, 0.0, 0.0)


def test_cold_engine_never_quotes():
    slots = tuple(SlotSnapshot(s, StrategyState.IDLE, Admission.OPEN, True, 100.0) for s in SYMBOLS)
    _, d = step(initial_state("t", CFG), Decide(1.0, EngineBootState.READY, slots), CFG)
    assert all(q.gate is GateReason.COLD_START and q.notional == 0.0 for q in d.quotes)


def test_weak_evidence_is_gated_out():
    slots = tuple(SlotSnapshot(s, StrategyState.IDLE, Admission.OPEN, True, 100.0) for s in SYMBOLS)
    _, d = step(warm_state(strong=False), Decide(1.0, EngineBootState.READY, slots), CFG)
    assert all(q.gate is GateReason.EV_LCB_NONPOSITIVE for q in d.quotes)


def test_exhausted_budget_and_min_notional():
    held = SlotSnapshot("SOL/USDT", StrategyState.IN_POSITION, Admission.OPEN, True, 1.0, 1.0, 1.0)
    idle = SlotSnapshot("BTC/USDT", StrategyState.IDLE, Admission.OPEN, True, 1.0)
    _, d = step(warm_state(), Decide(1.0, EngineBootState.READY, (held, idle)), CFG)
    assert d.quotes[0].gate is GateReason.BUDGET_EXHAUSTED
    tiny = replace(idle, min_notional=10.0)
    _, d = step(warm_state(), Decide(1.0, EngineBootState.READY, (tiny,)), CFG)
    assert d.quotes[0].gate is GateReason.BELOW_MIN_NOTIONAL and d.quotes[0].notional == 0.0


def test_duplicate_slots_rejected():
    s = SlotSnapshot("BTC/USDT", StrategyState.IDLE, Admission.OPEN, True, 1.0)
    with pytest.raises(ValueError):
        step(warm_state(), Decide(1.0, EngineBootState.READY, (s, s)), CFG)


def test_tier_views_exit_models_use_calibrated_half_life():
    state = warm_state()
    model = state.tiers[2].exit_model()
    assert math.isclose(model.tau_half, math.log(2.0) * 600.0)
    assert tier_views(state, CFG)[2].ev_lcb > 0.0


# ---- pre-submission check --------------------------------------------------------------

@given(st.floats(0.1, 1e6), st.floats(0.0, 2e6), st.floats(0.0, 2e5), st.floats(0.0, 2e6),
       st.builds(BudgetConfig, l_max_port=st.floats(0.01, 1.0), e_max_frac=st.floats(0.1, 3.0)))
def test_admits_entry_matches_both_caps(equity, cn, ct, new, budget):
    cfg = EngineConfig(budget=budget)
    ok = admits_entry(equity, cfg, cn, ct, new)
    assert ok == (cn + new <= budget.e_max_frac * equity and ct + new * cfg.tail_loss <= budget.l_max_port * equity)


def test_admits_entry_fails_closed_on_bad_numbers():
    assert not admits_entry(math.nan, CFG, 0.0, 0.0, 0.0)
    assert not admits_entry(1.0, CFG, -1.0, 0.0, 0.0)


# ---- reconciliation ---------------------------------------------------------------------

observations = st.builds(
    SlotObservation,
    trade_open=st.booleans(),
    entry_order_open=st.booleans(),
    filled_amount=st.sampled_from([0.0, 0.001, 1.0]),
    exit_order_open=st.booleans(),
    closed_by_stoploss=st.booleans(),
)


@given(st.sampled_from(list(StrategyState)), observations, st.booleans())
def test_reconcile_emits_only_legal_events_and_is_idempotent(fsm_state, obs, intended):
    events = reconcile_slot(fsm_state, obs, intended)
    state = fsm_state
    for ev in events:
        state = next_state(state, ev)  # raises InvalidTransitionError if illegal
    if events and events[-1] is StrategyEvent.HALT_TRIGGERED:
        assert state is StrategyState.HALTED
        return
    settled = SlotObservation(obs.trade_open, obs.entry_order_open, obs.filled_amount, obs.exit_order_open)
    assert reconcile_slot(state, settled, intended) == ()


def test_reconcile_partial_fill_with_open_entry_stays_quoting():
    obs = SlotObservation(True, True, 0.001, False)
    assert obs.lifecycle() is ObservedLifecycle.QUOTING
    assert reconcile_slot(StrategyState.QUOTING, obs, True) == ()


def test_reconcile_unexpected_order_or_position_halts():
    assert reconcile_slot(StrategyState.IDLE, SlotObservation(True, True, 0.0, False), False) == \
        (StrategyEvent.HALT_TRIGGERED,)
    assert reconcile_slot(StrategyState.IDLE, SlotObservation(True, False, 1.0, False), True) == \
        (StrategyEvent.HALT_TRIGGERED,)
    assert reconcile_slot(StrategyState.HALTED, SlotObservation(True, False, 1.0, True), False) == ()


def test_reconcile_stoploss_close_maps_to_hard_stop():
    assert reconcile_slot(StrategyState.TRAILING, SlotObservation(False, False, 0.0, False, True), False) == \
        (StrategyEvent.HARD_STOP_TRIGGERED, StrategyEvent.EXIT_FILLED)


def test_every_reconcile_table_entry_is_a_legal_path():
    for (fsm_state, _), events in reconcile_slot.__globals__["_RECONCILE"].items():
        state = fsm_state
        for ev in events:
            assert (state, ev) in TRANSITIONS
            state = next_state(state, ev)
    with pytest.raises(InvalidTransitionError):
        next_state(StrategyState.HALTED, StrategyEvent.EXIT_FILLED)
