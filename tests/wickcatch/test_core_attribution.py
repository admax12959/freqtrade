import math

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from freqtrade.wickcatch.core.attribution import (
    AttributionConfig,
    FillObservation,
    ReasonCode,
    WickRegime,
    classify_wick,
    compute_recovery_half_life,
)


CFG = AttributionConfig()
unit = st.floats(0.0, 1.0)
observations = st.builds(
    FillObservation,
    r_local=st.floats(1e-6, 1.0),
    r_ref=unit,
    market_breadth=unit,
    major_drawdown_z=st.floats(0.0, 50.0),
    recovery_half_life_s=st.none() | st.floats(0.0, 1e5),
    end_recovery_ratio=st.floats(-5.0, 5.0),
)


def _obs(**kw) -> FillObservation:
    base = {"r_local": 0.1, "r_ref": 0.01, "market_breadth": 0.05, "major_drawdown_z": 0.5,
                "recovery_half_life_s": 60.0, "end_recovery_ratio": 0.8}
    base.update(kw)
    return FillObservation(**base)


@given(observations)
def test_partition_is_deterministic_and_consistent(obs):
    res = classify_wick(obs)
    assert res == classify_wick(obs)
    assert res.rho_venue == obs.r_ref / obs.r_local
    expected = {
        ReasonCode.NOT_RECOVERED: WickRegime.ADVERSE_TREND_REGIME,
        ReasonCode.VENUE_ISOLATED_CALM_MARKET: WickRegime.ISOLATED_WICK,
        ReasonCode.SINGLE_ASSET_CROSS_VENUE_PANIC: WickRegime.MARKET_PANIC_LIQUIDITY,
        ReasonCode.MARKET_WIDE_PANIC: WickRegime.MARKET_PANIC_LIQUIDITY,
    }
    assert expected[res.reason_code] is res.regime
    assert (res.regime is WickRegime.ADVERSE_TREND_REGIME) == (not res.is_recovered)


@given(observations)
def test_not_recovered_dominates(obs):
    not_recovered = (
        obs.recovery_half_life_s is None
        or obs.recovery_half_life_s > CFG.tau_recovery_max_s
        or obs.end_recovery_ratio < CFG.q_hold_min
    )
    if not_recovered:
        assert classify_wick(obs).regime is WickRegime.ADVERSE_TREND_REGIME


@given(observations)
def test_isolated_requires_every_condition(obs):
    if classify_wick(obs).regime is WickRegime.ISOLATED_WICK:
        assert obs.r_ref / obs.r_local < CFG.rho_sync_min
        assert obs.market_breadth < CFG.breadth_sync_min
        assert obs.major_drawdown_z < CFG.major_z_min
        assert obs.recovery_half_life_s is not None and obs.recovery_half_life_s <= CFG.tau_recovery_max_s
        assert obs.end_recovery_ratio >= CFG.q_hold_min


@given(observations, st.floats(1e-3, 1.0))
def test_scale_invariance(obs, c):
    assume(abs(obs.r_ref / obs.r_local - CFG.rho_sync_min) > 1e-9)
    scaled = FillObservation(obs.r_local * c, obs.r_ref * c, obs.market_breadth, obs.major_drawdown_z,
                             obs.recovery_half_life_s, obs.end_recovery_ratio)
    assert classify_wick(scaled).regime is classify_wick(obs).regime


@given(observations, st.floats(0.0, 1.0))
def test_more_breadth_never_makes_a_wick_isolated(obs, extra):
    wider = FillObservation(obs.r_local, obs.r_ref, min(1.0, obs.market_breadth + extra),
                            obs.major_drawdown_z, obs.recovery_half_life_s, obs.end_recovery_ratio)
    if classify_wick(obs).regime is not WickRegime.ISOLATED_WICK:
        assert classify_wick(wider).regime is not WickRegime.ISOLATED_WICK


def test_threshold_boundaries():
    assert classify_wick(_obs()).regime is WickRegime.ISOLATED_WICK
    assert classify_wick(_obs(r_ref=0.03)).reason_code is ReasonCode.SINGLE_ASSET_CROSS_VENUE_PANIC
    assert classify_wick(_obs(market_breadth=0.30)).reason_code is ReasonCode.MARKET_WIDE_PANIC
    assert classify_wick(_obs(major_drawdown_z=2.5)).reason_code is ReasonCode.MARKET_WIDE_PANIC
    assert classify_wick(_obs(recovery_half_life_s=1800.0)).is_recovered
    assert not classify_wick(_obs(recovery_half_life_s=1800.0001)).is_recovered
    assert classify_wick(_obs(end_recovery_ratio=0.25)).is_recovered
    assert not classify_wick(_obs(recovery_half_life_s=None)).is_recovered


@pytest.mark.parametrize(
    "field,value",
    [
        ("r_local", 0.0), ("r_local", 1.01), ("r_local", math.nan),
        ("r_ref", -0.01), ("r_ref", 1.5), ("r_ref", math.inf),
        ("market_breadth", -0.1), ("market_breadth", 1.1), ("market_breadth", math.nan),
        ("major_drawdown_z", -1.0), ("major_drawdown_z", math.inf),
        ("recovery_half_life_s", -1.0), ("recovery_half_life_s", math.nan),
        ("end_recovery_ratio", math.nan), ("end_recovery_ratio", -math.inf),
    ],
)
def test_dirty_inputs_fail_closed(field, value):
    with pytest.raises(ValueError):
        _obs(**{field: value})


@pytest.mark.parametrize(
    "kw",
    [{"tau_recovery_max_s": 0.0}, {"q_hold_min": 1.1}, {"rho_sync_min": 0.0},
     {"breadth_sync_min": 1.5}, {"major_z_min": 0.0}, {"q_hold_min": math.nan}],
)
def test_bad_config_fails_closed(kw):
    with pytest.raises(ValueError):
        AttributionConfig(**kw)


prices = st.lists(st.floats(0.01, 2.0), max_size=40)


@given(st.floats(0.05, 0.95), prices)
def test_half_life_is_first_crossing(fill, path):
    timed = [(float(10 * k), p) for k, p in enumerate(path)]
    threshold = fill + 0.5 * (1.0 - fill)
    hl = compute_recovery_half_life(1.0, fill, timed)
    crossings = [t for t, p in timed if p >= threshold]
    assert hl == (crossings[0] if crossings else None)


@given(st.floats(0.05, 0.95), prices)
def test_half_life_accepts_one_shot_iterators(fill, path):
    # Regression: a two-pass implementation silently returned None for a single-use iterator.
    timed = [(float(10 * k), p) for k, p in enumerate(path)]
    assert compute_recovery_half_life(1.0, fill, iter(timed)) == compute_recovery_half_life(1.0, fill, timed)


@given(st.floats(0.05, 0.95), prices, st.data())
def test_half_life_validates_whole_series_before_scanning(fill, path, data):
    assume(len(path) >= 2)
    timed = [(float(10 * k), p) for k, p in enumerate(path)]
    i = data.draw(st.integers(1, len(timed) - 1))
    timed[i] = (timed[i - 1][0] - 1.0, timed[i][1])
    with pytest.raises(ValueError):
        compute_recovery_half_life(1.0, fill, timed)


def test_half_life_rejects_bad_series():
    with pytest.raises(ValueError):
        compute_recovery_half_life(1.0, 0.9, [(10.0, 0.95), (5.0, 0.96)])
    with pytest.raises(ValueError):
        compute_recovery_half_life(0.9, 1.0, [])
    with pytest.raises(ValueError):
        compute_recovery_half_life(1.0, 0.9, [(1.0, 0.0)])
