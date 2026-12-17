"""Unit tests for the frozen 47-month (2021-2024) independent Hawkes holdout audit."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from research.phase_transition.config import parse_utc_ms
from research.phase_transition.evaluation import PortfolioMetrics
from research.phase_transition.hawkes_audit import (
    ONE_HOUR_MS,
    build_causal_1h_panel,
    classify_independent_4y_verdict,
    resample_1h_to_4h,
)


def test_build_causal_1h_panel_and_4h_resample_funding_conservation() -> None:
    start_ms = parse_utc_ms("2021-01-01T00:00:00Z")
    n_bars = 10  # 2 complete 4h buckets + 1 incomplete 4h bucket (2 bars).
    ot = np.arange(start_ms, start_ms + n_bars * ONE_HOUR_MS, ONE_HOUR_MS, dtype=np.int64)
    klines = pd.DataFrame(
        {
            "open_time": ot,
            "open": np.full(n_bars, 100.0),
            "high": np.full(n_bars, 102.0),
            "low": np.full(n_bars, 99.0),
            "close": np.full(n_bars, 101.0),
            "volume": np.full(n_bars, 50.0),
            "close_time": ot + (ONE_HOUR_MS - 1),
            "quote_volume": np.full(n_bars, 5000.0),
            "count": np.full(n_bars, 20, dtype=np.int64),
            "taker_buy_volume": np.full(n_bars, 30.0),
            "taker_buy_quote_volume": np.full(n_bars, 3000.0),
            "ignore": 0,
        }
    )
    # 00:00:00.002 is before start_ms bar (belongs to prior day), 08:00:00.006 closes bar 7.
    funding = pd.DataFrame(
        {
            "calc_time": [start_ms + 2, start_ms + 8 * ONE_HOUR_MS + 6],
            "funding_interval_hours": [8, 8],
            "last_funding_rate": [0.0002, 0.0005],
        }
    )
    p1h = build_causal_1h_panel(klines, funding, start_ms, ot[-1])
    assert p1h["funding_settlement_rate"].iloc[0] == pytest.approx(0.0)
    assert p1h["funding_settlement_rate"].iloc[7] == pytest.approx(0.0005)
    assert p1h["funding_settlement_rate"].sum() == pytest.approx(0.0005)

    p4h = resample_1h_to_4h(p1h)
    assert len(p4h) == 3
    assert list(p4h["kline_valid"]) == [True, True, False]
    assert p4h["funding_settlement_rate"].iloc[1] == pytest.approx(0.0005)
    assert p4h["volume"].iloc[0] == pytest.approx(200.0)


def test_classify_independent_4y_verdict_pass_and_fail() -> None:
    good = PortfolioMetrics(
        sharpe=0.85,
        total_return=0.60,
        profit_factor=1.40,
        total_trades=400,
        positive_symbols=5,
        active_symbols_ge10=6,
        min_trade_pnl=-0.12,
        per_symbol_return={"BTCUSDT": 0.60},
        per_symbol_trades={"BTCUSDT": 400},
    )
    v_pass = classify_independent_4y_verdict(
        base_metrics=good,
        stress_2x_return=0.25,
        p_raw_base=0.012,
        single_shock_base_sharpe=-0.4,
        b1_base_sharpe=0.1,
        b2_base_sharpe=-0.2,
        positive_years=3,
        min_trades=100,
    )
    assert v_pass.verdict == "SURVIVED_INDEPENDENT_4Y"
    assert v_pass.failed_gates == ()

    v_fail = classify_independent_4y_verdict(
        base_metrics=good,
        stress_2x_return=0.25,
        p_raw_base=0.08,
        single_shock_base_sharpe=-0.4,
        b1_base_sharpe=0.1,
        b2_base_sharpe=-0.2,
        positive_years=2,
        min_trades=100,
    )
    assert v_fail.verdict == "FALSIFIED_INDEPENDENT_4Y"
    assert any("p_raw_base" in g for g in v_fail.failed_gates)
    assert any("pos_years" in g for g in v_fail.failed_gates)
