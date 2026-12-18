import math

from hypothesis import given, settings
from hypothesis import strategies as st

from freqtrade.wickcatch.core.fsm import StrategyState
from freqtrade.wickcatch.core.prob_model import DEFAULT_TIERS
from freqtrade.wickcatch.core.simulation import (
    SCENARIOS,
    BaselineConfig,
    EngineConfig,
    ExitKind,
    ExitPolicy,
    LotOutcome,
    MarketConfig,
    ReboundModel,
    Scenario,
    _drive_lifecycle,
    run_path,
    simulate_lot,
)


SMALL = MarketConfig(n_coins=6, warmup_windows=300, eval_windows=200)

policies = st.builds(
    ExitPolicy,
    hard_stop=st.floats(0.005, 0.5),
    tiers=st.just(DEFAULT_TIERS),
    targets=st.none() | st.lists(st.floats(0.0, 1.0), min_size=60, max_size=60).map(tuple),
    time_stop_step=st.integers(1, 60),
)


@given(
    st.floats(0.4, 0.99),
    st.floats(0.0, 0.6),
    st.lists(st.floats(1e-6, 2.0), min_size=60, max_size=60),
    st.floats(0.0, 0.01),
    policies,
)
def test_lot_loss_is_bounded_by_stop_plus_slip(entry, extra_drop, path, slip, policy):
    low = entry * (1.0 - extra_drop)
    out = simulate_lot(entry, low, path, slip, policy)
    assert out.gross >= -(policy.hard_stop + slip) - 1e-12
    assert out.exit_step <= policy.time_stop_step
    if out.kind is ExitKind.TARGET:
        assert out.gross >= 0.0
    if out.kind is ExitKind.TRAILING:
        assert out.trailing_armed and out.gross >= -slip - 1e-12


outcomes = st.builds(
    LotOutcome,
    gross=st.floats(-0.2, 0.2),
    kind=st.sampled_from([ExitKind.TARGET, ExitKind.TIME, ExitKind.HARD]),
    exit_step=st.integers(0, 60),
    trailing_armed=st.booleans(),
) | st.builds(LotOutcome, gross=st.floats(-0.01, 0.2), kind=st.just(ExitKind.TRAILING),
              exit_step=st.integers(1, 60), trailing_armed=st.just(True))


@given(st.lists(outcomes, max_size=4))
def test_every_window_lifecycle_closes_through_the_table(lots):
    state, _ = _drive_lifecycle(StrategyState.QUOTING, lots)
    assert state is StrategyState.IDLE


@settings(max_examples=25)
@given(
    st.integers(0, 10_000),
    st.floats(0.0, 0.5),
    st.floats(0.0, 0.3),
    st.floats(0.0, 0.05),
    st.floats(0.01, 1.0),
    st.floats(1.0, 25.0),
)
def test_extreme_markets_never_crash_or_breach_budget(seed, p_sys, p_idio, slip_max, sigma_hi, death_z):
    # Regression: lot gross already carried realised slippage, yet EV inputs added slip_max again,
    # so a slipped hard stop made loss_adverse + fees exceed tail_loss and run_path raised.
    # Also guards the calm-branch drawdown cap for very high volatility.
    sc = Scenario("EXTREME", ReboundModel.MEAN_REVERTING, (0.5, 1.0), p_sys, p_idio)
    mkt = MarketConfig(n_coins=4, warmup_windows=40, eval_windows=60, sigma_range=(0.005, sigma_hi),
                       p_event=(0.3, 0.6), death_z_median=death_z)
    res = run_path((sc, mkt, BaselineConfig(), EngineConfig(slip_max=slip_max), seed))
    assert res.b.worst_window_loss <= EngineConfig().budget.l_max_port * (1.0 + 1e-9)


def test_simulation_is_deterministic():
    job = (SCENARIOS[0], SMALL, BaselineConfig(), EngineConfig(), 7)
    assert repr(run_path(job)) == repr(run_path(job))


def test_engine_never_breaches_crash_budget_in_any_scenario():
    budget = EngineConfig().budget.l_max_port
    for sc in SCENARIOS:
        res = run_path((sc, SMALL, BaselineConfig(), EngineConfig(), 11))
        assert res.b.worst_window_loss <= budget * (1.0 + 1e-9)
        assert all(math.isfinite(x) for x in res.b.lot_net)
