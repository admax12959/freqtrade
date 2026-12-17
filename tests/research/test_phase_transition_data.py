"""Unit tests for causal 4-stream data alignment, resampling, and completeness gate."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from research.phase_transition.config import FIVE_MIN_MS, TournamentConfig, parse_utc_ms
from research.phase_transition.data import (
    build_causal_5m_panel,
    resample_panel_15m,
    validate_panel_completeness,
)


def _make_raw_frames(
    start_ms: int,
    n_bars: int,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    open_times = np.arange(start_ms, start_ms + n_bars * FIVE_MIN_MS, FIVE_MIN_MS, dtype=np.int64)
    klines = pd.DataFrame(
        {
            "open_time": open_times,
            "open": np.linspace(100.0, 110.0, n_bars),
            "high": np.linspace(101.0, 111.0, n_bars),
            "low": np.linspace(99.0, 109.0, n_bars),
            "close": np.linspace(100.5, 110.5, n_bars),
            "volume": np.full(n_bars, 50.0),
            "close_time": open_times + (FIVE_MIN_MS - 1),
            "quote_volume": np.full(n_bars, 5000.0),
            "count": np.full(n_bars, 100, dtype=np.int64),
            "taker_buy_volume": np.full(n_bars, 28.0),
            "taker_buy_quote_volume": np.full(n_bars, 2800.0),
            "ignore": 0,
        }
    )
    prem = pd.DataFrame(
        {
            "open_time": open_times,
            "open": np.full(n_bars, 0.0001),
            "high": np.full(n_bars, 0.0003),
            "low": np.full(n_bars, -0.0002),
            "close": np.full(n_bars, 0.0002),
            "volume": 0.0,
            "close_time": open_times + (FIVE_MIN_MS - 1),
            "quote_volume": 0.0,
            "count": 60,
            "taker_buy_volume": 0.0,
            "taker_buy_quote_volume": 0.0,
            "ignore": 0,
        }
    )
    metrics = pd.DataFrame(
        {
            "create_time": pd.to_datetime(open_times, unit="ms", utc=True).strftime(
                "%Y-%m-%d %H:%M:%S"
            ),
            "symbol": "BTCUSDT",
            "sum_open_interest": np.linspace(1000.0, 1200.0, n_bars),
            "sum_open_interest_value": np.linspace(100_000.0, 120_000.0, n_bars),
            "count_toptrader_long_short_ratio": np.full(n_bars, 1.1),
            "sum_toptrader_long_short_ratio": np.full(n_bars, 1.3),
            "count_long_short_ratio": np.full(n_bars, 0.9),
            "sum_taker_long_short_vol_ratio": np.full(n_bars, 1.0),
        }
    )
    funding = pd.DataFrame(
        {
            "calc_time": [start_ms + 3 * FIVE_MIN_MS + 4, start_ms + 6 * FIVE_MIN_MS - 2],
            "funding_interval_hours": [8, 8],
            "last_funding_rate": [0.0005, -0.0003],
        }
    )
    return (klines, prem, metrics, funding)


def test_unsorted_metrics_and_causal_1ms_isolation() -> None:
    cfg = TournamentConfig()
    start_ms = parse_utc_ms("2025-01-01T00:00:00Z")
    klines, prem, metrics, funding = _make_raw_frames(start_ms, 12)

    # Deliberately scramble metrics row order (simulating real Binance Vision daily metrics CSV).
    scrambled = metrics.iloc[[5, 0, 11, 2, 8, 1, 9, 3, 7, 4, 10, 6]].reset_index(drop=True)
    panel_sorted = build_causal_5m_panel(
        klines, prem, metrics, funding, start_ms, start_ms + 11 * FIVE_MIN_MS, cfg
    )
    panel_scrambled = build_causal_5m_panel(
        klines, prem, scrambled, funding, start_ms, start_ms + 11 * FIVE_MIN_MS, cfg
    )
    pd.testing.assert_frame_equal(panel_sorted, panel_scrambled)

    # Bar 0 (00:00:00..00:04:59.999) MUST match 00:00:00 snapshot, NOT 00:05:00 snapshot.
    assert panel_sorted["sum_open_interest"].iloc[0] == pytest.approx(1000.0)


def test_metrics_stale_gap_sets_invalid() -> None:
    cfg = TournamentConfig()
    start_ms = parse_utc_ms("2025-01-01T00:00:00Z")
    klines, prem, metrics, funding = _make_raw_frames(start_ms, 10)
    # Keep only bar 0 snapshot so bars beyond 15 minutes become stale.
    sparse_metrics = metrics.iloc[[0]].copy()
    panel = build_causal_5m_panel(
        klines, prem, sparse_metrics, funding, start_ms, start_ms + 9 * FIVE_MIN_MS, cfg
    )
    assert bool(panel["metrics_valid"].iloc[0]) is True
    assert bool(panel["metrics_valid"].iloc[2]) is True
    assert bool(panel["metrics_valid"].iloc[3]) is False
    assert bool(panel["metrics_valid"].iloc[9]) is False


def test_funding_jitter_attribution_and_no_negative_jitter_lookahead() -> None:
    cfg = TournamentConfig()
    start_ms = parse_utc_ms("2025-01-01T00:00:00Z")
    klines, prem, metrics, funding = _make_raw_frames(start_ms, 10)
    panel = build_causal_5m_panel(
        klines, prem, metrics, funding, start_ms, start_ms + 9 * FIVE_MIN_MS, cfg
    )

    # Settlement at start + 3*5m + 4ms closes bar 2 (index 2: [2*5m, 3*5m-1ms]).
    assert panel["funding_settlement_rate"].iloc[2] == pytest.approx(0.0005)
    assert panel["funding_settlement_rate"].iloc[3] == pytest.approx(0.0)

    # Negative-jitter settlement at start + 6*5m - 2ms closes bar 5 (index 5).
    assert panel["funding_settlement_rate"].iloc[5] == pytest.approx(-0.0003)
    # Crucially, bar 5's feature last_funding_rate MUST NOT see the -2ms future settlement!
    assert panel["last_funding_rate"].iloc[5] == pytest.approx(0.0005)
    # Bar 6 (strictly after settlement) sees -0.0003.
    assert panel["last_funding_rate"].iloc[6] == pytest.approx(-0.0003)


def test_resample_15m_causal_and_incomplete_bucket_invalid() -> None:
    cfg = TournamentConfig()
    start_ms = parse_utc_ms("2025-01-01T00:00:00Z")
    # 7 bars = 2 complete 15m buckets (bars 0..2, 3..5) + 1 incomplete bucket (bar 6).
    klines, prem, metrics, funding = _make_raw_frames(start_ms, 7)
    panel_5m = build_causal_5m_panel(
        klines, prem, metrics, funding, start_ms, start_ms + 6 * FIVE_MIN_MS, cfg
    )
    panel_15m = resample_panel_15m(panel_5m)

    assert len(panel_15m) == 3
    assert bool(panel_15m["kline_valid"].iloc[0]) is True
    assert bool(panel_15m["kline_valid"].iloc[1]) is True
    assert bool(panel_15m["kline_valid"].iloc[2]) is False
    # Bucket 0 (00:00-00:15) captures bar 2's funding settlement (00:15:00.004).
    assert panel_15m["funding_settlement_rate"].iloc[0] == pytest.approx(0.0005)
    assert panel_15m["funding_settlement_rate"].iloc[1] == pytest.approx(-0.0003)
    assert panel_15m["volume"].iloc[0] == pytest.approx(150.0)


def test_completeness_gate_rejects_broken_panel() -> None:
    cfg = TournamentConfig(
        symbols=("BTCUSDT",),
        dev_start_iso="2025-01-01T00:00:00Z",
        dev_end_iso="2025-01-01T00:25:00Z",
        oos_start_iso="2025-01-01T00:30:00Z",
        oos_end_iso="2025-01-01T00:55:00Z",
    )
    start_ms = cfg.dev_start_ms
    klines, prem, metrics, funding = _make_raw_frames(start_ms, 12)
    panel = build_causal_5m_panel(klines, prem, metrics, funding, start_ms, cfg.oos_end_ms, cfg)
    audit = validate_panel_completeness({"BTCUSDT": panel}, cfg)
    assert audit["BTCUSDT"]["dev"]["kline_valid_ratio"] == pytest.approx(1.0)

    # Break metrics coverage in OOS below 95%.
    broken = panel.copy()
    broken.loc[broken["open_time"] >= cfg.oos_start_ms, "metrics_valid"] = False
    with pytest.raises(ValueError, match="Data completeness gate failed"):
        validate_panel_completeness({"BTCUSDT": broken}, cfg)
