"""Unit tests for Dev L1 plateau lock, synchronized circular-shift null, Holm, verdicts, and CLI."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from research.phase_transition.cli import main as cli_main
from research.phase_transition.config import FIVE_MIN_MS, SurvivalGate, TournamentConfig
from research.phase_transition.data import panel_path
from research.phase_transition.evaluation import (
    PortfolioMetrics,
    Verdict,
    classify_verdict,
    holm_bonferroni,
    select_dev_params,
    synchronized_circular_shift_null,
)
from research.phase_transition.simulator import PositionState, StrategyState, run_simulation


@dataclass(frozen=True)
class _ToyParam:
    score_id: int
    trades_ok: bool


def _dummy_metrics(
    sharpe: float,
    pf: float = 1.5,
    trades: int = 100,
    pos_syms: int = 4,
    act_syms: int = 4,
    total_ret: float = 0.25,
) -> PortfolioMetrics:
    return PortfolioMetrics(
        sharpe=sharpe,
        total_return=total_ret,
        profit_factor=pf,
        total_trades=trades,
        positive_symbols=pos_syms,
        active_symbols_ge10=act_syms,
        min_trade_pnl=-0.05,
        per_symbol_return={"BTCUSDT": total_ret},
        per_symbol_trades={"BTCUSDT": trades},
    )


def test_holm_bonferroni_monotonic_step_down() -> None:
    adj = holm_bonferroni({"H2": 0.01, "H1": 0.02, "H4": 0.04}, family_size=3)
    assert adj["H2"] == pytest.approx(0.03)
    assert adj["H1"] == pytest.approx(0.04)
    assert adj["H4"] == pytest.approx(0.04)

    # Monotonic enforcement when rank 2 raw * 2 < rank 1 raw * 3.
    adj2 = holm_bonferroni({"H2": 0.015, "H1": 0.016, "H4": 0.50}, family_size=3)
    assert adj2["H2"] == pytest.approx(0.045)
    assert adj2["H1"] == pytest.approx(0.045)
    assert adj2["H4"] == pytest.approx(0.50)


def test_classify_verdict_four_way_mutually_exclusive() -> None:
    gate = SurvivalGate()

    # 1. Insufficient Dev events -> FALSIFIED_PHYSICS
    r1 = classify_verdict(
        dev_selected=False,
        base_metrics=None,
        zero_metrics=None,
        stress_2x_total_return=0.0,
        base_holm_p=1.0,
        zero_holm_p=1.0,
        own_n1_base_sharpe=0.0,
        own_n1_zero_sharpe=0.0,
        baseline_max_base_sharpe=0.0,
        baseline_max_zero_sharpe=0.0,
        confounder_passed=True,
        gate=gate,
    )
    assert r1.verdict == Verdict.FALSIFIED_PHYSICS
    assert r1.reason == "INSUFFICIENT_DEV_EVENTS"

    # 2. All gates passed -> SURVIVED
    r2 = classify_verdict(
        dev_selected=True,
        base_metrics=_dummy_metrics(sharpe=1.1),
        zero_metrics=_dummy_metrics(sharpe=1.5),
        stress_2x_total_return=0.10,
        base_holm_p=0.01,
        zero_holm_p=0.005,
        own_n1_base_sharpe=0.6,
        own_n1_zero_sharpe=0.8,
        baseline_max_base_sharpe=0.4,
        baseline_max_zero_sharpe=0.5,
        confounder_passed=True,
        gate=gate,
    )
    assert r2.verdict == Verdict.SURVIVED

    # 3. Good base Sharpe but beaten by N1 ablation -> FALSIFIED_ABLATION (short-circuits FRICTION)
    r3 = classify_verdict(
        dev_selected=True,
        base_metrics=_dummy_metrics(sharpe=0.8),
        zero_metrics=_dummy_metrics(sharpe=1.4),
        stress_2x_total_return=0.05,
        base_holm_p=0.02,
        zero_holm_p=0.01,
        own_n1_base_sharpe=0.9,
        own_n1_zero_sharpe=0.7,
        baseline_max_base_sharpe=0.3,
        baseline_max_zero_sharpe=0.3,
        confounder_passed=True,
        gate=gate,
    )
    assert r3.verdict == Verdict.FALSIFIED_ABLATION
    assert "BEATEN_BY_OWN_N1_ABLATION" in r3.reason

    # 4. Fails base gates, passes 0 bps physical layer -> FALSIFIED_FRICTION
    r4 = classify_verdict(
        dev_selected=True,
        base_metrics=_dummy_metrics(sharpe=-0.2, pf=0.95, total_ret=-0.05),
        zero_metrics=_dummy_metrics(sharpe=1.2),
        stress_2x_total_return=-0.15,
        base_holm_p=0.60,
        zero_holm_p=0.01,
        own_n1_base_sharpe=-0.3,
        own_n1_zero_sharpe=0.5,
        baseline_max_base_sharpe=0.1,
        baseline_max_zero_sharpe=0.4,
        confounder_passed=True,
        gate=gate,
    )
    assert r4.verdict == Verdict.FALSIFIED_FRICTION

    # 5. Fails both layers -> FALSIFIED_PHYSICS
    r5 = classify_verdict(
        dev_selected=True,
        base_metrics=_dummy_metrics(sharpe=-0.5, pf=0.8, total_ret=-0.1),
        zero_metrics=_dummy_metrics(sharpe=0.1, pf=1.02, total_ret=0.01),
        stress_2x_total_return=-0.2,
        base_holm_p=0.80,
        zero_holm_p=0.40,
        own_n1_base_sharpe=0.0,
        own_n1_zero_sharpe=0.2,
        baseline_max_base_sharpe=0.0,
        baseline_max_zero_sharpe=0.2,
        confounder_passed=True,
        gate=gate,
    )
    assert r5.verdict == Verdict.FALSIFIED_PHYSICS


def test_select_dev_params_blocks_oos_leakage_and_prefers_plateau() -> None:
    cfg = TournamentConfig(
        symbols=("BTCUSDT",),
        dev_start_iso="2025-01-01T00:00:00Z",
        dev_end_iso="2025-01-02T23:55:00Z",
        oos_start_iso="2025-01-03T00:00:00Z",
        oos_end_iso="2025-01-04T23:55:00Z",
        survival_gate=SurvivalGate(min_dev_trades=5),
    )
    n_bars = 576  # 2 days
    ot = np.arange(
        cfg.dev_start_ms,
        cfg.dev_start_ms + n_bars * FIVE_MIN_MS,
        FIVE_MIN_MS,
        dtype=np.int64,
    )
    # Construct alternating trend blocks so we can craft deterministic sharpe per grid point.
    prices = 100.0 + 2.0 * np.sin(np.linspace(0.0, 18.0 * np.pi, n_bars))
    df_dev = pd.DataFrame(
        {
            "open_time": ot,
            "close_time": ot + (FIVE_MIN_MS - 1),
            "open": prices,
            "high": prices + 0.5,
            "low": prices - 0.5,
            "close": prices,
            "kline_valid": np.ones(n_bars, dtype=bool),
            "funding_settlement_rate": np.zeros(n_bars, dtype=np.float64),
        }
    )

    # Leakage guard check: timestamp past dev_end_ms must raise ValueError.
    df_leak = df_dev.copy()
    df_leak.loc[len(df_leak) - 1, "open_time"] = cfg.oos_start_ms
    with pytest.raises(ValueError, match="OOS timestamp leaked"):
        select_dev_params(
            {"BTCUSDT": df_leak},
            (((0,), _ToyParam(0, True)),),
            lambda _p: (lambda d: {"n": np.arange(len(d))}),
            lambda _p: (lambda s, _f, _i: (PositionState.FLAT, s)),
            cfg,
        )

    # Ineligible center point (0 trades) must NEVER be selected even if neighbors are positive.
    def make_dec(p: _ToyParam):
        def dec(
            s: StrategyState,
            _f: dict[str, np.ndarray],
            idx: int,
        ) -> tuple[PositionState, StrategyState]:
            if not p.trades_ok:
                return (PositionState.FLAT, StrategyState(pos=PositionState.FLAT))
            # Trade every 20 bars to exceed min_dev_trades=5.
            t = PositionState.LONG if (idx % 20) < 10 else PositionState.SHORT
            return (t, StrategyState(pos=t))

        return dec

    grid = (
        ((0,), _ToyParam(0, True)),
        ((1,), _ToyParam(1, False)),  # Ineligible center!
        ((2,), _ToyParam(2, True)),
    )
    sel = select_dev_params(
        {"BTCUSDT": df_dev},
        grid,
        lambda _p: (lambda d: {"n": np.arange(len(d))}),
        make_dec,
        cfg,
    )
    assert sel.selected_index in {(0,), (2,)}
    assert sel.selected_index != (1,)


def test_synchronized_circular_shift_null_determinism() -> None:
    cfg = TournamentConfig(symbols=("BTCUSDT", "ETHUSDT"), n_null_shifts=50, rng_seed=42)
    n_bars = 200
    ot = np.arange(
        cfg.oos_start_ms,
        cfg.oos_start_ms + n_bars * FIVE_MIN_MS,
        FIVE_MIN_MS,
        dtype=np.int64,
    )
    rng = np.random.default_rng(7)
    panels: dict[str, pd.DataFrame] = {}
    sims = {}
    for sym in cfg.symbols:
        px = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.005, size=n_bars)))
        df = pd.DataFrame(
            {
                "open_time": ot,
                "close_time": ot + (FIVE_MIN_MS - 1),
                "open": px,
                "high": px * 1.002,
                "low": px * 0.998,
                "close": px,
                "kline_valid": np.ones(n_bars, dtype=bool),
                "funding_settlement_rate": np.zeros(n_bars, dtype=np.float64),
            }
        )
        panels[sym] = df
        targets = np.where((np.arange(n_bars) % 16) < 8, 1, 0)
        def _follow(
            _s: StrategyState,
            f: dict[str, np.ndarray],
            i: int,
        ) -> tuple[PositionState, StrategyState]:
            p = PositionState(int(f["t"][i]))
            return (p, StrategyState(pos=p))

        sims[sym] = run_simulation(df, {"t": targets}, _follow, cfg.base_cost)

    res1 = synchronized_circular_shift_null(panels, sims, 0.0, cfg.base_cost, cfg)
    res2 = synchronized_circular_shift_null(panels, sims, 0.0, cfg.base_cost, cfg)
    assert res1 == res2
    assert 0.0 < res1["p_raw"] <= 1.0


def test_cli_run_fails_cleanly_when_cache_missing(tmp_path: Path) -> None:
    code = cli_main(["run", "--cache-dir", str(tmp_path)])
    assert code == 1
    assert not panel_path(tmp_path, "BTCUSDT").exists()
