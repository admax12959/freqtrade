# ruff: noqa: RUF001
"""Causal historical wick visual scanner, shadow backtester, and post-hoc LLM analyst.

Design invariants:
1. Strictly causal rolling sigma_mad (uses only prior bars [i - window : i], zero lookahead).
2. Single source of truth for exit & attribution math (imports AdverseExitModel,
   trailing_stop_pnl, HARD_STOP_LOSS, compute_recovery_half_life, classify_wick directly).
3. Strictly read-only post-hoc LLM analysis: never touches trading decisions or order paths;
   reuses Freqtrade's active LLMStore provider and SSRF PinnedAsyncHTTPTransport.
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx

from freqtrade.constants import Config
from freqtrade.llm.client import _chat_completions_url, _extract_choice_fields
from freqtrade.llm.manager import build_ssrf_policy, create_llm_store
from freqtrade.llm.ssrf import PinnedAsyncHTTPTransport, validate_url_static
from freqtrade.wickcatch.core.attribution import (
    AttributionConfig,
    FillObservation,
    WickRegime,
    classify_wick,
    compute_recovery_half_life,
)
from freqtrade.wickcatch.core.engine import EngineConfig
from freqtrade.wickcatch.core.prob_model import (
    HARD_STOP_LOSS,
    AdverseExitModel,
    robust_sigma,
    trailing_stop_pnl,
)


logger = logging.getLogger(__name__)

_EMOJI_RE = re.compile(r"[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0000FE0F]")
_BAR_MS = 60_000
_PRE_WINDOW_BARS = 12
_POST_WINDOW_BARS = 30
_MAX_ANALYZE_ITEMS = 25


def strip_emojis(text: str) -> str:
    """Enforce zero-emoji policy even on free-form LLM output."""
    return _EMOJI_RE.sub("", text)


@dataclass(frozen=True, slots=True)
class Bar1m:
    ts_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

    def to_list(self) -> list[float | int]:
        return [self.ts_ms, self.open, self.high, self.low, self.close, self.volume]


def coerce_bars(raw: Sequence[Bar1m | Mapping[str, Any] | Sequence[Any]]) -> list[Bar1m]:
    """Normalize Bar1m, dict, or OHLCV sequence rows into chronologically sorted Bar1m list."""
    by_ts: dict[int, Bar1m] = {}
    for row in raw:
        try:
            if isinstance(row, Bar1m):
                ts = int(row.ts_ms)
                op = float(row.open)
                hi = float(row.high)
                lo = float(row.low)
                cl = float(row.close)
                vol = float(row.volume)
            elif isinstance(row, Mapping):
                ts = int(row["ts_ms"])
                op = float(row["open"])
                hi = float(row["high"])
                lo = float(row["low"])
                cl = float(row["close"])
                vol = float(row.get("volume", 0.0))
            else:
                ts = int(row[0])
                op = float(row[1])
                hi = float(row[2])
                lo = float(row[3])
                cl = float(row[4])
                vol = float(row[5]) if len(row) > 5 else 0.0
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if op <= 0.0 or hi <= 0.0 or lo <= 0.0 or cl <= 0.0:
            continue
        if not all(math.isfinite(x) for x in (op, hi, lo, cl, vol)):
            continue
        by_ts[ts] = Bar1m(ts, op, max(hi, op, cl), min(lo, op, cl), cl, max(0.0, vol))
    return [by_ts[k] for k in sorted(by_ts)]


def _simulate_shadow_exit(
    *,
    entry_price: float,
    ref_price: float,
    post_bars: Sequence[Bar1m],
    cfg: EngineConfig,
) -> dict[str, Any]:
    """Simulate 30m forward shadow exit using canonical AdverseExitModel and trailing_stop_pnl."""
    model = AdverseExitModel(p_0=0.35, tau_half=900.0)
    u_peak = 0.0
    max_rebound = 0.0
    max_adverse = 0.0
    exit_reason = "wick_time_stop"
    exit_price = post_bars[-1].close if post_bars else entry_price
    exit_offset_s = len(post_bars) * 60.0
    exit_bar_ts = post_bars[-1].ts_ms if post_bars else 0

    for idx, bar in enumerate(post_bars, start=1):
        elapsed_s = float(idx * 60)
        u_low = (bar.low - entry_price) / entry_price
        u_high = (bar.high - entry_price) / entry_price
        u_close = (bar.close - entry_price) / entry_price
        max_adverse = min(max_adverse, u_low)
        max_rebound = max(max_rebound, u_high)

        if u_low <= -cfg.hard_stop:
            exit_reason = "wick_hard_stop"
            exit_price = entry_price * (1.0 - cfg.hard_stop)
            exit_offset_s = elapsed_s
            exit_bar_ts = bar.ts_ms
            break

        u_peak = max(u_peak, u_high)
        stop_pnl = trailing_stop_pnl(u_peak, cfg.trail_tiers)
        if stop_pnl is not None and u_close <= stop_pnl:
            exit_reason = "wick_trailing"
            exit_price = entry_price * (1.0 + stop_pnl)
            exit_offset_s = elapsed_s
            exit_bar_ts = bar.ts_ms
            break

        if ref_price > entry_price:
            target_px = entry_price + model.target_ratio(elapsed_s) * (ref_price - entry_price)
            if bar.high >= target_px:
                exit_reason = "wick_target"
                exit_price = target_px
                exit_offset_s = elapsed_s
                exit_bar_ts = bar.ts_ms
                break

        if model.time_stop(elapsed_s):
            exit_reason = "wick_time_stop"
            exit_price = bar.close
            exit_offset_s = elapsed_s
            exit_bar_ts = bar.ts_ms
            break

    gross_ret = (exit_price - entry_price) / entry_price
    net_ret = gross_ret - cfg.fee_roundtrip
    return {
        "exit_reason": exit_reason,
        "exit_price": exit_price,
        "exit_offset_s": exit_offset_s,
        "exit_bar_ts_ms": exit_bar_ts,
        "shadow_pnl_bps": net_ret * 10000.0,
        "max_rebound_pct": max(0.0, max_rebound),
        "max_adverse_pct": abs(min(0.0, max_adverse)),
    }


def scan_historical_wicks(  # noqa: C901
    bars_by_symbol: Mapping[str, Sequence[Bar1m]],
    *,
    ref_bars_by_symbol: Mapping[str, Mapping[int, Bar1m]] | None = None,
    cfg: EngineConfig | None = None,
    attr_cfg: AttributionConfig | None = None,
    min_dd: float = 0.002,
    min_z: float = 2.5,
    cooldown_bars: int = 5,
    limit: int = 120,
) -> dict[str, Any]:
    """Scan multi-symbol 1m OHLCV bars causally and return visual wick history + summary stats."""
    cfg = cfg or EngineConfig()
    attr_cfg = attr_cfg or AttributionConfig()
    ref_map = ref_bars_by_symbol or {}
    # Pre-index per-timestamp drawdowns across all watched symbols for simultaneous breadth proxy.
    ts_dd_by_sym: dict[int, dict[str, float]] = {}
    for sym, bars in bars_by_symbol.items():
        for b in bars:
            dd = max(0.0, (b.open - b.low) / b.open)
            ts_dd_by_sym.setdefault(b.ts_ms, {})[sym] = dd

    detected: list[dict[str, Any]] = []
    for sym, bars in sorted(bars_by_symbol.items()):
        n = len(bars)
        if n < 20:
            continue
        returns = [(b.close - b.open) / b.open for b in bars]
        ref_by_ts = ref_map.get(sym, {})
        last_fired_idx = -cooldown_bars - 1
        last_fired_dd = 0.0

        for i in range(15, n):
            b = bars[i]
            dd = max(0.0, (b.open - b.low) / b.open)
            if dd < min_dd:
                continue
            win_start = max(0, i - cfg.returns_window)
            # Strictly causal volatility estimate: uses bars [win_start : i] ONLY.
            win_rets = returns[win_start:i]
            sigma = robust_sigma(win_rets)
            mean_abs = sum(abs(r) for r in win_rets) / max(1, len(win_rets))
            if sigma <= 1e-4 and mean_abs > 1e-4:
                sigma = max(1e-4, mean_abs * 1.2533)
            z_score = dd / max(sigma, 1e-4)
            if z_score < min_z and dd < 0.005:
                continue
            in_cooldown = i - last_fired_idx <= cooldown_bars
            if in_cooldown and dd <= last_fired_dd * 1.5:
                continue

            last_fired_idx = i
            last_fired_dd = dd
            tier1_depth = max(cfg.d_min, min(cfg.d_max, 2.5 * sigma))
            tier1_px = b.open * (1.0 - tier1_depth)
            touched_tier1 = b.low <= tier1_px
            entry_px = tier1_px if touched_tier1 else min(b.close, b.low * 1.0005)
            if entry_px >= b.open:
                entry_px = b.low

            post_bars = bars[i + 1 : min(n, i + 1 + _POST_WINDOW_BARS)]
            post_pairs = [
                (float(idx * 60), pb.high) for idx, pb in enumerate(post_bars, start=1)
            ]
            hl_s = (
                compute_recovery_half_life(b.open, entry_px, post_pairs)
                if (post_pairs and b.open > entry_px > 0.0)
                else None
            )
            end_px = post_bars[-1].close if post_bars else b.close
            denom = max(b.open - entry_px, 1e-12)
            end_rec = max(0.0, min(2.0, (end_px - entry_px) / denom))

            ref_bar = ref_by_ts.get(b.ts_ms)
            if ref_bar is not None:
                r_ref = max(0.0, (ref_bar.open - ref_bar.low) / ref_bar.open)
                ref_source = "okx"
            else:
                r_ref = None
                ref_source = "none"

            same_ts = ts_dd_by_sym.get(b.ts_ms, {})
            total_syms = max(1, len(same_ts))
            dropping_syms = sum(1 for v in same_ts.values() if v >= 0.0015)
            breadth = dropping_syms / total_syms

            # Deterministic post-hoc classification via canonical classify_wick.
            obs_r_ref = r_ref if r_ref is not None else (dd if breadth >= 0.5 else 0.0)
            attr = classify_wick(
                FillObservation(
                    r_local=min(1.0, dd),
                    r_ref=min(1.0, obs_r_ref),
                    market_breadth=min(1.0, breadth),
                    major_drawdown_z=max(0.0, z_score if breadth >= 0.5 else 0.0),
                    recovery_half_life_s=hl_s,
                    end_recovery_ratio=end_rec,
                ),
                attr_cfg,
            )

            shadow = _simulate_shadow_exit(
                entry_price=entry_px,
                ref_price=b.open,
                post_bars=post_bars,
                cfg=cfg,
            )
            rebound_in_bar = (
                max(0.0, min(1.0, (b.close - b.low) / (b.open - b.low)))
                if b.open > b.low
                else 0.0
            )
            win_lo = max(0, i - _PRE_WINDOW_BARS)
            win_hi = min(n, i + 1 + _POST_WINDOW_BARS)
            candles = [cb.to_list() for cb in bars[win_lo:win_hi]]

            detected.append(
                {
                    "id": f"{sym}:{b.ts_ms}",
                    "symbol": sym,
                    "ts_ms": b.ts_ms,
                    "open": b.open,
                    "high": b.high,
                    "low": b.low,
                    "close": b.close,
                    "drawdown": dd,
                    "sigma_mad": sigma,
                    "z_score": z_score,
                    "rebound_in_bar": rebound_in_bar,
                    "ref_drawdown": r_ref,
                    "ref_source": ref_source,
                    "rho_venue": (r_ref / dd) if (r_ref is not None and dd > 1e-9) else None,
                    "basket_breadth": breadth,
                    "regime": attr.regime.value,
                    "reason_code": attr.reason_code.value,
                    "touched_tier1": touched_tier1,
                    "tier1_price": tier1_px,
                    "shadow_entry_price": entry_px,
                    "shadow_hard_stop_price": entry_px * (1.0 - HARD_STOP_LOSS),
                    "shadow_target_price": entry_px + 0.5 * (b.open - entry_px),
                    "recovery_half_life_s": hl_s,
                    "end_recovery_ratio": end_rec,
                    "shadow_exit_reason": shadow["exit_reason"],
                    "shadow_exit_price": shadow["exit_price"],
                    "shadow_exit_offset_s": shadow["exit_offset_s"],
                    "shadow_exit_bar_ts_ms": shadow["exit_bar_ts_ms"],
                    "shadow_pnl_bps": shadow["shadow_pnl_bps"],
                    "max_rebound_pct": shadow["max_rebound_pct"],
                    "max_adverse_pct": shadow["max_adverse_pct"],
                    "candles": candles,
                }
            )

    detected.sort(key=lambda x: x["ts_ms"], reverse=True)
    items = detected[: max(1, limit)]

    regime_counts = {r.value: 0 for r in WickRegime}
    by_hour: dict[int, dict[str, int]] = {
        h: {r.value: 0 for r in WickRegime} for h in range(24)
    }
    by_symbol: dict[str, int] = {}
    pnl_list: list[float] = []
    hl_list: list[float] = []
    wins = 0
    touched_t1 = 0
    for item in items:
        reg = item["regime"]
        regime_counts[reg] = regime_counts.get(reg, 0) + 1
        hr = datetime.fromtimestamp(item["ts_ms"] / 1000.0, tz=UTC).hour
        by_hour[hr][reg] = by_hour[hr].get(reg, 0) + 1
        by_symbol[item["symbol"]] = by_symbol.get(item["symbol"], 0) + 1
        pnl = float(item["shadow_pnl_bps"])
        pnl_list.append(pnl)
        if pnl > 0.0:
            wins += 1
        if item["touched_tier1"]:
            touched_t1 += 1
        if item["recovery_half_life_s"] is not None:
            hl_list.append(float(item["recovery_half_life_s"]))

    hl_sorted = sorted(hl_list)
    median_hl = hl_sorted[len(hl_sorted) // 2] if hl_sorted else None
    total = len(items)
    summary = {
        "total_wicks": total,
        "regime_counts": regime_counts,
        "touched_tier1_count": touched_t1,
        "shadow_win_rate": (wins / total) if total > 0 else None,
        "avg_shadow_pnl_bps": (sum(pnl_list) / total) if total > 0 else None,
        "median_recovery_half_life_s": median_hl,
        "by_hour_utc": [{"hour": h, **by_hour[h]} for h in range(24)],
        "by_symbol": by_symbol,
    }
    return {"summary": summary, "items": items}


def build_llm_analysis_bundle(
    *,
    scan_result: dict[str, Any],
    scope: str = "batch",
    wick_id: str | None = None,
    question: str = "",
) -> dict[str, Any]:
    """Build a compact structured JSON + Markdown dossier for local or external LLM analysis."""
    items = list(scan_result.get("items") or [])
    summary = dict(scan_result.get("summary") or {})
    if scope == "single" and wick_id:
        selected = [it for it in items if it["id"] == wick_id]
    else:
        selected = items[:_MAX_ANALYZE_ITEMS]

    compact_items = [
        {
            "id": it["id"],
            "symbol": it["symbol"],
            "time_utc": datetime.fromtimestamp(it["ts_ms"] / 1000.0, tz=UTC).strftime(
                "%Y-%m-%d %H:%M:%S"
            ),
            "drawdown_pct": round(it["drawdown"] * 100.0, 3),
            "z_score": round(it["z_score"], 2),
            "rebound_in_bar_pct": round(it["rebound_in_bar"] * 100.0, 1),
            "ref_drawdown_pct": round(it["ref_drawdown"] * 100.0, 3)
            if it["ref_drawdown"] is not None
            else None,
            "rho_venue": round(it["rho_venue"], 3) if it["rho_venue"] is not None else None,
            "basket_breadth_pct": round(it["basket_breadth"] * 100.0, 1),
            "regime": it["regime"],
            "touched_tier1": it["touched_tier1"],
            "recovery_half_life_s": it["recovery_half_life_s"],
            "shadow_exit_reason": it["shadow_exit_reason"],
            "shadow_pnl_bps": round(it["shadow_pnl_bps"], 1),
            "max_rebound_pct": round(it["max_rebound_pct"] * 100.0, 3),
            "max_adverse_pct": round(it["max_adverse_pct"] * 100.0, 3),
        }
        for it in selected
    ]

    json_bundle = {
        "schema": "wick_llm_research_bundle_v1",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "scope": scope,
        "question": question.strip() or None,
        "summary": summary,
        "wicks": compact_items,
    }

    lines = [
        "# 插针历史行为结构化复盘数据包 (Wick Research Bundle)",
        "",
        f"- 生成时间 (UTC): {json_bundle['generated_at_utc']}",
        f"- 分析范围: {scope} (包含 {len(compact_items)} 条插针记录)",
        f"- 总插针数: {summary.get('total_wicks', 0)}",
        f"- 归因分布: {json.dumps(summary.get('regime_counts', {}), ensure_ascii=False)}",
        f"- 模拟胜率: {summary.get('shadow_win_rate')}",
        f"- 平均模拟收益 (bps): {summary.get('avg_shadow_pnl_bps')}",
        "",
        "## 插针样本明细",
        (
            "| 时间 (UTC) | 标的 | 下探(%) | 波动倍数 | 同步率 | "
            "广度(%) | 归类 | 模拟出场 | 模拟收益(bps) |"
        ),
        "| --- | --- | ---: | ---: | ---: | ---: | --- | --- | ---: |",
    ]
    for it in compact_items:
        rho_s = f"{it['rho_venue']:.2f}" if it["rho_venue"] is not None else "--"
        lines.append(
            f"| {it['time_utc']} | {it['symbol']} | -{it['drawdown_pct']:.2f}% "
            f"| {it['z_score']:.1f}x | {rho_s} | {it['basket_breadth_pct']:.0f}% "
            f"| {it['regime']} | {it['shadow_exit_reason']} | {it['shadow_pnl_bps']:+.1f} |"
        )
    lines.extend(
        [
            "",
            "## 推荐给 LLM 的复盘提示词",
            "请从第一性原理出发，仅基于上述真实统计数据，用通俗易懂的简体中文（禁止使用任何表情符号）分析：",
            "1. 这批插针中孤立假针与全市场恐慌砸盘的真实占比与特征差异；",
            "2. 哪些深度与时间段模拟接针表现更好，哪些情况下容易演变成逆向趋势亏损；",
            "3. 针对接针深度、时间止损与追踪止盈给出 2-3 条可验证的改进建议。",
        ]
    )
    return {"json_bundle": json_bundle, "markdown_dossier": "\n".join(lines)}


def parse_llm_review_payload(raw_text: str) -> dict[str, Any]:
    """Parse structured JSON from local LLM output with safe plain-text fallback."""
    cleaned = strip_emojis(raw_text).strip()
    candidate = cleaned
    if "```" in candidate:
        m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", candidate, flags=re.DOTALL)
        if m:
            candidate = m.group(1)
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(candidate[start : end + 1])
            if isinstance(obj, dict):
                return {
                    "headline": strip_emojis(str(obj.get("headline") or "")).strip(),
                    "regime_audit": strip_emojis(str(obj.get("regime_audit") or "")).strip(),
                    "risk_warnings": [
                        strip_emojis(str(x)).strip()
                        for x in (obj.get("risk_warnings") or [])
                        if str(x).strip()
                    ],
                    "parameter_suggestions": [
                        strip_emojis(str(x)).strip()
                        for x in (obj.get("parameter_suggestions") or [])
                        if str(x).strip()
                    ],
                    "beginner_takeaway": strip_emojis(
                        str(obj.get("beginner_takeaway") or "")
                    ).strip(),
                    "raw_text": cleaned,
                }
        except json.JSONDecodeError:
            pass
    return {
        "headline": cleaned.splitlines()[0][:120] if cleaned else "模型未返回有效内容",
        "regime_audit": cleaned,
        "risk_warnings": [],
        "parameter_suggestions": [],
        "beginner_takeaway": "",
        "raw_text": cleaned,
    }


def _build_pinned_transport(config: Config) -> PinnedAsyncHTTPTransport:
    """Construct the canonical SSRF-pinned transport (timeouts live on httpx.AsyncClient)."""
    return PinnedAsyncHTTPTransport(build_ssrf_policy(config))


async def run_posthoc_llm_analysis(
    *,
    config: Config,
    bundle: dict[str, Any],
    question: str = "",
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Call Freqtrade's active LLM provider (e.g. 127.0.0.1:8001) for post-hoc wick analysis."""
    store = create_llm_store(config)
    provider = store.get_provider_runtime()
    if provider is None:
        providers = store.list_providers()
        if providers:
            provider = store.get_provider_runtime(providers[0].id)
    if provider is None:
        raise ValueError("未找到可用的 LLM Provider，请先在 LLM 页面或配置中绑定 127.0.0.1:8001。")

    api_key = provider.api_key or ""
    policy = build_ssrf_policy(config)
    url = _chat_completions_url(provider.base_url)
    validate_url_static(url, policy)

    system_prompt = (
        "你是一位严谨的第一性原理量化复盘分析师。"
        "你只能基于用户提供的真实历史插针统计数据进行事后复盘，严禁编造数字，严禁使用任何表情符号(Emoji)。"
        "请用小白也能轻松看懂的简体中文，严格输出一个 JSON 对象，包含以下键："
        "headline (一句话核心结论), "
        "regime_audit (插针性质复核：孤立假针 vs 全市场恐慌 vs 逆向趋势), "
        "risk_warnings (字符串数组，指出2-3个最关键的真实风险或数据盲区), "
        "parameter_suggestions (字符串数组，给出2-3条带具体数字的可验证改进建议), "
        "beginner_takeaway (一段给交易新手的通俗总结，不超过120字)。"
    )
    user_payload = {
        "analysis_goal": question.strip()
        or "请复盘这批历史插针的特征、胜率、风险盲区，并用通俗中文给出改进建议。",
        "data": bundle["json_bundle"],
    }
    req_body: dict[str, Any] = {
        "model": provider.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ],
        "temperature": 0.2,
        "max_tokens": 1200,
        "stream": False,
        "response_format": {"type": "json_object"},
    }
    if provider.send_chat_template_kwargs:
        req_body["chat_template_kwargs"] = {"enable_thinking": False}

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    t0 = time.perf_counter()
    active_transport = transport or _build_pinned_transport(config)
    async with httpx.AsyncClient(
        transport=active_transport, timeout=httpx.Timeout(45.0, connect=5.0)
    ) as client:
        resp = await client.post(url, json=req_body, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    latency_ms = (time.perf_counter() - t0) * 1000.0
    content, _, _, prompt_tokens, completion_tokens = _extract_choice_fields(data)
    parsed = parse_llm_review_payload(content)
    return {
        "analysis_id": f"llm-{uuid4().hex[:10]}",
        "ts_ms": int(time.time() * 1000),
        "provider_name": provider.name,
        "base_url": provider.base_url,
        "model": provider.model,
        "latency_ms": round(latency_ms, 1),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "scope": bundle["json_bundle"]["scope"],
        "wick_count": len(bundle["json_bundle"]["wicks"]),
        "question": question.strip() or None,
        **parsed,
    }
