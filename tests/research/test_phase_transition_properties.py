"""Property-based tests enforcing causality, Welford bounds, and ledger conservation."""

from __future__ import annotations

import numpy as np
import pandas as pd
from hypothesis import given, settings
from hypothesis import strategies as st

from research.phase_transition.config import (
    FIVE_MIN_MS,
    B1Params,
    B2Params,
    CostModel,
    H1Params,
    H2Params,
    H4Params,
    TournamentConfig,
    parse_utc_ms,
)
from research.phase_transition.data import build_causal_5m_panel
from research.phase_transition.hypotheses import (
    compute_features_b1,
    compute_features_b2,
    compute_features_h1,
    compute_features_h2,
    compute_features_h4,
    ewma_welford_bivariate,
    make_decide_b1,
    make_decide_b2,
    make_decide_h1,
    make_decide_h2,
    make_decide_h4,
)
from research.phase_transition.simulator import (
    PositionState,
    StrategyState,
    run_simulation,
    simulate_positions_fast,
)


def _synth_panel_from_seed(seed: int, n_bars: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    start_ms = parse_utc_ms("2025-01-01T00:00:00Z")
    open_times = np.arange(start_ms, start_ms + n_bars * FIVE_MIN_MS, FIVE_MIN_MS, dtype=np.int64)
    rets = rng.normal(0.0, 0.006, size=n_bars)
    opens = 100.0 * np.exp(np.cumsum(rets))
    closes = opens * np.exp(rng.normal(0.0, 0.004, size=n_bars))
    highs = np.maximum(opens, closes) * (1.0 + np.abs(rng.normal(0.0, 0.002, size=n_bars)))
    lows = np.minimum(opens, closes) * np.maximum(
        0.5, 1.0 - np.abs(rng.normal(0.0, 0.002, size=n_bars))
    )
    q_vol = np.where(rng.random(n_bars) < 0.05, 0.0, rng.uniform(100.0, 50_000.0, size=n_bars))
    tb_ratio = rng.uniform(0.0, 1.0, size=n_bars)

    po = rng.normal(0.0, 0.0005, size=n_bars)
    pc = po + rng.normal(0.0, 0.0003, size=n_bars)
    ph = np.maximum(po, pc) + np.abs(rng.normal(0.0, 0.0002, size=n_bars))
    pl = np.minimum(po, pc) - np.abs(rng.normal(0.0, 0.0002, size=n_bars))

    oi = 1000.0 * np.exp(np.cumsum(rng.normal(0.0, 0.01, size=n_bars)))
    oiv = oi * closes
    k_valid = rng.random(n_bars) > 0.04
    k_valid[0] = True
    k_valid[-1] = True
    p_valid = rng.random(n_bars) > 0.04
    m_valid = rng.random(n_bars) > 0.08

    f_settle = np.where((np.arange(n_bars) % 12) == 5, rng.normal(0.0001, 0.0004, size=n_bars), 0.0)
    last_f = (
        pd.Series(np.where(f_settle != 0.0, f_settle, np.nan))
        .ffill()
        .to_numpy(dtype=np.float64)
    )

    return pd.DataFrame(
        {
            "open_time": open_times,
            "close_time": open_times + (FIVE_MIN_MS - 1),
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": q_vol / opens,
            "quote_volume": q_vol,
            "count": rng.integers(0, 500, size=n_bars, dtype=np.int64),
            "taker_buy_volume": (q_vol * tb_ratio) / opens,
            "taker_buy_quote_volume": q_vol * tb_ratio,
            "kline_valid": k_valid,
            "prem_open": po,
            "prem_high": ph,
            "prem_low": pl,
            "prem_close": pc,
            "prem_valid": p_valid,
            "sum_open_interest": oi,
            "sum_open_interest_value": oiv,
            "count_long_short_ratio": np.exp(rng.normal(0.0, 0.4, size=n_bars)),
            "sum_toptrader_long_short_ratio": np.exp(rng.normal(0.0, 0.4, size=n_bars)),
            "metrics_valid": m_valid,
            "last_funding_rate": last_f,
            "funding_settlement_rate": f_settle,
        }
    )


@settings(max_examples=25, deadline=None)
@given(
    seed=st.integers(min_value=1, max_value=10_000),
    cutoff=st.integers(min_value=30, max_value=75),
)
def test_property_strict_causality_all_models(seed: int, cutoff: int) -> None:
    """Mutating any column strictly after cutoff T must produce bit-identical state for t <= T."""
    cfg = TournamentConfig()
    panel_a = _synth_panel_from_seed(seed, 95)
    panel_b = panel_a.copy()
    # Aggressively corrupt everything strictly after cutoff.
    panel_b.loc[cutoff + 1 :, "open"] *= 3.7
    panel_b.loc[cutoff + 1 :, "high"] *= 4.2
    panel_b.loc[cutoff + 1 :, "low"] *= 0.4
    panel_b.loc[cutoff + 1 :, "close"] *= 2.9
    panel_b.loc[cutoff + 1 :, "prem_close"] += 0.05
    panel_b.loc[cutoff + 1 :, "prem_high"] += 0.08
    panel_b.loc[cutoff + 1 :, "sum_open_interest"] *= 5.0
    panel_b.loc[cutoff + 1 :, "count_long_short_ratio"] = 0.1
    panel_b.loc[cutoff + 1 :, "last_funding_rate"] = 0.02

    h2_p = H2Params(window=6, theta_high=0.15, theta_neg=0.10)
    h1_p = H1Params(w_fast=4, w_slow=12, lambda_c=0.0005, h_c=0.05)
    h4_p = H4Params(window=6, phi_c=0.0005, gamma=1.1)
    b1_p = B1Params(window=6, z_c=0.2)
    b2_p = B2Params(window=5, h_c=0.1)

    cases = [
        (
            lambda df: compute_features_h2(df, h2_p, cfg, pearson_ablation=False),
            make_decide_h2(h2_p),
        ),
        (
            lambda df: compute_features_h2(df, h2_p, cfg, pearson_ablation=True),
            make_decide_h2(h2_p),
        ),
        (lambda df: compute_features_h1(df, h1_p, cfg, atr_ablation=False), make_decide_h1(h1_p)),
        (lambda df: compute_features_h1(df, h1_p, cfg, atr_ablation=True), make_decide_h1(h1_p)),
        (lambda df: compute_features_h4(df, h4_p, cfg, carry_residual=False), make_decide_h4(h4_p)),
        (lambda df: compute_features_h4(df, h4_p, cfg, carry_residual=True), make_decide_h4(h4_p)),
        (lambda df: compute_features_b1(df, b1_p, cfg), make_decide_b1(b1_p)),
        (lambda df: compute_features_b2(df, b2_p, cfg), make_decide_b2(b2_p)),
    ]

    for feat_fn, dec_fn in cases:
        fa = feat_fn(panel_a)
        fb = feat_fn(panel_b)
        for key in fa:
            np.testing.assert_array_equal(fa[key][: cutoff + 1], fb[key][: cutoff + 1])
        sim_a = run_simulation(panel_a, fa, dec_fn, cfg.base_cost)
        sim_b = run_simulation(panel_b, fb, dec_fn, cfg.base_cost)
        # Position at bar cutoff+1 is decided at bar cutoff close, so pos[:cutoff+1] is identical.
        np.testing.assert_array_equal(sim_a.positions[: cutoff + 1], sim_b.positions[: cutoff + 1])


@settings(max_examples=40, deadline=None)
@given(
    scale=st.floats(min_value=1e-6, max_value=1e9, allow_nan=False, allow_infinity=False),
    const_f=st.booleans(),
    seed=st.integers(min_value=1, max_value=10_000),
)
def test_property_welford_anti_cancellation_and_h2_h4_bounds(
    scale: float,
    const_f: bool,
    seed: int,
) -> None:
    """Welford covariance and H2/H4 formulas stay strictly bounded across 1e-6..1e9 scales."""
    cfg = TournamentConfig()
    rng = np.random.default_rng(seed)
    n = 60
    valid = rng.random(n) > 0.1
    u = scale + rng.normal(0.0, max(scale * 1e-4, 1e-9), size=n)
    v = np.ones(n, dtype=np.float64) if const_f else rng.uniform(-1.0, 1.0, size=n)
    _, _, var_u, var_v, cov_uv, _ = ewma_welford_bivariate(u, v, valid, window=12)

    assert np.all(np.isfinite(var_u))
    assert np.all(np.isfinite(var_v))
    assert np.all(np.isfinite(cov_uv))
    assert np.all(var_u >= 0.0)
    assert np.all(var_v >= 0.0)
    if const_f:
        assert np.all(var_v <= 1e-12)

    panel = _synth_panel_from_seed(seed, 60)
    panel["prem_open"] = panel["prem_open"] * scale
    panel["prem_close"] = panel["prem_close"] * scale
    panel["prem_high"] = np.maximum(panel["prem_open"], panel["prem_close"]) + np.abs(
        rng.normal(0.0, max(scale * 1e-4, 0.0), size=60)
    )
    panel["prem_low"] = np.minimum(panel["prem_open"], panel["prem_close"]) - np.abs(
        rng.normal(0.0, max(scale * 1e-4, 0.0), size=60)
    )
    if const_f:
        panel["taker_buy_quote_volume"] = panel["quote_volume"]

    f_h2 = compute_features_h2(panel, H2Params(window=8, theta_high=0.2, theta_neg=0.15), cfg)
    assert np.all(np.isfinite(f_h2["x_fdt"]))
    assert np.all(np.abs(f_h2["x_fdt"]) <= 1.0 + 1e-12)

    f_h4 = compute_features_h4(panel, H4Params(window=8, phi_c=0.002, gamma=1.5), cfg)
    assert np.all(np.isfinite(f_h4["b_frag"]))
    assert np.all((f_h4["b_frag"] >= 0.0) & (f_h4["b_frag"] <= 1.0))


@settings(max_examples=40, deadline=None)
@given(
    seed=st.integers(min_value=1, max_value=10_000),
    fee_bps=st.floats(min_value=0.0, max_value=25.0, allow_nan=False, allow_infinity=False),
    slip_bps=st.floats(min_value=0.0, max_value=25.0, allow_nan=False, allow_infinity=False),
    include_funding=st.booleans(),
)
def test_property_ledger_conservation_and_fast_equivalence(
    seed: int,
    fee_bps: float,
    slip_bps: float,
    include_funding: bool,
) -> None:
    """Bar-level telescoping PnL matches closed trades (<1e-12) and vectorized fast kernel."""
    panel = _synth_panel_from_seed(seed, 80)
    rng = np.random.default_rng(seed + 999)
    targets = rng.choice([-1, 0, 1], size=len(panel))
    cost = CostModel(
        name="prop",
        taker_fee_bps=fee_bps,
        slippage_bps=slip_bps,
        include_funding=include_funding,
    )

    def decide(
        _state: StrategyState,
        feat: dict[str, np.ndarray],
        idx: int,
    ) -> tuple[PositionState, StrategyState]:
        t = PositionState(int(feat["targets"][idx]))
        return (t, StrategyState(pos=t))

    res = run_simulation(panel, {"targets": targets}, decide, cost)
    assert abs(float(np.sum(res.bar_gross)) - sum(t.gross_pnl for t in res.trades)) < 1e-12
    assert abs(float(np.sum(res.bar_exec_cost)) - sum(t.exec_cost for t in res.trades)) < 1e-12
    assert abs(float(np.sum(res.bar_funding)) - sum(t.funding_pnl for t in res.trades)) < 1e-12
    assert abs(float(np.sum(res.bar_net)) - sum(t.net_pnl for t in res.trades)) < 1e-12

    # Fast vectorized ledger (used by N2 circular shift) must match exact scalar ledger.
    fast_net, fast_days, fast_daily = simulate_positions_fast(
        panel["open"].to_numpy(dtype=np.float64),
        panel["close"].to_numpy(dtype=np.float64),
        panel["kline_valid"].to_numpy(dtype=bool),
        panel["funding_settlement_rate"].to_numpy(dtype=np.float64),
        panel["open_time"].to_numpy(dtype=np.int64),
        res.positions,
        cost,
    )
    np.testing.assert_allclose(fast_net, res.bar_net, atol=1e-12, rtol=0.0)
    np.testing.assert_array_equal(fast_days, res.daily_dates)
    np.testing.assert_allclose(fast_daily, res.daily_returns, atol=1e-12, rtol=0.0)


@settings(max_examples=15, deadline=None)
@given(seed=st.integers(min_value=1, max_value=10_000))
def test_property_metrics_sort_invariance(seed: int) -> None:
    """Any permutation of metrics rows yields bit-identical causal 5m panel."""
    cfg = TournamentConfig()
    rng = np.random.default_rng(seed)
    start_ms = parse_utc_ms("2025-02-01T00:00:00Z")
    n_bars = 20
    ot = np.arange(start_ms, start_ms + n_bars * FIVE_MIN_MS, FIVE_MIN_MS, dtype=np.int64)
    klines = pd.DataFrame(
        {
            "open_time": ot,
            "open": np.full(n_bars, 100.0),
            "high": np.full(n_bars, 101.0),
            "low": np.full(n_bars, 99.0),
            "close": np.full(n_bars, 100.5),
            "volume": np.full(n_bars, 10.0),
            "close_time": ot + (FIVE_MIN_MS - 1),
            "quote_volume": np.full(n_bars, 1000.0),
            "count": np.full(n_bars, 20, dtype=np.int64),
            "taker_buy_volume": np.full(n_bars, 5.0),
            "taker_buy_quote_volume": np.full(n_bars, 500.0),
            "ignore": 0,
        }
    )
    prem = klines[["open_time", "open", "high", "low", "close"]].copy()
    prem["open"], prem["high"], prem["low"], prem["close"] = 0.0, 0.001, -0.001, 0.0
    metrics = pd.DataFrame(
        {
            "create_time": pd.to_datetime(ot, unit="ms", utc=True).strftime("%Y-%m-%d %H:%M:%S"),
            "symbol": "BTCUSDT",
            "sum_open_interest": rng.uniform(500.0, 2000.0, size=n_bars),
            "sum_open_interest_value": rng.uniform(50_000.0, 200_000.0, size=n_bars),
            "count_toptrader_long_short_ratio": rng.uniform(0.5, 2.0, size=n_bars),
            "sum_toptrader_long_short_ratio": rng.uniform(0.5, 2.0, size=n_bars),
            "count_long_short_ratio": rng.uniform(0.5, 2.0, size=n_bars),
            "sum_taker_long_short_vol_ratio": rng.uniform(0.5, 2.0, size=n_bars),
        }
    )
    perm = rng.permutation(n_bars)
    funding = pd.DataFrame(columns=["calc_time", "funding_interval_hours", "last_funding_rate"])
    p1 = build_causal_5m_panel(klines, prem, metrics, funding, start_ms, ot[-1], cfg)
    p2 = build_causal_5m_panel(
        klines, prem, metrics.iloc[perm].reset_index(drop=True), funding, start_ms, ot[-1], cfg
    )
    pd.testing.assert_frame_equal(p1, p2)
