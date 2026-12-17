"""CLI entrypoint (`fetch` and `run`) and Markdown/JSON scorecard generator."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from research.phase_transition.config import (
    TournamentConfig,
    r2_completeness_gate_1h,
    r2_completeness_gate_4h,
    r2_survival_gate_4h,
)
from research.phase_transition.data import (
    fetch_and_build_all,
    load_panels,
    resample_panel,
    resample_panel_15m,
    validate_panel_completeness,
)
from research.phase_transition.evaluation import run_r2_tournament, run_timeframe_tournament
from research.phase_transition.hawkes_audit import (
    render_hawkes_audit_markdown,
    run_frozen_hawkes_4y_audit,
)


def _fmt_num(val: float | None, digits: int = 3) -> str:
    if val is None:
        return "N/A"
    if val == float("inf"):
        return "inf"
    if val == float("-inf"):
        return "-inf"
    return f"{val:.{digits}f}"


def _render_tf_table(tf_data: dict[str, Any]) -> list[str]:
    """Render concise markdown summary table for any timeframe tournament dynamically."""
    verdicts = tf_data["verdicts"]
    models = tf_data["models"]
    has_local = any("local_base_holm_m3" in v for v in verdicts.values())
    if has_local:
        header = (
            "| Model | Verdict / Role | 0bps Sharpe | 16bps Sharpe | 16bps Ret | "
            "PF | Trades | Pos Syms | 32bps Ret | Cum Holm(m=6) | Local(m=3) | Zero Cum p |"
        )
        sep = (
            "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | "
            "---: | ---: | ---: | ---: |"
        )
    else:
        header = (
            "| Model | Verdict / Role | 0bps Sharpe | 16bps Sharpe | 16bps Ret | "
            "PF | Trades | Pos Syms | 32bps Ret | Base Holm p | Zero Holm p |"
        )
        sep = "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"

    lines = [
        f"### {tf_data['timeframe']} Scorecard (Survived: {tf_data['survived_count']}/3)",
        "",
        header,
        sep,
    ]
    for key, entry in models.items():
        if key == "H4_carry_residual_check":
            continue
        z_m = entry.get("oos_zero")
        b_m = entry.get("oos_base")
        s_m = entry.get("oos_stress_2x")
        if key in verdicts:
            v_info = verdicts[key]
            v_str = f"{v_info['verdict']} ({v_info['reason']})"
            bh_p = _fmt_num(v_info["base_holm_p"], 4)
            zh_p = _fmt_num(v_info["zero_holm_p"], 4)
            lh_p = _fmt_num(v_info.get("local_base_holm_m3"), 4)
        else:
            v_str = "CONTROL"
            bh_p = "-"
            zh_p = "-"
            lh_p = "-"

        row = (
            f"| {key} | {v_str} | "
            f"{_fmt_num(z_m['sharpe'] if z_m else None)} | "
            f"{_fmt_num(b_m['sharpe'] if b_m else None)} | "
            f"{_fmt_num((b_m['total_return'] * 100.0) if b_m else None, 2)}% | "
            f"{_fmt_num(b_m['profit_factor'] if b_m else None, 2)} | "
            f"{b_m['total_trades'] if b_m else 0} | "
            f"{b_m['positive_symbols'] if b_m else 0}/6 | "
            f"{_fmt_num((s_m['total_return'] * 100.0) if s_m else None, 2)}% | "
        )
        if has_local:
            row += f"{bh_p} | {lh_p} | {zh_p} |"
        else:
            row += f"{bh_p} | {zh_p} |"
        lines.append(row)

    if "H4_carry_residual_check" in models:
        conf = models["H4_carry_residual_check"]
        conf_b = conf.get("oos_base")
        lines.append("")
        lines.append(
            f"- H4 Carry-Arb Confounder Check: passed={conf['passed']}, "
            f"oos_base_sharpe={_fmt_num(conf_b['sharpe'] if conf_b else None)}, "
            f"oos_base_ret={_fmt_num((conf_b['total_return'] * 100.0) if conf_b else None, 2)}%"
        )
    lines.append("")
    return lines


def render_markdown_report(report: dict[str, Any]) -> str:
    """Render immutable human-readable Markdown tournament report (Round 1 or Round 2)."""
    meta = report["metadata"]
    is_r2 = "primary_1h" in report
    prim = report["primary_1h"] if is_r2 else report["primary_5m"]
    sec = report["secondary_4h"] if is_r2 else report["secondary_15m"]
    title = (
        "# Round 2: 1h/4h Low-Frequency Regime Offline Alpha Falsification Report"
        if is_r2
        else "# Phase-Transition Offline Alpha Falsification Report"
    )
    lines = [
        title,
        "",
        f"- Generated UTC: `{meta['generated_at_utc']}`",
        f"- Primary {prim['timeframe']} Verdict: `{prim['survived_count']}/3 SURVIVED`",
        f"- Secondary {sec['timeframe']} Replication: `{sec['survived_count']}/3 SURVIVED`",
        f"- Universe: `{', '.join(meta['symbols'])}`",
        f"- Dev: `{meta['dev_start_iso']}` -> `{meta['dev_end_iso']}`",
        f"- Locked OOS: `{meta['oos_start_iso']}` -> `{meta['oos_end_iso']}`",
        (
            f"- Null Shifts: `{meta['n_null_shifts']}` "
            f"(seed `{meta['rng_seed']}`, synchronized cross-symbol)"
        ),
    ]
    if is_r2:
        lines.append(
            "- Statistical Notice: Second-Look OOS (same holdout window as Round 1); "
            "SURVIVED requires Cumulative Holm (m=6) < 0.05."
        )
    lines.append("")
    lines.extend(_render_tf_table(prim))
    lines.extend(_render_tf_table(sec))
    return "\n".join(lines) + "\n"


def _cmd_fetch(cfg: TournamentConfig, cache_dir: Path) -> int:
    audit = fetch_and_build_all(cfg, cache_dir)
    dl = audit["download"]
    print(
        f"Fetch complete: total={dl['total_specs']} "
        f"downloaded={dl['counts']['downloaded']} "
        f"cached={dl['counts']['cached']} "
        f"missing_404={dl['counts']['missing_404']} "
        f"errors={dl['counts']['error']}"
    )
    for sym, info in audit["panels"].items():
        print(
            f"  {sym}: rows={info['rows']} "
            f"kline={info['kline_valid_ratio']:.4f} "
            f"prem={info['prem_valid_ratio']:.4f} "
            f"metrics={info['metrics_valid_ratio']:.4f} "
            f"funding_events={info['funding_settlement_count']}"
        )
    return 0


def _cmd_run(cfg: TournamentConfig, cache_dir: Path) -> int:
    panels_5m = load_panels(cfg, cache_dir)
    data_audit = validate_panel_completeness(panels_5m, cfg)
    panels_15m = {sym: resample_panel_15m(df) for sym, df in panels_5m.items()}

    primary_5m = run_timeframe_tournament(panels_5m, cfg, "5m")
    secondary_15m = run_timeframe_tournament(panels_15m, cfg, "15m")

    now = datetime.now(tz=UTC)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    report: dict[str, Any] = {
        "metadata": {
            "generated_at_utc": now.isoformat(),
            "symbols": list(cfg.symbols),
            "dev_start_iso": cfg.dev_start_iso,
            "dev_end_iso": cfg.dev_end_iso,
            "oos_start_iso": cfg.oos_start_iso,
            "oos_end_iso": cfg.oos_end_iso,
            "n_null_shifts": cfg.n_null_shifts,
            "rng_seed": cfg.rng_seed,
        },
        "data_audit": data_audit,
        "primary_5m": primary_5m,
        "secondary_15m": secondary_15m,
    }

    reports_dir = cache_dir / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    json_path = reports_dir / f"tournament_{stamp}.json"
    md_path = reports_dir / f"tournament_{stamp}.md"

    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    md_text = render_markdown_report(report)
    md_path.write_text(md_text, encoding="utf-8")

    print(md_text)
    print(f"Saved JSON report: {json_path}")
    print(f"Saved Markdown report: {md_path}")
    return 0


def _cmd_run_r2(cfg: TournamentConfig, cache_dir: Path) -> int:
    panels_5m = load_panels(cfg, cache_dir)
    panels_1h = {sym: resample_panel(df, 60) for sym, df in panels_5m.items()}
    panels_4h = {sym: resample_panel(df, 240) for sym, df in panels_5m.items()}

    audit_1h = validate_panel_completeness(panels_1h, cfg, r2_completeness_gate_1h())
    audit_4h = validate_panel_completeness(panels_4h, cfg, r2_completeness_gate_4h())

    cfg_1h = replace(cfg)
    cfg_4h = replace(cfg, survival_gate=r2_survival_gate_4h())

    primary_1h = run_r2_tournament(panels_1h, cfg_1h, "1h", tf_hours=1)
    secondary_4h = run_r2_tournament(panels_4h, cfg_4h, "4h", tf_hours=4)

    now = datetime.now(tz=UTC)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    report: dict[str, Any] = {
        "metadata": {
            "round": 2,
            "generated_at_utc": now.isoformat(),
            "symbols": list(cfg.symbols),
            "dev_start_iso": cfg.dev_start_iso,
            "dev_end_iso": cfg.dev_end_iso,
            "oos_start_iso": cfg.oos_start_iso,
            "oos_end_iso": cfg.oos_end_iso,
            "n_null_shifts": cfg.n_null_shifts,
            "rng_seed": cfg.rng_seed,
            "second_look_oos": True,
        },
        "data_audit_1h": audit_1h,
        "data_audit_4h": audit_4h,
        "primary_1h": primary_1h,
        "secondary_4h": secondary_4h,
    }

    reports_dir = cache_dir / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    json_path = reports_dir / f"tournament_r2_{stamp}.json"
    md_path = reports_dir / f"tournament_r2_{stamp}.md"

    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    md_text = render_markdown_report(report)
    md_path.write_text(md_text, encoding="utf-8")

    print(md_text)
    print(f"Saved JSON report: {json_path}")
    print(f"Saved Markdown report: {md_path}")
    return 0


def _cmd_audit_hawkes(cfg: TournamentConfig, cache_dir: Path) -> int:
    report = run_frozen_hawkes_4y_audit(cfg, cache_dir)
    stamp = datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%SZ")
    reports_dir = cache_dir / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    json_path = reports_dir / f"hawkes_audit_4y_{stamp}.json"
    md_path = reports_dir / f"hawkes_audit_4y_{stamp}.md"
    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    md_text = render_hawkes_audit_markdown(report)
    md_path.write_text(md_text, encoding="utf-8")
    print(md_text)
    print(f"Saved JSON report: {json_path}")
    print(f"Saved Markdown report: {md_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint supporting `fetch`, `run`, `run-r2`, and `audit-hawkes` subcommands."""
    parser = argparse.ArgumentParser(
        prog="python -m research.phase_transition",
        description=(
            "Binance USDT-M perpetuals phase-transition offline alpha falsification harness"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd_name in ("fetch", "run", "run-r2", "audit-hawkes"):
        sp = sub.add_parser(cmd_name)
        sp.add_argument(
            "--cache-dir",
            type=Path,
            default=None,
            help="Override cache directory (default: user_data/data/phase_transition_cache)",
        )

    args = parser.parse_args(argv)
    cfg = TournamentConfig()
    cache_dir = args.cache_dir if args.cache_dir is not None else cfg.default_cache_dir

    try:
        if args.command == "fetch":
            return _cmd_fetch(cfg, cache_dir)
        if args.command == "run-r2":
            return _cmd_run_r2(cfg, cache_dir)
        if args.command == "audit-hawkes":
            return _cmd_audit_hawkes(cfg, cache_dir)
        return _cmd_run(cfg, cache_dir)
    except (FileNotFoundError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
