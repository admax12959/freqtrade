"""Unit and Hypothesis property tests for Round 2 1h/4h regime falsification."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from research.phase_transition.cli import main as cli_main
from research.phase_transition.config import (
    FIVE_MIN_MS,
    R2H1Params,
    R2H2Params,
    R2H3Params,
    TournamentConfig,
    parse_utc_ms,
)
from research.phase_transition.data import build_causal_5m_panel, resample_panel
from research.phase_transition.evaluation import holm_bonferroni
from research.phase_transition.regime_hypotheses import (
    bocpd_nig_logspace,
    causal_filtered_quantile,
    causal_standardized_returns,
    compute_features_r2_h1,
    compute_features_r2_h2,
    compute_features_r2_h3,
    make_decide_r2_h1,
    make_decide_r2_h2,
    make_decide_r2_h3,
    order3_permutation_entropy,
)
from research.phase_transition.simulator import PositionState, StrategyState, run_simulation


def _synth_1h_panel(seed: int, n_bars: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    start_ms = parse_utc_ms("2025-01-01T00:00:00Z")
    step_ms = 3_600_000
    ot = np.arange(start_ms, start_ms + n_bars * step_ms, step_ms, dtype=np.int64)
    rets = rng.normal(0.0, 0.015, size=n_bars)
    # Inject occasional 4-sigma shocks so Hawkes and BOCPD exercise tails.
    shock_idx = rng.choice(n_bars, size=max(3, n_bars // 20), replace=False)
    rets[shock_idx] += rng.choice([-0.08, 0.08], size=len(shock_idx))
    closes = 100.0 * np.exp(np.cumsum(rets))
    opens = np.empty_like(closes)
    opens[0] = 100.0
    opens[1:] = closes[:-1] * np.exp(rng.normal(0.0, 0.002, size=n_bars - 1))
    highs = np.maximum(opens, closes) * (1.0 + np.abs(rng.normal(0.0, 0.005, size=n_bars)))
    lows = np.minimum(opens, closes) * np.maximum(
        0.5, 1.0 - np.abs(rng.normal(0.0, 0.005, size=n_bars))
    )
    q_vol = rng.uniform(50_000.0, 5_000_000.0, size=n_bars)
    tb_ratio = rng.uniform(0.1, 0.9, size=n_bars)
    oi = 10_000.0 * np.exp(np.cumsum(rng.normal(0.0, 0.02, size=n_bars)))
    oiv = oi * closes

    k_valid = rng.random(n_bars) > 0.03
    k_valid[0] = True
    k_valid[-1] = True
    p_valid = rng.random(n_bars) > 0.03
    m_valid = rng.random(n_bars) > 0.05
    po = rng.normal(0.0, 0.0004, size=n_bars)
    pc = po + rng.normal(0.0, 0.0003, size=n_bars)
    ph = np.maximum(po, pc) + np.abs(rng.normal(0.0, 0.0002, size=n_bars))
    pl = np.minimum(po, pc) - np.abs(rng.normal(0.0, 0.0002, size=n_bars))

    f_settle = np.where((np.arange(n_bars) % 8) == 7, rng.normal(0.0001, 0.0003, size=n_bars), 0.0)
    last_f = (
        pd.Series(np.where(f_settle != 0.0, f_settle, np.nan))
        .ffill()
        .fillna(0.0001)
        .to_numpy(dtype=np.float64)
    )

    return pd.DataFrame(
        {
            "open_time": ot,
            "close_time": ot + (step_ms - 1),
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": q_vol / opens,
            "quote_volume": q_vol,
            "count": rng.integers(100, 10_000, size=n_bars, dtype=np.int64),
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
            "count_long_short_ratio": np.exp(rng.normal(0.0, 0.35, size=n_bars)),
            "sum_toptrader_long_short_ratio": np.exp(rng.normal(0.0, 0.35, size=n_bars)),
            "metrics_valid": m_valid,
            "last_funding_rate": last_f,
            "funding_settlement_rate": f_settle,
        }
    )


def test_resample_1h_and_4h_conservation_and_dedup() -> None:
    cfg = TournamentConfig()
    start_ms = parse_utc_ms("2025-01-01T00:00:00Z")
    # 50 bars = 4 complete 1h buckets + 1 incomplete 1h (2 bars); 1 complete 4h + 1 incomplete 4h.
    n_bars = 50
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
            "count": np.full(n_bars, 5, dtype=np.int64),
            "taker_buy_volume": np.full(n_bars, 6.0),
            "taker_buy_quote_volume": np.full(n_bars, 600.0),
            "ignore": 0,
        }
    )
    prem = klines[["open_time", "open", "high", "low", "close"]].copy()
    prem["open"], prem["high"], prem["low"], prem["close"] = 0.0, 0.001, -0.001, 0.0
    metrics = pd.DataFrame(
        {
            "create_time": pd.to_datetime(ot, unit="ms", utc=True).strftime("%Y-%m-%d %H:%M:%S"),
            "symbol": "BTCUSDT",
            "sum_open_interest": np.full(n_bars, 1000.0),
            "sum_open_interest_value": np.full(n_bars, 100_000.0),
            "count_toptrader_long_short_ratio": np.full(n_bars, 1.1),
            "sum_toptrader_long_short_ratio": np.full(n_bars, 1.2),
            "count_long_short_ratio": np.full(n_bars, 0.9),
            "sum_taker_long_short_vol_ratio": np.full(n_bars, 1.0),
        }
    )
    funding = pd.DataFrame(
        {
            "calc_time": [start_ms + 12 * FIVE_MIN_MS + 4, start_ms + 48 * FIVE_MIN_MS - 2],
            "funding_interval_hours": [8, 8],
            "last_funding_rate": [0.0004, -0.0002],
        }
    )
    p5 = build_causal_5m_panel(klines, prem, metrics, funding, start_ms, ot[-1], cfg)
    # Duplicate a row to ensure resample_panel deduplicates before counting bucket rows.
    p5_dup = pd.concat([p5, p5.iloc[[0]]], ignore_index=True)

    p1h = resample_panel(p5_dup, 60)
    assert len(p1h) == 5
    assert list(p1h["kline_valid"]) == [True, True, True, True, False]
    assert p1h["volume"].iloc[0] == pytest.approx(120.0)
    assert p1h["funding_settlement_rate"].sum() == pytest.approx(0.0002)

    p4h = resample_panel(p5_dup, 240)
    assert len(p4h) == 2
    assert list(p4h["kline_valid"]) == [True, False]
    assert p4h["volume"].iloc[0] == pytest.approx(480.0)
    assert p4h["funding_settlement_rate"].iloc[0] == pytest.approx(0.0002)


@settings(max_examples=15, deadline=None)
@given(
    seed=st.integers(min_value=1, max_value=5_000),
    cutoff=st.integers(min_value=60, max_value=110),
)
def test_property_r2_strict_causality(seed: int, cutoff: int) -> None:
    """Mutating any bar strictly after cutoff T must produce bit-identical state for t <= T."""
    cfg = TournamentConfig()
    pa = _synth_1h_panel(seed, 130)
    pb = pa.copy()
    pb.loc[cutoff + 1 :, "open"] *= 2.5
    pb.loc[cutoff + 1 :, "close"] *= 3.1
    pb.loc[cutoff + 1 :, "high"] *= 3.5
    pb.loc[cutoff + 1 :, "low"] *= 0.4
    pb.loc[cutoff + 1 :, "sum_open_interest"] *= 4.0
    pb.loc[cutoff + 1 :, "count_long_short_ratio"] = 0.2
    pb.loc[cutoff + 1 :, "last_funding_rate"] = 0.01

    p1 = R2H1Params(hazard_h=1.0 / 48.0, w_pe=12, pe_max=0.95)
    p2 = R2H2Params(z_quake=1.5, decay_tau=6, q_crit=0.80)
    p3 = R2H3Params(w_slow=16, q_crit=0.80, h_c=0.05)

    cases = [
        (
            lambda df: compute_features_r2_h1(df, p1, cfg, tf_hours=4, no_bocpd_ablation=False),
            make_decide_r2_h1(p1, no_bocpd_ablation=False),
        ),
        (
            lambda df: compute_features_r2_h1(df, p1, cfg, tf_hours=4, no_bocpd_ablation=True),
            make_decide_r2_h1(p1, no_bocpd_ablation=True),
        ),
        (
            lambda df: compute_features_r2_h2(df, p2, cfg, tf_hours=4, single_shock_ablation=False),
            make_decide_r2_h2(p2, single_shock_ablation=False),
        ),
        (
            lambda df: compute_features_r2_h2(df, p2, cfg, tf_hours=4, single_shock_ablation=True),
            make_decide_r2_h2(p2, single_shock_ablation=True),
        ),
        (
            lambda df: compute_features_r2_h3(
                df, p3, cfg, tf_hours=4, atr_ablation=False, raw_dipole_diag=False
            ),
            make_decide_r2_h3(p3),
        ),
        (
            lambda df: compute_features_r2_h3(
                df, p3, cfg, tf_hours=4, atr_ablation=True, raw_dipole_diag=False
            ),
            make_decide_r2_h3(p3),
        ),
        (
            lambda df: compute_features_r2_h3(
                df, p3, cfg, tf_hours=4, atr_ablation=False, raw_dipole_diag=True
            ),
            make_decide_r2_h3(p3),
        ),
    ]

    for feat_fn, dec_fn in cases:
        fa = feat_fn(pa)
        fb = feat_fn(pb)
        for key in fa:
            np.testing.assert_array_equal(fa[key][: cutoff + 1], fb[key][: cutoff + 1])
        sa = run_simulation(pa, fa, dec_fn, cfg.base_cost)
        sb = run_simulation(pb, fb, dec_fn, cfg.base_cost)
        np.testing.assert_array_equal(sa.positions[: cutoff + 1], sb.positions[: cutoff + 1])


@settings(max_examples=20, deadline=None)
@given(
    seed=st.integers(min_value=1, max_value=5_000),
    flat_prices=st.booleans(),
)
def test_property_bocpd_simplex_pe_bounds_and_zero_coldstart_spike(
    seed: int,
    flat_prices: bool,
) -> None:
    """BOCPD posterior sums to 1, PE in [0,1], and bars 0..min_vol have zero div-by-0 spike."""
    cfg = TournamentConfig()
    panel = _synth_1h_panel(seed, 420)
    if flat_prices:
        panel["open"] = 100.0
        panel["high"] = 100.0
        panel["low"] = 100.0
        panel["close"] = 100.0

    z_arr, std_valid = causal_standardized_returns(panel, scale_win=48, eps=cfg.eps)
    # First 12 bars MUST have std_valid=False and z=0.0 (eliminates bar-2 1e9 explosion).
    assert not np.any(std_valid[:12])
    assert np.all(z_arr[:12] == 0.0)
    assert np.all(np.isfinite(z_arr))
    assert np.all(np.abs(z_arr) <= 10.0)

    p_break, mu_hat, snr, prob_sum = bocpd_nig_logspace(
        z_arr, std_valid, hazard_h=1.0 / 48.0, eps=cfg.eps
    )
    assert np.all(np.isfinite(p_break))
    assert np.all(np.isfinite(mu_hat))
    assert np.all(np.isfinite(snr))
    assert np.all((p_break >= 0.0) & (p_break <= 1.0 + 1e-12))
    np.testing.assert_allclose(prob_sum, 1.0, atol=1e-11, rtol=0.0)

    pe, _ = order3_permutation_entropy(
        panel["close"].to_numpy(dtype=np.float64),
        panel["kline_valid"].to_numpy(dtype=bool),
        w_pe=24,
    )
    assert np.all(np.isfinite(pe))
    assert np.all((pe >= 0.0) & (pe <= 1.0))


def test_hawkes_chatter_free_no_reentry_without_fresh_shock() -> None:
    """After exiting on <0.5*entry_metric, no re-entry occurs without a fresh shock."""
    params = R2H2Params(z_quake=1.5, decay_tau=6, q_crit=0.80)
    decide = make_decide_r2_h2(params, single_shock_ablation=False)
    feat = {
        "valid": np.array([True, True, True]),
        "ready": np.array([True, True, True]),
        "s_t": np.array([5.0, 0.1, 0.1]),  # Fresh shock on bar 0 only; bars 1-2 have no shock.
        "lam_tot": np.array([10.0, 4.9, 4.5]),  # Bar 1 drops < 5.0 -> exit; bar 2 still > q_thresh.
        "dom": np.array([1.0, 1.0, 1.0]),
        "q_thresh": np.array([2.5, 2.5, 2.5]),
    }
    st0 = StrategyState(pos=PositionState.FLAT)
    p0, st1 = decide(st0, feat, 0)
    assert p0 == PositionState.LONG
    assert st1.entry_metric == pytest.approx(10.0)

    p1, st2 = decide(st1, feat, 1)
    assert p1 == PositionState.FLAT  # Exited cleanly (< 0.5 * 10.0).

    p2, _ = decide(st2, feat, 2)
    assert p2 == PositionState.FLAT  # MUST NOT chatter back into LONG without fresh shock!


def test_positive_only_quantile_avoids_zero_collapse() -> None:
    """90% zero values during deleveraging must NOT collapse positive-only quantile to 0.0."""
    vals = np.zeros(100, dtype=np.float64)
    vals[:15] = np.linspace(0.001, 0.015, 15)
    pos_mask = vals > 0.0
    q_arr, ready = causal_filtered_quantile(vals, pos_mask, capacity=50, min_samples=10, q=0.80)
    assert not np.any(ready[:10])
    assert bool(ready[99]) is True
    assert q_arr[99] > 0.010  # Positive quantile stays well above 0.0 despite 85 trailing zeros.


def test_cumulative_holm_m6_and_cli_run_r2_missing_cache(tmp_path: Path) -> None:
    local = holm_bonferroni({"R2_H1": 0.01, "R2_H2": 0.2, "R2_H3": 0.5}, family_size=3)
    cum = holm_bonferroni(
        {
            "R1_H2": 1.0,
            "R1_H1": 1.0,
            "R1_H4": 1.0,
            "R2_H1": 0.01,
            "R2_H2": 0.2,
            "R2_H3": 0.5,
        },
        family_size=6,
    )
    assert local["R2_H1"] == pytest.approx(0.03)
    assert cum["R2_H1"] == pytest.approx(0.06)  # Strict Second-Look penalty: 6x instead of 3x!

    code = cli_main(["run-r2", "--cache-dir", str(tmp_path)])
    assert code == 1
