"""Pre-registered frozen 47-month (2021-2024) independent holdout audit for R2_H2 Hawkes."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pandas as pd

from research.phase_transition.config import (
    B1Params,
    B2Params,
    R2H2Params,
    TournamentConfig,
    parse_utc_ms,
    r2_survival_gate_4h,
)
from research.phase_transition.data import (
    BINANCE_VISION_BASE,
    FUNDING_COLUMNS,
    KLINE_COLUMNS,
    DownloadSpec,
    _clean_klines,
    _download_one,
    _load_concat_zips,
    _normalize_epoch_ms,
    iter_months,
)
from research.phase_transition.evaluation import (
    PortfolioMetrics,
    aggregate_portfolio,
    annualized_daily_sharpe,
    compute_profit_factor,
    synchronized_circular_shift_null,
)
from research.phase_transition.hypotheses import (
    compute_features_b0,
    compute_features_b1,
    compute_features_b2,
    make_decide_b0,
    make_decide_b1,
    make_decide_b2,
)
from research.phase_transition.regime_hypotheses import (
    compute_features_r2_h2,
    make_decide_r2_h2,
)
from research.phase_transition.simulator import PositionState, SimulationResult, run_simulation


ONE_HOUR_MS = 3_600_000
FOUR_HOUR_MS = 14_400_000
AUDIT_START_ISO = "2021-01-01T00:00:00Z"
AUDIT_END_ISO = "2024-11-30T23:00:00Z"

# Frozen parameters locked from Round 2 Dev (2024-12..2026-02); ZERO tuning on 2021-2024.
FROZEN_1H_HAWKES = R2H2Params(z_quake=2.0, decay_tau=12, q_crit=0.80)
FROZEN_1H_SINGLE = R2H2Params(z_quake=2.0, decay_tau=12, q_crit=0.0)
FROZEN_1H_B1 = B1Params(window=24, z_c=0.25)
FROZEN_1H_B2 = B2Params(window=24, h_c=0.05)

FROZEN_4H_HAWKES = R2H2Params(z_quake=1.5, decay_tau=24, q_crit=0.90)
FROZEN_4H_SINGLE = R2H2Params(z_quake=1.5, decay_tau=24, q_crit=0.0)
FROZEN_4H_B1 = B1Params(window=12, z_c=0.25)
FROZEN_4H_B2 = B2Params(window=6, h_c=0.05)


@dataclass(frozen=True)
class AuditVerdict:
    """Binary independent-holdout verdict for frozen R2_H2 Hawkes."""

    verdict: str
    failed_gates: tuple[str, ...]


def build_1h_audit_download_specs(
    symbols: tuple[str, ...],
    start_ms: int,
    end_ms: int,
    cache_dir: Path,
) -> list[DownloadSpec]:
    """Build native 1h klines + fundingRate archive list for [start_ms, end_ms]."""
    months = iter_months(start_ms, end_ms)
    specs: list[DownloadSpec] = []
    for sym in symbols:
        raw_sym = cache_dir / "audit_2021_2024" / "raw" / sym
        for year, month in months:
            ym = f"{year:04d}-{month:02d}"
            specs.append(
                DownloadSpec(
                    url=f"{BINANCE_VISION_BASE}/monthly/klines/{sym}/1h/{sym}-1h-{ym}.zip",
                    dest=raw_sym / "klines_1h" / f"{sym}-1h-{ym}.zip",
                    kind="klines_1h",
                    symbol=sym,
                )
            )
            specs.append(
                DownloadSpec(
                    url=(
                        f"{BINANCE_VISION_BASE}/monthly/fundingRate/{sym}/"
                        f"{sym}-fundingRate-{ym}.zip"
                    ),
                    dest=raw_sym / "funding" / f"{sym}-fundingRate-{ym}.zip",
                    kind="funding",
                    symbol=sym,
                )
            )
    return specs


async def _download_audit_archives(
    specs: list[DownloadSpec],
    cfg: TournamentConfig,
) -> dict[str, Any]:
    sem = asyncio.Semaphore(cfg.max_download_concurrency)
    limits = httpx.Limits(
        max_connections=cfg.max_download_concurrency + 4,
        max_keepalive_connections=cfg.max_download_concurrency,
    )
    timeout = httpx.Timeout(cfg.download_timeout_sec)
    async with httpx.AsyncClient(timeout=timeout, limits=limits, follow_redirects=True) as client:
        results = await asyncio.gather(*[_download_one(client, sem, sp) for sp in specs])

    counts = {"cached": 0, "downloaded": 0, "missing_404": 0, "error": 0}
    missing: list[str] = []
    errors: list[str] = []
    for status, sp in results:
        if status in {"cached", "downloaded"}:
            counts[status] += 1
        elif status == "missing_404":
            counts["missing_404"] += 1
            missing.append(sp.url)
        else:
            counts["error"] += 1
            errors.append(f"{status}: {sp.url}")
    return {"total": len(specs), "counts": counts, "missing_404": missing, "errors": errors}


def build_causal_1h_panel(
    klines_df: pd.DataFrame,
    funding_df: pd.DataFrame,
    start_ms: int,
    end_ms: int,
    jitter_ms: int = 5_000,
) -> pd.DataFrame:
    """Build strictly causal native 1h panel with exact funding settlement attribution."""
    if start_ms > end_ms or (start_ms % ONE_HOUR_MS) != 0 or (end_ms % ONE_HOUR_MS) != 0:
        raise ValueError("start_ms and end_ms must align to 1h UTC boundaries with start <= end")
    open_times = np.arange(start_ms, end_ms + 1, ONE_HOUR_MS, dtype=np.int64)
    grid = pd.DataFrame({"open_time": open_times, "close_time": open_times + (ONE_HOUR_MS - 1)})
    panel = _clean_klines(klines_df, grid)

    n_rows = len(panel)
    settle = np.zeros(n_rows, dtype=np.float64)
    if not funding_df.empty and n_rows > 0:
        fdf = funding_df.copy()
        fdf["calc_time"] = pd.to_numeric(fdf["calc_time"], errors="coerce")
        fdf["last_funding_rate"] = pd.to_numeric(fdf["last_funding_rate"], errors="coerce")
        fdf = fdf.dropna(subset=["calc_time", "last_funding_rate"])
        fdf["calc_time"] = _normalize_epoch_ms(fdf["calc_time"])
        fdf = fdf.sort_values("calc_time").drop_duplicates(subset=["calc_time"], keep="last")

        close_arr = panel["close_time"].to_numpy(dtype=np.int64)
        first_boundary = start_ms + ONE_HOUR_MS
        for ct_val, rate_val in zip(
            fdf["calc_time"].to_numpy(dtype=np.int64),
            fdf["last_funding_rate"].to_numpy(dtype=np.float64),
            strict=True,
        ):
            if not np.isfinite(rate_val):
                continue
            idx = round((int(ct_val) - first_boundary) / ONE_HOUR_MS)
            if 0 <= idx < n_rows and abs((int(close_arr[idx]) + 1) - int(ct_val)) <= jitter_ms:
                settle[idx] += float(rate_val)

    panel["funding_settlement_rate"] = settle
    return panel


def resample_1h_to_4h(panel_1h: pd.DataFrame) -> pd.DataFrame:
    """Strictly causal 1h -> 4h aggregation; incomplete (<4 bars) buckets marked invalid."""
    if panel_1h.empty:
        return panel_1h.copy()
    df = (
        panel_1h.sort_values("open_time")
        .drop_duplicates(subset=["open_time"], keep="last")
        .copy()
    )
    df["_bucket"] = (df["open_time"] // FOUR_HOUR_MS) * FOUR_HOUR_MS
    grouped = df.groupby("_bucket", sort=True)
    row_counts = grouped.size()
    agg = grouped.agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
        quote_volume=("quote_volume", "sum"),
        count=("count", "sum"),
        taker_buy_volume=("taker_buy_volume", "sum"),
        taker_buy_quote_volume=("taker_buy_quote_volume", "sum"),
        kline_valid=("kline_valid", "all"),
        funding_settlement_rate=("funding_settlement_rate", "sum"),
    )
    full = (row_counts == 4).to_numpy(dtype=bool)
    agg["kline_valid"] = agg["kline_valid"].to_numpy(dtype=bool) & full
    agg = agg.reset_index().rename(columns={"_bucket": "open_time"})
    agg.insert(1, "close_time", agg["open_time"] + (FOUR_HOUR_MS - 1))
    agg["count"] = agg["count"].astype(np.int64)
    return agg


def fetch_1h_audit_panels(
    cfg: TournamentConfig,
    cache_dir: Path,
    start_iso: str = AUDIT_START_ISO,
    end_iso: str = AUDIT_END_ISO,
) -> tuple[dict[str, pd.DataFrame], dict[str, Any]]:
    """Download native 1h klines + funding for 2021-2024 and cache cleaned Parquet panels."""
    start_ms = parse_utc_ms(start_iso)
    end_ms = parse_utc_ms(end_iso)
    specs = build_1h_audit_download_specs(cfg.symbols, start_ms, end_ms, cache_dir)
    dl_audit = asyncio.run(_download_audit_archives(specs, cfg))

    panels_dir = cache_dir / "audit_2021_2024" / "panels"
    panels_dir.mkdir(parents=True, exist_ok=True)
    panels: dict[str, pd.DataFrame] = {}
    panel_audit: dict[str, dict[str, float | int]] = {}

    for sym in cfg.symbols:
        raw_sym = cache_dir / "audit_2021_2024" / "raw" / sym
        kdf = _load_concat_zips(raw_sym / "klines_1h", KLINE_COLUMNS, first_col_is_int=True)
        fdf = _load_concat_zips(raw_sym / "funding", FUNDING_COLUMNS, first_col_is_int=True)
        panel = build_causal_1h_panel(kdf, fdf, start_ms, end_ms, cfg.funding_jitter_ms)
        dest = panels_dir / f"{sym}_1h.parquet"
        tmp = dest.with_suffix(".parquet.tmp")
        panel.to_parquet(tmp, index=False)
        tmp.replace(dest)
        panels[sym] = panel
        k_ratio = float(panel["kline_valid"].mean())
        panel_audit[sym] = {
            "rows": len(panel),
            "kline_valid_ratio": k_ratio,
            "funding_events": int((panel["funding_settlement_rate"] != 0.0).sum()),
        }
        if k_ratio < 0.98:
            raise ValueError(f"1h audit completeness gate failed for {sym}: {k_ratio:.4f}")

    return (panels, {"download": dl_audit, "panels": panel_audit})


def compute_yearly_and_side_breakdown(
    sim_by_sym: dict[str, SimulationResult],
    eps: float = 1e-12,
) -> dict[str, Any]:
    """Compute equal-weight yearly returns/Sharpe (2021-2024) and Long vs Short attribution."""
    all_days = sorted({int(d) for res in sim_by_sym.values() for d in res.daily_dates.tolist()})
    yearly: dict[str, dict[str, float]] = {}
    if all_days:
        day_min, day_max = all_days[0], all_days[-1]
        n_days = day_max - day_min + 1
        port_daily = np.zeros(n_days, dtype=np.float64)
        for res in sim_by_sym.values():
            if len(res.daily_dates) > 0:
                port_daily[res.daily_dates - day_min] += res.daily_returns
        port_daily /= max(len(sim_by_sym), 1)
        day_nums = np.arange(day_min, day_max + 1, dtype=np.int64)
        years = np.array(
            [datetime.fromtimestamp(int(d) * 86_400, tz=UTC).year for d in day_nums],
            dtype=np.int64,
        )
        for yr in sorted(set(years.tolist())):
            sub = port_daily[years == yr]
            yearly[str(yr)] = {
                "days": float(len(sub)),
                "total_return": float(np.sum(sub)),
                "sharpe": annualized_daily_sharpe(sub, eps),
            }

    long_pnls: list[float] = []
    short_pnls: list[float] = []
    for res in sim_by_sym.values():
        for tr in res.trades:
            if tr.direction == PositionState.LONG:
                long_pnls.append(tr.net_pnl)
            elif tr.direction == PositionState.SHORT:
                short_pnls.append(tr.net_pnl)

    def _side_stats(pnls: list[float]) -> dict[str, float | int]:
        if not pnls:
            return {"trades": 0, "net_return": 0.0, "win_rate": 0.0, "profit_factor": 0.0}
        return {
            "trades": len(pnls),
            "net_return": float(sum(pnls) / max(len(sim_by_sym), 1)),
            "win_rate": float(sum(1 for p in pnls if p > 0.0) / len(pnls)),
            "profit_factor": compute_profit_factor(pnls),
        }

    pos_years = sum(1 for info in yearly.values() if info["total_return"] > 0.0)
    return {
        "yearly": yearly,
        "positive_years": pos_years,
        "total_years": len(yearly),
        "long": _side_stats(long_pnls),
        "short": _side_stats(short_pnls),
    }


def classify_independent_4y_verdict(
    *,
    base_metrics: PortfolioMetrics,
    stress_2x_return: float,
    p_raw_base: float,
    single_shock_base_sharpe: float,
    b1_base_sharpe: float,
    b2_base_sharpe: float,
    positive_years: int,
    min_trades: int,
) -> AuditVerdict:
    """Pre-registered single-hypothesis verdict on brand-new 47-month unseen holdout."""
    failed: list[str] = []
    if base_metrics.sharpe <= 0.50:
        failed.append(f"sharpe={base_metrics.sharpe:.3f}<=0.50")
    if base_metrics.profit_factor <= 1.15:
        failed.append(f"pf={base_metrics.profit_factor:.2f}<=1.15")
    if base_metrics.total_trades < min_trades:
        failed.append(f"trades={base_metrics.total_trades}<{min_trades}")
    if base_metrics.positive_symbols < 4:
        failed.append(f"pos_syms={base_metrics.positive_symbols}<4")
    if p_raw_base >= 0.05:
        failed.append(f"p_raw_base={p_raw_base:.4f}>=0.05")
    if base_metrics.sharpe <= single_shock_base_sharpe:
        failed.append("beaten_by_single_shock_ablation")
    if base_metrics.sharpe <= max(b1_base_sharpe, b2_base_sharpe):
        failed.append("beaten_by_simple_baseline")
    if stress_2x_return <= 0.0:
        failed.append(f"stress_2x_ret={stress_2x_return:.4f}<=0")
    if positive_years < 3:
        failed.append(f"pos_years={positive_years}<3")

    if not failed:
        return AuditVerdict(verdict="SURVIVED_INDEPENDENT_4Y", failed_gates=())
    return AuditVerdict(verdict="FALSIFIED_INDEPENDENT_4Y", failed_gates=tuple(failed))


def _run_tf_frozen_audit(
    panels: dict[str, pd.DataFrame],
    cfg: TournamentConfig,
    timeframe: str,
    tf_hours: int,
    hawkes_p: R2H2Params,
    single_p: R2H2Params,
    b1_p: B1Params,
    b2_p: B2Params,
    min_trades: int,
) -> dict[str, Any]:
    """Evaluate frozen R2_H2 + matched controls on full 47-month holdout with zero tuning."""
    specs: list[tuple[str, Any, Any, bool]] = [
        (
            "R2_H2_frozen",
            lambda df: compute_features_r2_h2(
                df, hawkes_p, cfg, tf_hours=tf_hours, single_shock_ablation=False
            ),
            make_decide_r2_h2(hawkes_p, single_shock_ablation=False),
            True,
        ),
        (
            "R2_H2_ablation_single_shock",
            lambda df: compute_features_r2_h2(
                df, single_p, cfg, tf_hours=tf_hours, single_shock_ablation=True
            ),
            make_decide_r2_h2(single_p, single_shock_ablation=True),
            False,
        ),
        ("B0_buy_and_hold", compute_features_b0, make_decide_b0(), False),
        (
            "B1_price_momentum",
            lambda df: compute_features_b1(df, b1_p, cfg),
            make_decide_b1(b1_p),
            False,
        ),
        (
            "B2_taker_ofi_momentum",
            lambda df: compute_features_b2(df, b2_p, cfg),
            make_decide_b2(b2_p),
            False,
        ),
    ]

    out_models: dict[str, Any] = {}
    metrics_map: dict[str, PortfolioMetrics] = {}
    hawkes_breakdown: dict[str, Any] = {}
    hawkes_null_base: dict[str, float] = {}
    hawkes_null_zero: dict[str, float] = {}
    hawkes_stress_ret = 0.0

    for name, feat_fn, dec_fn, is_primary in specs:
        sim_zero = {
            sym: run_simulation(df, feat_fn(df), dec_fn, cfg.zero_cost)
            for sym, df in panels.items()
        }
        sim_base = {
            sym: run_simulation(df, feat_fn(df), dec_fn, cfg.base_cost)
            for sym, df in panels.items()
        }
        sim_stress = {
            sym: run_simulation(df, feat_fn(df), dec_fn, cfg.stress_2x_cost)
            for sym, df in panels.items()
        }
        m_zero = aggregate_portfolio(sim_zero, cfg)
        m_base = aggregate_portfolio(sim_base, cfg)
        m_stress = aggregate_portfolio(sim_stress, cfg)
        metrics_map[name] = m_base

        entry: dict[str, Any] = {
            "oos_zero": asdict(m_zero),
            "oos_base": asdict(m_base),
            "oos_stress_2x": asdict(m_stress),
        }
        if is_primary:
            hawkes_null_base = synchronized_circular_shift_null(
                panels, sim_base, m_base.sharpe, cfg.base_cost, cfg
            )
            hawkes_null_zero = synchronized_circular_shift_null(
                panels, sim_zero, m_zero.sharpe, cfg.zero_cost, cfg
            )
            hawkes_breakdown = compute_yearly_and_side_breakdown(sim_base, cfg.eps)
            hawkes_stress_ret = m_stress.total_return
            entry["params"] = asdict(hawkes_p)
            entry["null_base"] = hawkes_null_base
            entry["null_zero"] = hawkes_null_zero
            entry["breakdown"] = hawkes_breakdown
        out_models[name] = entry

    verdict = classify_independent_4y_verdict(
        base_metrics=metrics_map["R2_H2_frozen"],
        stress_2x_return=hawkes_stress_ret,
        p_raw_base=float(hawkes_null_base["p_raw"]),
        single_shock_base_sharpe=metrics_map["R2_H2_ablation_single_shock"].sharpe,
        b1_base_sharpe=metrics_map["B1_price_momentum"].sharpe,
        b2_base_sharpe=metrics_map["B2_taker_ofi_momentum"].sharpe,
        positive_years=int(hawkes_breakdown["positive_years"]),
        min_trades=min_trades,
    )
    return {
        "timeframe": timeframe,
        "verdict": verdict.verdict,
        "failed_gates": list(verdict.failed_gates),
        "models": out_models,
    }


def render_hawkes_audit_markdown(report: dict[str, Any]) -> str:
    """Render concise Markdown report for the 47-month frozen Hawkes audit."""
    meta = report["metadata"]
    lines = [
        "# Frozen R2_H2 (Hawkes) 47-Month Independent Holdout Audit (2021-2024)",
        "",
        f"- Generated UTC: `{meta['generated_at_utc']}`",
        f"- Holdout Window: `{meta['start_iso']}` -> `{meta['end_iso']}` (zero overlap with R1/R2)",
        f"- 1h Primary Verdict: `{report['audit_1h']['verdict']}`",
        f"- 4h Secondary Verdict: `{report['audit_4h']['verdict']}`",
        f"- Null Shifts: `{meta['n_null_shifts']}` (seed `{meta['rng_seed']}`, synchronized)",
        "",
    ]
    for key in ("audit_1h", "audit_4h"):
        sec = report[key]
        lines.append(f"### {sec['timeframe']} Holdout Verdict: `{sec['verdict']}`")
        if sec["failed_gates"]:
            lines.append(f"- Failed Gates: `{', '.join(sec['failed_gates'])}`")
        lines.extend(
            [
                "",
                (
                    "| Model | 0bps Sharpe | 16bps Sharpe | 16bps Ret | PF | Trades | "
                    "Pos Syms | 32bps Ret | Null p_base | Null p95 |"
                ),
                "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for m_name, entry in sec["models"].items():
            zm, bm, sm = entry["oos_zero"], entry["oos_base"], entry["oos_stress_2x"]
            nb = entry.get("null_base")
            p_str = f"{nb['p_raw']:.4f}" if nb else "-"
            p95_str = f"{nb['null_p95_sharpe']:.3f}" if nb else "-"
            lines.append(
                f"| {m_name} | {zm['sharpe']:.3f} | {bm['sharpe']:.3f} | "
                f"{bm['total_return'] * 100:.2f}% | {bm['profit_factor']:.2f} | "
                f"{bm['total_trades']} | {bm['positive_symbols']}/6 | "
                f"{sm['total_return'] * 100:.2f}% | {p_str} | {p95_str} |"
            )
        bd = sec["models"]["R2_H2_frozen"]["breakdown"]
        yr_parts = [
            f"{yr}: {info['total_return'] * 100:+.2f}% (Sh {info['sharpe']:.2f})"
            for yr, info in bd["yearly"].items()
        ]
        lines.append("")
        lines.append(
            f"- Yearly (16bps, pos={bd['positive_years']}/{bd['total_years']}): "
            + " | ".join(yr_parts)
        )
        lng, sht = bd["long"], bd["short"]
        lines.append(
            f"- Long vs Short (16bps): Long {lng['trades']} trades "
            f"({lng['net_return'] * 100:+.2f}%, PF {lng['profit_factor']:.2f}) | "
            f"Short {sht['trades']} trades ({sht['net_return'] * 100:+.2f}%, "
            f"PF {sht['profit_factor']:.2f})"
        )
        lines.append("")
    return "\n".join(lines) + "\n"


def run_frozen_hawkes_4y_audit(cfg: TournamentConfig, cache_dir: Path) -> dict[str, Any]:
    """Fetch 47-month native 1h data and run frozen 1h + 4h independent holdout audit."""
    panels_1h, data_audit = fetch_1h_audit_panels(cfg, cache_dir)
    panels_4h = {sym: resample_1h_to_4h(df) for sym, df in panels_1h.items()}

    cfg_1h = replace(cfg)
    cfg_4h = replace(cfg, survival_gate=r2_survival_gate_4h())

    audit_1h = _run_tf_frozen_audit(
        panels_1h,
        cfg_1h,
        "1h",
        tf_hours=1,
        hawkes_p=FROZEN_1H_HAWKES,
        single_p=FROZEN_1H_SINGLE,
        b1_p=FROZEN_1H_B1,
        b2_p=FROZEN_1H_B2,
        min_trades=100,
    )
    audit_4h = _run_tf_frozen_audit(
        panels_4h,
        cfg_4h,
        "4h",
        tf_hours=4,
        hawkes_p=FROZEN_4H_HAWKES,
        single_p=FROZEN_4H_SINGLE,
        b1_p=FROZEN_4H_B1,
        b2_p=FROZEN_4H_B2,
        min_trades=60,
    )

    now = datetime.now(tz=UTC)
    return {
        "metadata": {
            "generated_at_utc": now.isoformat(),
            "start_iso": AUDIT_START_ISO,
            "end_iso": AUDIT_END_ISO,
            "symbols": list(cfg.symbols),
            "n_null_shifts": cfg.n_null_shifts,
            "rng_seed": cfg.rng_seed,
        },
        "data_audit": data_audit,
        "audit_1h": audit_1h,
        "audit_4h": audit_4h,
    }
