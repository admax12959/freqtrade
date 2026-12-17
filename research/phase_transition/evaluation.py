"""Dev L1 plateau selection, synchronized circular-shift null, Holm correction, and verdicts."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any

import numpy as np
import pandas as pd

from research.phase_transition.config import (
    CostModel,
    SurvivalGate,
    TournamentConfig,
    build_b1_grid,
    build_b2_grid,
    build_h1_grid,
    build_h2_grid,
    build_h2_pearson_grid,
    build_h4_grid,
    build_h4_no_perc_grid,
    build_r2_b2_grid,
    build_r2_h1_grid,
    build_r2_h1_no_bocpd_grid,
    build_r2_h2_grid,
    build_r2_h2_single_shock_grid,
    build_r2_h3_grid,
)
from research.phase_transition.hypotheses import (
    compute_features_b0,
    compute_features_b1,
    compute_features_b2,
    compute_features_h1,
    compute_features_h2,
    compute_features_h4,
    make_decide_b0,
    make_decide_b1,
    make_decide_b2,
    make_decide_h1,
    make_decide_h2,
    make_decide_h4,
)
from research.phase_transition.regime_hypotheses import (
    compute_features_r2_h1,
    compute_features_r2_h2,
    compute_features_r2_h3,
    make_decide_r2_h1,
    make_decide_r2_h2,
    make_decide_r2_h3,
)
from research.phase_transition.simulator import (
    PositionState,
    SimulationResult,
    StrategyState,
    run_simulation,
    simulate_positions_fast,
)


SQRT_365 = math.sqrt(365.0)


class Verdict(Enum):
    """Mutually exclusive four-way empirical falsification verdict."""

    SURVIVED = "SURVIVED"
    FALSIFIED_ABLATION = "FALSIFIED_ABLATION"
    FALSIFIED_FRICTION = "FALSIFIED_FRICTION"
    FALSIFIED_PHYSICS = "FALSIFIED_PHYSICS"


@dataclass(frozen=True)
class VerdictResult:
    """Final verdict plus diagnostic reason code."""

    verdict: Verdict
    reason: str


@dataclass(frozen=True)
class PortfolioMetrics:
    """Aggregated equal-weight portfolio metrics across all configured symbols."""

    sharpe: float
    total_return: float
    profit_factor: float
    total_trades: int
    positive_symbols: int
    active_symbols_ge10: int
    min_trade_pnl: float
    per_symbol_return: dict[str, float]
    per_symbol_trades: dict[str, int]


@dataclass(frozen=True)
class PlateauSelection:
    """Dev L1 plateau selection result."""

    selected_params: Any | None
    selected_index: tuple[int, ...] | None
    dev_sharpe: float
    plateau_score: float
    dev_trades: int
    grid_evaluated: int
    eligible_points: int


def annualized_daily_sharpe(daily_returns: np.ndarray, eps: float = 1e-12) -> float:
    """Compute annualized daily Sharpe (sqrt(365), ddof=1); returns 0.0 if degenerate."""
    if len(daily_returns) < 2:
        return 0.0
    std = float(np.std(daily_returns, ddof=1))
    if not math.isfinite(std) or std <= eps:
        return 0.0
    mean = float(np.mean(daily_returns))
    return (mean / std) * SQRT_365


def compute_profit_factor(trade_pnls: list[float]) -> float:
    """Ratio of gross winning trade PnL to gross losing trade PnL."""
    wins = sum(p for p in trade_pnls if p > 0.0)
    losses = sum(-p for p in trade_pnls if p < 0.0)
    if losses == 0.0:
        return float("inf") if wins > 0.0 else 0.0
    return wins / losses


def aggregate_portfolio(
    sim_by_sym: dict[str, SimulationResult],
    cfg: TournamentConfig,
) -> PortfolioMetrics:
    """Combine per-symbol simulations into an equal-weight daily portfolio."""
    symbols = list(sim_by_sym.keys())
    all_days = sorted({int(d) for res in sim_by_sym.values() for d in res.daily_dates.tolist()})
    if all_days:
        day_min, day_max = all_days[0], all_days[-1]
        n_days = day_max - day_min + 1
        port_daily = np.zeros(n_days, dtype=np.float64)
        for res in sim_by_sym.values():
            if len(res.daily_dates) > 0:
                idx = res.daily_dates - day_min
                port_daily[idx] += res.daily_returns
        port_daily /= max(len(symbols), 1)
    else:
        port_daily = np.array([], dtype=np.float64)

    all_trade_pnls: list[float] = []
    per_sym_ret: dict[str, float] = {}
    per_sym_trades: dict[str, int] = {}
    for sym, res in sim_by_sym.items():
        per_sym_ret[sym] = res.total_net_return
        per_sym_trades[sym] = len(res.trades)
        all_trade_pnls.extend(t.net_pnl for t in res.trades)

    pos_syms = sum(1 for r in per_sym_ret.values() if r > 0.0)
    act_syms = sum(
        1 for c in per_sym_trades.values() if c >= cfg.survival_gate.min_trades_per_active_symbol
    )
    return PortfolioMetrics(
        sharpe=annualized_daily_sharpe(port_daily, cfg.eps),
        total_return=float(np.sum(port_daily)),
        profit_factor=compute_profit_factor(all_trade_pnls),
        total_trades=len(all_trade_pnls),
        positive_symbols=pos_syms,
        active_symbols_ge10=act_syms,
        min_trade_pnl=min(all_trade_pnls) if all_trade_pnls else 0.0,
        per_symbol_return=per_sym_ret,
        per_symbol_trades=per_sym_trades,
    )


def _l1_distance(a: tuple[int, ...], b: tuple[int, ...]) -> int:
    return sum(abs(x - y) for x, y in zip(a, b, strict=True))


def _slice_features(features: dict[str, np.ndarray], mask: np.ndarray) -> dict[str, np.ndarray]:
    return {k: v[mask] for k, v in features.items()}


def evaluate_on_slice(
    full_panels: dict[str, pd.DataFrame],
    slice_start_ms: int,
    slice_end_ms: int,
    feature_fn: Callable[[pd.DataFrame], dict[str, np.ndarray]],
    decide_fn: Callable[[StrategyState, dict[str, Any], int], tuple[PositionState, StrategyState]],
    cost: CostModel,
) -> dict[str, SimulationResult]:
    """Compute strictly causal features on continuous panel, then simulate cold-start on slice."""
    results: dict[str, SimulationResult] = {}
    for sym, full_df in full_panels.items():
        full_feat = feature_fn(full_df)
        mask = (
            (full_df["open_time"].to_numpy(dtype=np.int64) >= slice_start_ms)
            & (full_df["open_time"].to_numpy(dtype=np.int64) <= slice_end_ms)
        )
        sub_df = full_df.loc[mask].reset_index(drop=True)
        sub_feat = _slice_features(full_feat, mask)
        results[sym] = run_simulation(sub_df, sub_feat, decide_fn, cost)
    return results


def select_dev_params[P](
    dev_panels: dict[str, pd.DataFrame],
    grid: tuple[tuple[tuple[int, ...], P], ...],
    make_feature_fn: Callable[[P], Callable[[pd.DataFrame], dict[str, np.ndarray]]],
    make_decide_fn: Callable[
        [P], Callable[[StrategyState, dict[str, Any], int], tuple[PositionState, StrategyState]]
    ],
    cfg: TournamentConfig,
) -> PlateauSelection:
    """Select single global parameter tuple via L1 Manhattan plateau median strictly on Dev."""
    for sym, df in dev_panels.items():
        if not df.empty and int(df["open_time"].max()) > cfg.dev_end_ms:
            raise ValueError(f"OOS timestamp leaked into Dev selection for {sym}")

    point_sharpe: dict[tuple[int, ...], float] = {}
    point_trades: dict[tuple[int, ...], int] = {}
    point_params: dict[tuple[int, ...], P] = {}

    for idx_tuple, params in grid:
        feat_fn = make_feature_fn(params)
        dec_fn = make_decide_fn(params)
        sim_map = {
            sym: run_simulation(df, feat_fn(df), dec_fn, cfg.base_cost)
            for sym, df in dev_panels.items()
        }
        metrics = aggregate_portfolio(sim_map, cfg)
        point_params[idx_tuple] = params
        point_trades[idx_tuple] = metrics.total_trades
        point_sharpe[idx_tuple] = (
            metrics.sharpe
            if metrics.total_trades >= cfg.survival_gate.min_dev_trades
            else float("-inf")
        )

    eligible = [
        idx for idx in point_params if point_trades[idx] >= cfg.survival_gate.min_dev_trades
    ]
    if not eligible:
        return PlateauSelection(
            selected_params=None,
            selected_index=None,
            dev_sharpe=float("-inf"),
            plateau_score=float("-inf"),
            dev_trades=max(point_trades.values(), default=0),
            grid_evaluated=len(grid),
            eligible_points=0,
        )

    best_idx: tuple[int, ...] | None = None
    best_key: tuple[float, float, int, tuple[int, ...]] | None = None
    best_plateau = float("-inf")

    for center in eligible:
        nbr_scores = [
            point_sharpe[other]
            for other in point_params
            if _l1_distance(center, other) <= 1
        ]
        plateau = float(np.median(nbr_scores))
        # Deterministic tie-break: higher plateau, higher own sharpe, more trades, smaller index.
        neg_idx = tuple(-x for x in center)
        key = (plateau, point_sharpe[center], point_trades[center], neg_idx)
        if best_key is None or key > best_key:
            best_key = key
            best_idx = center
            best_plateau = plateau

    if best_idx is None:
        raise ValueError("Unreachable: eligible set was non-empty")

    return PlateauSelection(
        selected_params=point_params[best_idx],
        selected_index=best_idx,
        dev_sharpe=point_sharpe[best_idx],
        plateau_score=best_plateau,
        dev_trades=point_trades[best_idx],
        grid_evaluated=len(grid),
        eligible_points=len(eligible),
    )


def synchronized_circular_shift_null(
    oos_panels: dict[str, pd.DataFrame],
    sim_by_sym: dict[str, SimulationResult],
    obs_sharpe: float,
    cost: CostModel,
    cfg: TournamentConfig,
) -> dict[str, float]:
    """Run N2 synchronized cross-symbol circular-shift null test preserving market correlation."""
    symbols = list(oos_panels.keys())
    lengths = [len(oos_panels[s]) for s in symbols]
    if not lengths or min(lengths) < 20:
        return {"p_raw": 1.0, "null_mean_sharpe": 0.0, "null_p95_sharpe": 0.0}

    n_min = min(lengths)
    low_shift = max(1, int(0.05 * n_min))
    high_shift = max(low_shift + 1, int(0.95 * n_min))
    rng = np.random.default_rng(cfg.rng_seed)
    shifts = rng.integers(low_shift, high_shift, size=cfg.n_null_shifts)

    prepacked = {
        s: (
            oos_panels[s]["open"].to_numpy(dtype=np.float64),
            oos_panels[s]["close"].to_numpy(dtype=np.float64),
            oos_panels[s]["kline_valid"].to_numpy(dtype=bool),
            oos_panels[s]["funding_settlement_rate"].to_numpy(dtype=np.float64),
            oos_panels[s]["open_time"].to_numpy(dtype=np.int64),
            sim_by_sym[s].positions,
        )
        for s in symbols
    }

    # Establish common UTC calendar day grid across symbols.
    day_min = min(int(prepacked[s][4][0] // 86_400_000) for s in symbols)
    day_max = max(int(prepacked[s][4][-1] // 86_400_000) for s in symbols)
    n_days = day_max - day_min + 1
    inv_n_sym = 1.0 / len(symbols)

    null_sharpes = np.empty(cfg.n_null_shifts, dtype=np.float64)
    for k, shift_val in enumerate(shifts.tolist()):
        port_daily = np.zeros(n_days, dtype=np.float64)
        for s in symbols:
            o_arr, c_arr, kv, fs, ot, pos = prepacked[s]
            rolled = np.roll(pos, shift_val)
            _, d_days, d_ret = simulate_positions_fast(o_arr, c_arr, kv, fs, ot, rolled, cost)
            if len(d_days) > 0:
                port_daily[d_days - day_min] += d_ret
        port_daily *= inv_n_sym
        null_sharpes[k] = annualized_daily_sharpe(port_daily, cfg.eps)

    exceed = int(np.sum(null_sharpes >= obs_sharpe))
    p_raw = (1.0 + exceed) / (1.0 + cfg.n_null_shifts)
    return {
        "p_raw": float(p_raw),
        "null_mean_sharpe": float(np.mean(null_sharpes)),
        "null_p95_sharpe": float(np.quantile(null_sharpes, 0.95)),
    }


def holm_bonferroni(p_values: dict[str, float], family_size: int = 3) -> dict[str, float]:
    """Step-down monotonic Holm-Bonferroni correction for fixed family_size."""
    if len(p_values) != family_size:
        raise ValueError(
            f"Expected {family_size} p-values for Holm correction, got {len(p_values)}"
        )
    ordered = sorted(p_values.items(), key=lambda kv: (kv[1], kv[0]))
    adjusted: dict[str, float] = {}
    running_max = 0.0
    for rank, (name, p_val) in enumerate(ordered):
        mult = family_size - rank
        running_max = max(running_max, min(1.0, p_val * mult))
        adjusted[name] = running_max
    return adjusted


def classify_verdict(
    *,
    dev_selected: bool,
    base_metrics: PortfolioMetrics | None,
    zero_metrics: PortfolioMetrics | None,
    stress_2x_total_return: float,
    base_holm_p: float,
    zero_holm_p: float,
    own_n1_base_sharpe: float,
    own_n1_zero_sharpe: float,
    baseline_max_base_sharpe: float,
    baseline_max_zero_sharpe: float,
    confounder_passed: bool,
    gate: SurvivalGate,
) -> VerdictResult:
    """Strictly ordered mutually exclusive 4-way short-circuit verdict classifier."""
    if not dev_selected or base_metrics is None or zero_metrics is None:
        return VerdictResult(Verdict.FALSIFIED_PHYSICS, "INSUFFICIENT_DEV_EVENTS")

    beats_base_controls = (
        base_metrics.sharpe > own_n1_base_sharpe
        and base_metrics.sharpe > baseline_max_base_sharpe
        and confounder_passed
    )
    passes_base_gates = (
        base_metrics.sharpe > gate.min_oos_sharpe
        and base_metrics.profit_factor > gate.min_oos_profit_factor
        and base_metrics.total_trades >= gate.min_oos_trades
        and base_metrics.positive_symbols >= gate.min_positive_symbols
        and base_metrics.active_symbols_ge10 >= gate.min_active_symbols
        and base_holm_p < gate.max_holm_p_value
        and stress_2x_total_return > 0.0
    )

    if passes_base_gates and beats_base_controls:
        return VerdictResult(Verdict.SURVIVED, "PASSED_ALL_GATES")

    if (base_holm_p < gate.max_holm_p_value or base_metrics.sharpe >= gate.min_oos_sharpe) and (
        not beats_base_controls
    ):
        reasons: list[str] = []
        if base_metrics.sharpe <= own_n1_base_sharpe:
            reasons.append("BEATEN_BY_OWN_N1_ABLATION")
        if base_metrics.sharpe <= baseline_max_base_sharpe:
            reasons.append("BEATEN_BY_SIMPLE_BASELINE")
        if not confounder_passed:
            reasons.append("FAILED_CARRY_ARB_CONFOUNDER")
        return VerdictResult(Verdict.FALSIFIED_ABLATION, "+".join(reasons))

    passes_zero_physics = (
        zero_metrics.sharpe > gate.min_oos_sharpe
        and zero_holm_p < gate.max_holm_p_value
        and zero_metrics.sharpe > own_n1_zero_sharpe
        and zero_metrics.sharpe > baseline_max_zero_sharpe
    )
    if passes_zero_physics:
        return VerdictResult(Verdict.FALSIFIED_FRICTION, "REAL_PHYSICS_KILLED_BY_TAKER_COST")

    return VerdictResult(Verdict.FALSIFIED_PHYSICS, "FAILED_PHYSICS_AND_OOS_GATES")


def _serialize_params(params: Any | None) -> dict[str, Any] | None:
    if params is None:
        return None
    return asdict(params)


def _evaluate_selected_model(
    full_panels: dict[str, pd.DataFrame],
    oos_panels: dict[str, pd.DataFrame],
    selection: PlateauSelection,
    make_feature_fn: Callable[[Any], Callable[[pd.DataFrame], dict[str, np.ndarray]]],
    make_decide_fn: Callable[
        [Any], Callable[[StrategyState, dict[str, Any], int], tuple[PositionState, StrategyState]]
    ],
    cfg: TournamentConfig,
    *,
    run_null: bool,
) -> dict[str, Any]:
    """Evaluate a Dev-locked model across ZERO, BASE, and STRESS_2X costs on OOS."""
    if selection.selected_params is None:
        return {
            "selection": asdict(selection),
            "oos_zero": None,
            "oos_base": None,
            "oos_stress_2x": None,
            "null_base": {"p_raw": 1.0, "null_mean_sharpe": 0.0, "null_p95_sharpe": 0.0},
            "null_zero": {"p_raw": 1.0, "null_mean_sharpe": 0.0, "null_p95_sharpe": 0.0},
        }

    feat_fn = make_feature_fn(selection.selected_params)
    dec_fn = make_decide_fn(selection.selected_params)
    sim_zero = evaluate_on_slice(
        full_panels, cfg.oos_start_ms, cfg.oos_end_ms, feat_fn, dec_fn, cfg.zero_cost
    )
    sim_base = evaluate_on_slice(
        full_panels, cfg.oos_start_ms, cfg.oos_end_ms, feat_fn, dec_fn, cfg.base_cost
    )
    sim_stress = evaluate_on_slice(
        full_panels, cfg.oos_start_ms, cfg.oos_end_ms, feat_fn, dec_fn, cfg.stress_2x_cost
    )

    m_zero = aggregate_portfolio(sim_zero, cfg)
    m_base = aggregate_portfolio(sim_base, cfg)
    m_stress = aggregate_portfolio(sim_stress, cfg)

    null_base = (
        synchronized_circular_shift_null(oos_panels, sim_base, m_base.sharpe, cfg.base_cost, cfg)
        if run_null
        else None
    )
    null_zero = (
        synchronized_circular_shift_null(oos_panels, sim_zero, m_zero.sharpe, cfg.zero_cost, cfg)
        if run_null
        else None
    )

    sel_dict = asdict(selection)
    sel_dict["selected_params"] = _serialize_params(selection.selected_params)
    return {
        "selection": sel_dict,
        "oos_zero": asdict(m_zero),
        "oos_base": asdict(m_base),
        "oos_stress_2x": asdict(m_stress),
        "null_base": null_base,
        "null_zero": null_zero,
        "_metrics_zero": m_zero,
        "_metrics_base": m_base,
        "_metrics_stress": m_stress,
    }


def _run_h4_confounder_check(
    full_panels: dict[str, pd.DataFrame],
    h4_selection: PlateauSelection,
    h4_base_metrics: PortfolioMetrics | None,
    cfg: TournamentConfig,
) -> dict[str, Any]:
    """Run H4 positive carry-arb confounder robustness gate using locked H4 params."""
    if h4_selection.selected_params is None or h4_base_metrics is None:
        return {"passed": False, "reason": "H4_NOT_SELECTED", "oos_base": None}
    params = h4_selection.selected_params
    sim_res = evaluate_on_slice(
        full_panels,
        cfg.oos_start_ms,
        cfg.oos_end_ms,
        lambda df: compute_features_h4(df, params, cfg, carry_residual=True),
        make_decide_h4(params, use_percolation=True),
        cfg.base_cost,
    )
    metrics = aggregate_portfolio(sim_res, cfg)
    min_req_sharpe = cfg.survival_gate.h4_confounder_min_sharpe_ratio * h4_base_metrics.sharpe
    passed = (metrics.total_return > 0.0) and (metrics.sharpe >= min_req_sharpe)
    return {
        "passed": bool(passed),
        "required_min_sharpe": float(min_req_sharpe),
        "oos_base": asdict(metrics),
    }


def _strip_internal_keys(entry: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in entry.items() if not k.startswith("_")}


def run_timeframe_tournament(
    full_panels: dict[str, pd.DataFrame],
    cfg: TournamentConfig,
    timeframe: str,
) -> dict[str, Any]:
    """Execute complete Dev plateau lock -> OOS evaluation -> nulls -> verdicts for one TF."""
    dev_panels = {
        sym: df[
            (df["open_time"] >= cfg.dev_start_ms) & (df["open_time"] <= cfg.dev_end_ms)
        ].reset_index(drop=True)
        for sym, df in full_panels.items()
    }
    oos_panels = {
        sym: df[
            (df["open_time"] >= cfg.oos_start_ms) & (df["open_time"] <= cfg.oos_end_ms)
        ].reset_index(drop=True)
        for sym, df in full_panels.items()
    }

    # 1. Baselines: B0, B1, B2
    b0_base = aggregate_portfolio(
        evaluate_on_slice(
            full_panels,
            cfg.oos_start_ms,
            cfg.oos_end_ms,
            compute_features_b0,
            make_decide_b0(),
            cfg.base_cost,
        ),
        cfg,
    )
    b0_zero = aggregate_portfolio(
        evaluate_on_slice(
            full_panels,
            cfg.oos_start_ms,
            cfg.oos_end_ms,
            compute_features_b0,
            make_decide_b0(),
            cfg.zero_cost,
        ),
        cfg,
    )

    b1_sel = select_dev_params(
        dev_panels,
        build_b1_grid(),
        lambda p: (lambda df: compute_features_b1(df, p, cfg)),
        make_decide_b1,
        cfg,
    )
    b1_eval = _evaluate_selected_model(
        full_panels,
        oos_panels,
        b1_sel,
        lambda p: (lambda df: compute_features_b1(df, p, cfg)),
        make_decide_b1,
        cfg,
        run_null=False,
    )

    b2_sel = select_dev_params(
        dev_panels,
        build_b2_grid(),
        lambda p: (lambda df: compute_features_b2(df, p, cfg)),
        make_decide_b2,
        cfg,
    )
    b2_eval = _evaluate_selected_model(
        full_panels,
        oos_panels,
        b2_sel,
        lambda p: (lambda df: compute_features_b2(df, p, cfg)),
        make_decide_b2,
        cfg,
        run_null=False,
    )

    # 2. Primary hypotheses (H2, H1, H4) + scale-matched N1 competitive ablations
    h2_sel = select_dev_params(
        dev_panels,
        build_h2_grid(),
        lambda p: (lambda df: compute_features_h2(df, p, cfg, pearson_ablation=False)),
        make_decide_h2,
        cfg,
    )
    h2_eval = _evaluate_selected_model(
        full_panels,
        oos_panels,
        h2_sel,
        lambda p: (lambda df: compute_features_h2(df, p, cfg, pearson_ablation=False)),
        make_decide_h2,
        cfg,
        run_null=True,
    )
    h2_n1_sel = select_dev_params(
        dev_panels,
        build_h2_pearson_grid(),
        lambda p: (lambda df: compute_features_h2(df, p, cfg, pearson_ablation=True)),
        make_decide_h2,
        cfg,
    )
    h2_n1_eval = _evaluate_selected_model(
        full_panels,
        oos_panels,
        h2_n1_sel,
        lambda p: (lambda df: compute_features_h2(df, p, cfg, pearson_ablation=True)),
        make_decide_h2,
        cfg,
        run_null=False,
    )

    h1_sel = select_dev_params(
        dev_panels,
        build_h1_grid(),
        lambda p: (lambda df: compute_features_h1(df, p, cfg, atr_ablation=False)),
        make_decide_h1,
        cfg,
    )
    h1_eval = _evaluate_selected_model(
        full_panels,
        oos_panels,
        h1_sel,
        lambda p: (lambda df: compute_features_h1(df, p, cfg, atr_ablation=False)),
        make_decide_h1,
        cfg,
        run_null=True,
    )
    h1_n1_sel = select_dev_params(
        dev_panels,
        build_h1_grid(),
        lambda p: (lambda df: compute_features_h1(df, p, cfg, atr_ablation=True)),
        make_decide_h1,
        cfg,
    )
    h1_n1_eval = _evaluate_selected_model(
        full_panels,
        oos_panels,
        h1_n1_sel,
        lambda p: (lambda df: compute_features_h1(df, p, cfg, atr_ablation=True)),
        make_decide_h1,
        cfg,
        run_null=False,
    )

    h4_sel = select_dev_params(
        dev_panels,
        build_h4_grid(),
        lambda p: (lambda df: compute_features_h4(df, p, cfg, carry_residual=False)),
        lambda p: make_decide_h4(p, use_percolation=True),
        cfg,
    )
    h4_eval = _evaluate_selected_model(
        full_panels,
        oos_panels,
        h4_sel,
        lambda p: (lambda df: compute_features_h4(df, p, cfg, carry_residual=False)),
        lambda p: make_decide_h4(p, use_percolation=True),
        cfg,
        run_null=True,
    )
    h4_n1_sel = select_dev_params(
        dev_panels,
        build_h4_no_perc_grid(),
        lambda p: (lambda df: compute_features_h4(df, p, cfg, carry_residual=False)),
        lambda p: make_decide_h4(p, use_percolation=False),
        cfg,
    )
    h4_n1_eval = _evaluate_selected_model(
        full_panels,
        oos_panels,
        h4_n1_sel,
        lambda p: (lambda df: compute_features_h4(df, p, cfg, carry_residual=False)),
        lambda p: make_decide_h4(p, use_percolation=False),
        cfg,
        run_null=False,
    )
    h4_confounder = _run_h4_confounder_check(
        full_panels, h4_sel, h4_eval.get("_metrics_base"), cfg
    )

    # 3. Holm-Bonferroni correction across the 3 primary hypotheses (dual cost)
    base_holm = holm_bonferroni(
        {
            "H2": float(h2_eval["null_base"]["p_raw"]),
            "H1": float(h1_eval["null_base"]["p_raw"]),
            "H4": float(h4_eval["null_base"]["p_raw"]),
        },
        family_size=cfg.holm_family_size,
    )
    zero_holm = holm_bonferroni(
        {
            "H2": float(h2_eval["null_zero"]["p_raw"]),
            "H1": float(h1_eval["null_zero"]["p_raw"]),
            "H4": float(h4_eval["null_zero"]["p_raw"]),
        },
        family_size=cfg.holm_family_size,
    )

    b1_base_sh = b1_eval["_metrics_base"].sharpe if "_metrics_base" in b1_eval else float("-inf")
    b2_base_sh = b2_eval["_metrics_base"].sharpe if "_metrics_base" in b2_eval else float("-inf")
    b1_zero_sh = b1_eval["_metrics_zero"].sharpe if "_metrics_zero" in b1_eval else float("-inf")
    b2_zero_sh = b2_eval["_metrics_zero"].sharpe if "_metrics_zero" in b2_eval else float("-inf")
    base_max_sh = max(b1_base_sh, b2_base_sh)
    zero_max_sh = max(b1_zero_sh, b2_zero_sh)

    verdicts: dict[str, dict[str, Any]] = {}
    triples = (
        ("H2", h2_sel, h2_eval, h2_n1_eval, True),
        ("H1", h1_sel, h1_eval, h1_n1_eval, True),
        ("H4", h4_sel, h4_eval, h4_n1_eval, bool(h4_confounder["passed"])),
    )
    for name, sel, ev, n1_ev, conf_ok in triples:
        n1_b_sh = n1_ev["_metrics_base"].sharpe if "_metrics_base" in n1_ev else float("-inf")
        n1_z_sh = n1_ev["_metrics_zero"].sharpe if "_metrics_zero" in n1_ev else float("-inf")
        stress_ret = (
            ev["_metrics_stress"].total_return if "_metrics_stress" in ev else float("-inf")
        )
        vres = classify_verdict(
            dev_selected=sel.selected_params is not None,
            base_metrics=ev.get("_metrics_base"),
            zero_metrics=ev.get("_metrics_zero"),
            stress_2x_total_return=stress_ret,
            base_holm_p=base_holm[name],
            zero_holm_p=zero_holm[name],
            own_n1_base_sharpe=n1_b_sh,
            own_n1_zero_sharpe=n1_z_sh,
            baseline_max_base_sharpe=base_max_sh,
            baseline_max_zero_sharpe=zero_max_sh,
            confounder_passed=conf_ok,
            gate=cfg.survival_gate,
        )
        verdicts[name] = {
            "verdict": vres.verdict.value,
            "reason": vres.reason,
            "base_holm_p": base_holm[name],
            "zero_holm_p": zero_holm[name],
        }

    survived_count = sum(1 for v in verdicts.values() if v["verdict"] == Verdict.SURVIVED.value)
    return {
        "timeframe": timeframe,
        "survived_count": survived_count,
        "verdicts": verdicts,
        "models": {
            "H2": _strip_internal_keys(h2_eval),
            "H1": _strip_internal_keys(h1_eval),
            "H4": _strip_internal_keys(h4_eval),
            "H2_ablation_pearson": _strip_internal_keys(h2_n1_eval),
            "H1_ablation_atr": _strip_internal_keys(h1_n1_eval),
            "H4_ablation_no_perc": _strip_internal_keys(h4_n1_eval),
            "H4_carry_residual_check": h4_confounder,
            "B0_buy_and_hold": {"oos_base": asdict(b0_base), "oos_zero": asdict(b0_zero)},
            "B1_price_momentum": _strip_internal_keys(b1_eval),
            "B2_taker_ofi_momentum": _strip_internal_keys(b2_eval),
        },
    }


def _eval_r2_baselines(
    full_panels: dict[str, pd.DataFrame],
    dev_panels: dict[str, pd.DataFrame],
    oos_panels: dict[str, pd.DataFrame],
    cfg: TournamentConfig,
) -> tuple[PortfolioMetrics, PortfolioMetrics, dict[str, Any], dict[str, Any]]:
    """Run B0, B1, and R2-aligned B2 baselines for Round 2."""
    b0_base = aggregate_portfolio(
        evaluate_on_slice(
            full_panels,
            cfg.oos_start_ms,
            cfg.oos_end_ms,
            compute_features_b0,
            make_decide_b0(),
            cfg.base_cost,
        ),
        cfg,
    )
    b0_zero = aggregate_portfolio(
        evaluate_on_slice(
            full_panels,
            cfg.oos_start_ms,
            cfg.oos_end_ms,
            compute_features_b0,
            make_decide_b0(),
            cfg.zero_cost,
        ),
        cfg,
    )
    b1_sel = select_dev_params(
        dev_panels,
        build_b1_grid(),
        lambda p: (lambda df: compute_features_b1(df, p, cfg)),
        make_decide_b1,
        cfg,
    )
    b1_eval = _evaluate_selected_model(
        full_panels,
        oos_panels,
        b1_sel,
        lambda p: (lambda df: compute_features_b1(df, p, cfg)),
        make_decide_b1,
        cfg,
        run_null=False,
    )
    b2_sel = select_dev_params(
        dev_panels,
        build_r2_b2_grid(),
        lambda p: (lambda df: compute_features_b2(df, p, cfg)),
        make_decide_b2,
        cfg,
    )
    b2_eval = _evaluate_selected_model(
        full_panels,
        oos_panels,
        b2_sel,
        lambda p: (lambda df: compute_features_b2(df, p, cfg)),
        make_decide_b2,
        cfg,
        run_null=False,
    )
    return (b0_base, b0_zero, b1_eval, b2_eval)


def _eval_r2_pair(
    full_panels: dict[str, pd.DataFrame],
    dev_panels: dict[str, pd.DataFrame],
    oos_panels: dict[str, pd.DataFrame],
    cfg: TournamentConfig,
    main_grid: tuple[tuple[tuple[int, ...], Any], ...],
    main_feat: Callable[[Any], Callable[[pd.DataFrame], dict[str, np.ndarray]]],
    main_dec: Callable[
        [Any], Callable[[StrategyState, dict[str, Any], int], tuple[PositionState, StrategyState]]
    ],
    n1_grid: tuple[tuple[tuple[int, ...], Any], ...],
    n1_feat: Callable[[Any], Callable[[pd.DataFrame], dict[str, np.ndarray]]],
    n1_dec: Callable[
        [Any], Callable[[StrategyState, dict[str, Any], int], tuple[PositionState, StrategyState]]
    ],
) -> tuple[PlateauSelection, dict[str, Any], dict[str, Any]]:
    """Run Dev plateau selection and OOS evaluation for a primary R2 hypothesis + its N1."""
    sel = select_dev_params(dev_panels, main_grid, main_feat, main_dec, cfg)
    ev = _evaluate_selected_model(
        full_panels, oos_panels, sel, main_feat, main_dec, cfg, run_null=True
    )
    n1_sel = select_dev_params(dev_panels, n1_grid, n1_feat, n1_dec, cfg)
    n1_ev = _evaluate_selected_model(
        full_panels, oos_panels, n1_sel, n1_feat, n1_dec, cfg, run_null=False
    )
    return (sel, ev, n1_ev)


def run_r2_tournament(
    full_panels: dict[str, pd.DataFrame],
    cfg: TournamentConfig,
    timeframe: str,
    tf_hours: int,
    prior_round_p_values: tuple[float, float, float] = (1.0, 1.0, 1.0),
) -> dict[str, Any]:
    """Run Round 2 low-frequency regime tournament with local (m=3) + cumulative (m=6) Holm."""
    dev_panels = {
        sym: df[
            (df["open_time"] >= cfg.dev_start_ms) & (df["open_time"] <= cfg.dev_end_ms)
        ].reset_index(drop=True)
        for sym, df in full_panels.items()
    }
    oos_panels = {
        sym: df[
            (df["open_time"] >= cfg.oos_start_ms) & (df["open_time"] <= cfg.oos_end_ms)
        ].reset_index(drop=True)
        for sym, df in full_panels.items()
    }

    b0_base, b0_zero, b1_eval, b2_eval = _eval_r2_baselines(
        full_panels, dev_panels, oos_panels, cfg
    )
    bocpd_cache: dict[tuple[int, float], tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}

    h1_sel, h1_eval, h1_n1_eval = _eval_r2_pair(
        full_panels,
        dev_panels,
        oos_panels,
        cfg,
        build_r2_h1_grid(),
        lambda p: (
            lambda df: compute_features_r2_h1(
                df, p, cfg, tf_hours=tf_hours, no_bocpd_ablation=False, bocpd_cache=bocpd_cache
            )
        ),
        lambda p: make_decide_r2_h1(p, no_bocpd_ablation=False),
        build_r2_h1_no_bocpd_grid(),
        lambda p: (
            lambda df: compute_features_r2_h1(
                df, p, cfg, tf_hours=tf_hours, no_bocpd_ablation=True
            )
        ),
        lambda p: make_decide_r2_h1(p, no_bocpd_ablation=True),
    )

    h2_sel, h2_eval, h2_n1_eval = _eval_r2_pair(
        full_panels,
        dev_panels,
        oos_panels,
        cfg,
        build_r2_h2_grid(),
        lambda p: (
            lambda df: compute_features_r2_h2(
                df, p, cfg, tf_hours=tf_hours, single_shock_ablation=False
            )
        ),
        lambda p: make_decide_r2_h2(p, single_shock_ablation=False),
        build_r2_h2_single_shock_grid(),
        lambda p: (
            lambda df: compute_features_r2_h2(
                df, p, cfg, tf_hours=tf_hours, single_shock_ablation=True
            )
        ),
        lambda p: make_decide_r2_h2(p, single_shock_ablation=True),
    )

    h3_sel, h3_eval, h3_n1_eval = _eval_r2_pair(
        full_panels,
        dev_panels,
        oos_panels,
        cfg,
        build_r2_h3_grid(),
        lambda p: (
            lambda df: compute_features_r2_h3(
                df, p, cfg, tf_hours=tf_hours, atr_ablation=False, raw_dipole_diag=False
            )
        ),
        make_decide_r2_h3,
        build_r2_h3_grid(),
        lambda p: (
            lambda df: compute_features_r2_h3(
                df, p, cfg, tf_hours=tf_hours, atr_ablation=True, raw_dipole_diag=False
            )
        ),
        make_decide_r2_h3,
    )
    h3_raw_sel = select_dev_params(
        dev_panels,
        build_r2_h3_grid(),
        lambda p: (
            lambda df: compute_features_r2_h3(
                df, p, cfg, tf_hours=tf_hours, atr_ablation=False, raw_dipole_diag=True
            )
        ),
        make_decide_r2_h3,
        cfg,
    )
    h3_raw_eval = _evaluate_selected_model(
        full_panels,
        oos_panels,
        h3_raw_sel,
        lambda p: (
            lambda df: compute_features_r2_h3(
                df, p, cfg, tf_hours=tf_hours, atr_ablation=False, raw_dipole_diag=True
            )
        ),
        make_decide_r2_h3,
        cfg,
        run_null=False,
    )

    raw_base_p = {
        "R2_H1": float(h1_eval["null_base"]["p_raw"]),
        "R2_H2": float(h2_eval["null_base"]["p_raw"]),
        "R2_H3": float(h3_eval["null_base"]["p_raw"]),
    }
    raw_zero_p = {
        "R2_H1": float(h1_eval["null_zero"]["p_raw"]),
        "R2_H2": float(h2_eval["null_zero"]["p_raw"]),
        "R2_H3": float(h3_eval["null_zero"]["p_raw"]),
    }
    local_base_holm = holm_bonferroni(raw_base_p, family_size=3)
    local_zero_holm = holm_bonferroni(raw_zero_p, family_size=3)
    cum_base_holm = holm_bonferroni(
        {
            "R1_H2": prior_round_p_values[0],
            "R1_H1": prior_round_p_values[1],
            "R1_H4": prior_round_p_values[2],
            **raw_base_p,
        },
        family_size=6,
    )
    cum_zero_holm = holm_bonferroni(
        {
            "R1_H2": prior_round_p_values[0],
            "R1_H1": prior_round_p_values[1],
            "R1_H4": prior_round_p_values[2],
            **raw_zero_p,
        },
        family_size=6,
    )

    b1_b_sh = b1_eval["_metrics_base"].sharpe if "_metrics_base" in b1_eval else float("-inf")
    b2_b_sh = b2_eval["_metrics_base"].sharpe if "_metrics_base" in b2_eval else float("-inf")
    b1_z_sh = b1_eval["_metrics_zero"].sharpe if "_metrics_zero" in b1_eval else float("-inf")
    b2_z_sh = b2_eval["_metrics_zero"].sharpe if "_metrics_zero" in b2_eval else float("-inf")
    base_max_sh = max(b1_b_sh, b2_b_sh)
    zero_max_sh = max(b1_z_sh, b2_z_sh)

    verdicts: dict[str, dict[str, Any]] = {}
    for name, sel, ev, n1_ev in (
        ("R2_H1", h1_sel, h1_eval, h1_n1_eval),
        ("R2_H2", h2_sel, h2_eval, h2_n1_eval),
        ("R2_H3", h3_sel, h3_eval, h3_n1_eval),
    ):
        n1_b_sh = n1_ev["_metrics_base"].sharpe if "_metrics_base" in n1_ev else float("-inf")
        n1_z_sh = n1_ev["_metrics_zero"].sharpe if "_metrics_zero" in n1_ev else float("-inf")
        stress_ret = (
            ev["_metrics_stress"].total_return if "_metrics_stress" in ev else float("-inf")
        )
        # Strict Second-Look OOS honesty: gate SURVIVED on cumulative m=6 Holm p-value.
        vres = classify_verdict(
            dev_selected=sel.selected_params is not None,
            base_metrics=ev.get("_metrics_base"),
            zero_metrics=ev.get("_metrics_zero"),
            stress_2x_total_return=stress_ret,
            base_holm_p=cum_base_holm[name],
            zero_holm_p=cum_zero_holm[name],
            own_n1_base_sharpe=n1_b_sh,
            own_n1_zero_sharpe=n1_z_sh,
            baseline_max_base_sharpe=base_max_sh,
            baseline_max_zero_sharpe=zero_max_sh,
            confounder_passed=True,
            gate=cfg.survival_gate,
        )
        verdicts[name] = {
            "verdict": vres.verdict.value,
            "reason": vres.reason,
            "base_holm_p": cum_base_holm[name],
            "zero_holm_p": cum_zero_holm[name],
            "local_base_holm_m3": local_base_holm[name],
            "local_zero_holm_m3": local_zero_holm[name],
            "p_raw_base": raw_base_p[name],
            "p_raw_zero": raw_zero_p[name],
        }

    survived_count = sum(1 for v in verdicts.values() if v["verdict"] == Verdict.SURVIVED.value)
    return {
        "timeframe": timeframe,
        "survived_count": survived_count,
        "verdicts": verdicts,
        "models": {
            "R2_H1": _strip_internal_keys(h1_eval),
            "R2_H2": _strip_internal_keys(h2_eval),
            "R2_H3": _strip_internal_keys(h3_eval),
            "R2_H1_ablation_no_bocpd": _strip_internal_keys(h1_n1_eval),
            "R2_H2_ablation_single_shock": _strip_internal_keys(h2_n1_eval),
            "R2_H3_ablation_atr": _strip_internal_keys(h3_n1_eval),
            "R2_H3_raw_dipole_diag": _strip_internal_keys(h3_raw_eval),
            "B0_buy_and_hold": {"oos_base": asdict(b0_base), "oos_zero": asdict(b0_zero)},
            "B1_price_momentum": _strip_internal_keys(b1_eval),
            "B2_taker_ofi_momentum": _strip_internal_keys(b2_eval),
        },
    }
