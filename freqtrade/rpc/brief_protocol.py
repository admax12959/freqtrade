"""Strategy-agnostic Pentagon BLUF Decision Brief Protocol & Channel Renderers (Zero Emoji).

Any Freqtrade strategy (trend, grid, funding-rate arb, ML, LLM) can construct a
`DecisionBriefPayload` using `BriefMetric` + `build_decision_brief(...)` without writing
any Telegram HTML or Discord Embed formatting code. All emoji stripping and platform
character-limit guards (Discord <= 1024/field & <= 5800 total; Telegram HTML <= 4000)
are enforced centrally here.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from html import escape
from typing import Any, Literal


# Comprehensive Unicode emoji, pictograph, symbol, variation selector, ZWJ, keycap & tag matcher.
_EMOJI_RE = re.compile(
    r"(?:"
    r"[#*0-9]\uFE0F?\u20E3"
    r"|[\U0001F000-\U0001FAFF]"
    r"|[\U000E0020-\U000E007F]"
    r"|[\u2600-\u27BF]"
    r"|[\u231A-\u231B\u2328\u23CF\u23E9-\u23F3\u23F8-\u23FA]"
    r"|[\u00A9\u00AE\u203C\u2049\u2122\u2139\u2194-\u2199\u21A9-\u21AA]"
    r"|[\u24C2\u25AA-\u25AB\u25B6\u25C0\u25FB-\u25FE\u2934-\u2935]"
    r"|[\u2B05-\u2B07\u2B1B-\u2B1C\u2B50\u2B55\u3030\u303D\u3297\u3299]"
    r"|[\uFE0E\uFE0F\u200D\u20E3]"
    r")+",
    flags=re.UNICODE,
)
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")

# Semantic Discord Embed 2.0 left color bar palette
PENTAGON_COLOR_LONG = 0x1B7F4B  # Military green
PENTAGON_COLOR_SHORT = 0xB83232  # Crimson
PENTAGON_COLOR_EXIT = 0xC78D1E  # Amber
PENTAGON_COLOR_ALERT = 0xD92D20  # Red
PENTAGON_COLOR_SYSTEM = 0x1D4E89  # Pentagon navy blue

# Platform length limits
DISCORD_FIELD_MAX = 1024
DISCORD_TITLE_MAX = 256
DISCORD_DESC_MAX = 2048
DISCORD_TOTAL_EMBED_MAX = 5800
TELEGRAM_HTML_MAX = 4000

DEFAULT_TRADABLE_SAFETY_RATIO = 0.95
DEFAULT_BRIEF_TTL_SECS = 300

POSITION_TIERS: tuple[tuple[str, float], ...] = (
    ("全仓 (100%)", 1.0),
    ("3/4仓 (75%)", 0.75),
    ("半仓 (50%)", 0.5),
    ("1/4仓 (25%)", 0.25),
)
VALID_POSITION_FRACTIONS: frozenset[float] = frozenset({1.0, 0.75, 0.5, 0.25})


def contains_emoji(text: str) -> bool:
    """Return True if `text` contains any Unicode emoji, pictograph, or variation selector."""
    if not text:
        return False
    return _EMOJI_RE.search(text) is not None


def strip_emojis(text: str) -> str:
    """Strip all Unicode emojis, pictographs, and variation selectors, tidying affected lines."""
    if not text or not _EMOJI_RE.search(text):
        return text

    cleaned_lines: list[str] = []
    for line in text.splitlines():
        if _EMOJI_RE.search(line):
            had_leading_emoji = bool(_EMOJI_RE.match(line.lstrip(" \t")))
            stripped = _EMOJI_RE.sub("", line)
            stripped = _MULTI_SPACE_RE.sub(" ", stripped)
            if had_leading_emoji:
                stripped = stripped.lstrip(" \t")
            stripped = stripped.rstrip(" \t")
            cleaned_lines.append(stripped)
        else:
            cleaned_lines.append(line)

    result = "\n".join(cleaned_lines)
    if text.endswith("\n") and not result.endswith("\n"):
        result += "\n"
    return result


def compute_sizing_options(
    available_margin: float,
    leverage: float,
    *,
    min_notional: float = 0.0,
    tradable_ratio: float = DEFAULT_TRADABLE_SAFETY_RATIO,
) -> list[dict[str, Any]]:
    """Compute the 4-tier position sizing ladder with safety cushion and min-notional guard."""
    eff_ratio = min(DEFAULT_TRADABLE_SAFETY_RATIO, max(0.1, float(tradable_ratio)))
    eff_margin = max(0.0, float(available_margin or 0.0)) * eff_ratio
    eff_lev = max(1.0, float(leverage or 1.0))
    min_cost = max(0.0, float(min_notional or 0.0))

    options: list[dict[str, Any]] = []
    for label, fraction in POSITION_TIERS:
        stake = round(eff_margin * fraction, 2)
        notional = round(stake * eff_lev, 2)
        meets = (notional >= min_cost) if min_cost > 0 else (stake > 0)
        options.append(
            {
                "label": label,
                "fraction": fraction,
                "stake_amount": stake,
                "notional": notional,
                "meets_min_notional": bool(meets),
            }
        )
    return options


def _fmt_price(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return "N/A"
    if abs(value) >= 1000:
        return f"{value:.2f}"
    if abs(value) >= 1:
        return f"{value:.4f}"
    return f"{value:.6f}"


def _fmt_usdt(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return "N/A"
    return f"{value:.2f} USDT"


def _clamp_str(value: str, limit: int) -> str:
    cleaned = strip_emojis(value)
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(limit - 1, 0)] + "…"


@dataclass(frozen=True)
class BriefMetric:
    """Single pluggable strategy metric item (market, indicator, or account)."""

    label: str
    value: str
    group: Literal["market", "indicator", "account"] = "indicator"

    def to_dict(self) -> dict[str, str]:
        return {
            "label": strip_emojis(str(self.label)),
            "value": strip_emojis(str(self.value)),
            "group": self.group,
        }


@dataclass
class DecisionBriefPayload:
    """Standard strategy-agnostic Pentagon BLUF Decision Brief contract."""

    strategy_name: str
    signal_id: str
    kind: Literal["entry", "exit"]
    pair: str
    side: str
    timeframe: str
    ref_price: float
    leverage: float
    stoploss_price: float | None
    take_profit_price: float | None
    bluf: str
    ttl_secs: int
    expires_at: datetime
    sizing_options: list[dict[str, Any]] = field(default_factory=list)
    situation_metrics: list[BriefMetric] = field(default_factory=list)
    assessment_points: list[str] = field(default_factory=list)
    risk_warnings: list[str] = field(default_factory=list)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    trade_id: int | None = None
    stake_amount: float = 0.0
    notional: float = 0.0
    available_margin: float = 0.0
    entry_tag: str = ""
    confidence: float | None = None
    risk_scale: float | None = None
    trace_id: str = ""

    def synthesize_legacy_summaries(self) -> dict[str, str]:
        """Synthesize backward-compatible ta_summary/account_summary/reasoning/risk_note."""
        ind_parts = [
            f"{m.label}={m.value}" if m.label else m.value
            for m in self.situation_metrics
            if m.group in ("indicator", "market")
        ]
        acct_parts = [
            f"{m.label} {m.value}".strip()
            for m in self.situation_metrics
            if m.group == "account"
        ]
        return {
            "ta_summary": strip_emojis(" | ".join(ind_parts)),
            "account_summary": strip_emojis(" | ".join(acct_parts)),
            "reasoning": strip_emojis("; ".join(p for p in self.assessment_points if p)),
            "risk_note": strip_emojis(" | ".join(w for w in self.risk_warnings if w)),
        }


def build_decision_brief(
    *,
    strategy_name: str,
    signal_id: str,
    kind: Literal["entry", "exit"],
    pair: str,
    side: str,
    timeframe: str,
    ref_price: float,
    leverage: float = 1.0,
    stake_amount: float = 0.0,
    notional: float | None = None,
    available_margin: float = 0.0,
    min_notional: float = 0.0,
    tradable_ratio: float = DEFAULT_TRADABLE_SAFETY_RATIO,
    stoploss_price: float | None = None,
    take_profit_price: float | None = None,
    ttl_secs: int = DEFAULT_BRIEF_TTL_SECS,
    expires_at: datetime | None = None,
    created_at: datetime | None = None,
    trade_id: int | None = None,
    entry_tag: str = "",
    confidence: float | None = None,
    risk_scale: float | None = None,
    trace_id: str = "",
    bluf: str = "",
    sizing_options: list[dict[str, Any]] | None = None,
    situation_metrics: list[BriefMetric] | None = None,
    assessment_points: list[str] | None = None,
    risk_warnings: list[str] | None = None,
) -> DecisionBriefPayload:
    """Build a sanitized, strategy-agnostic `DecisionBriefPayload` with automatic defaults."""
    now = created_at or datetime.now(UTC)
    exp = expires_at or (now + timedelta(seconds=max(30, int(ttl_secs))))
    eff_lev = float(leverage) if leverage and leverage > 0 else 1.0
    eff_stake = float(stake_amount) if stake_amount and stake_amount > 0 else 0.0
    eff_notional = float(notional) if notional is not None else round(eff_stake * eff_lev, 4)
    eff_avail = float(available_margin) if available_margin and available_margin > 0 else eff_stake
    norm_side = side.lower()
    side_zh = "做空" if norm_side == "short" else "做多"

    computed_sizing = (
        list(sizing_options)
        if sizing_options is not None
        else (
            compute_sizing_options(
                eff_avail,
                eff_lev,
                min_notional=min_notional,
                tradable_ratio=tradable_ratio,
            )
            if kind == "entry"
            else []
        )
    )

    if not bluf:
        if kind == "exit":
            trade_ref = f" #{trade_id}" if trade_id is not None else ""
            bluf = (
                f"建议对 {pair} {side_zh}持仓{trade_ref} 执行平仓: "
                f"参考价 {_fmt_price(ref_price)}, 触发信号 {entry_tag or '策略信号'}。"
                "未经人工批准系统不会自动平仓 (交易所 STOP_MARKET 硬止损保持生效)。"
            )
        else:
            bluf = (
                f"建议对 {pair} 执行{side_zh}建仓: 参考价 {_fmt_price(ref_price)}, "
                f"建议杠杆 {eff_lev:.1f}x, 硬止损 {_fmt_price(stoploss_price)} (STOP_MARKET)。"
                "人工批准前系统严禁自动下单。"
            )

    clean_metrics = [
        BriefMetric(
            label=strip_emojis(m.label),
            value=strip_emojis(m.value),
            group=m.group,
        )
        for m in (situation_metrics or [])
    ]
    clean_assess = [strip_emojis(p).strip() for p in (assessment_points or []) if str(p).strip()]
    clean_risks = [strip_emojis(w).strip() for w in (risk_warnings or []) if str(w).strip()]

    return DecisionBriefPayload(
        strategy_name=strip_emojis(strategy_name or "Strategy"),
        signal_id=strip_emojis(signal_id),
        kind=kind,
        pair=strip_emojis(pair),
        side=norm_side,
        timeframe=strip_emojis(timeframe or "-"),
        ref_price=float(ref_price),
        leverage=eff_lev,
        stoploss_price=float(stoploss_price) if stoploss_price is not None else None,
        take_profit_price=float(take_profit_price) if take_profit_price is not None else None,
        bluf=strip_emojis(bluf),
        ttl_secs=max(1, int(ttl_secs)),
        expires_at=exp,
        sizing_options=computed_sizing,
        situation_metrics=clean_metrics,
        assessment_points=clean_assess,
        risk_warnings=clean_risks,
        created_at=now,
        trade_id=trade_id,
        stake_amount=eff_stake,
        notional=eff_notional,
        available_margin=round(eff_avail, 4),
        entry_tag=strip_emojis(entry_tag),
        confidence=float(confidence) if confidence is not None else None,
        risk_scale=float(risk_scale) if risk_scale is not None else None,
        trace_id=strip_emojis(trace_id),
    )


def _coerce_brief_view(signal_or_brief: Any) -> dict[str, Any]:
    """Normalize DecisionBriefPayload, PendingSignal, or dict into a unified rendering view."""
    if isinstance(signal_or_brief, DecisionBriefPayload):
        b = signal_or_brief
        syn = b.synthesize_legacy_summaries()
        expires_str = b.expires_at.astimezone(UTC).strftime("%H:%M:%S UTC")
        return {
            "strategy_name": b.strategy_name,
            "id": b.signal_id,
            "kind": b.kind,
            "pair": b.pair,
            "side_lower": b.side.lower(),
            "side_zh": "做空" if b.side.lower() == "short" else "做多",
            "trade_id": b.trade_id,
            "ref_price": b.ref_price,
            "stake_amount": b.stake_amount,
            "leverage": b.leverage,
            "notional": b.notional,
            "sl_price": b.stoploss_price,
            "tp_price": b.take_profit_price,
            "timeframe": b.timeframe,
            "entry_tag": b.entry_tag or "-",
            "confidence": b.confidence,
            "risk_scale": b.risk_scale,
            "trace_id": b.trace_id or "N/A",
            "bluf": b.bluf,
            "situation_metrics": b.situation_metrics,
            "assessment_points": b.assessment_points,
            "risk_warnings": b.risk_warnings,
            "ta_summary": syn["ta_summary"] or "暂无技术指标快照",
            "account_summary": syn["account_summary"] or "暂无账户保证金摘要",
            "reasoning": syn["reasoning"] or "无附加模型研判说明",
            "risk_note": (
                syn["risk_note"]
                or "已启用实盘人工审批总闸与交易所原生 STOP_MARKET 硬止损, 未经批准严禁自动下单。"
            ),
            "available_margin": b.available_margin,
            "sizing_options": b.sizing_options,
            "ttl_total": b.ttl_secs,
            "expires_str": expires_str,
            "created_iso": b.created_at.astimezone(UTC).isoformat(),
        }

    if hasattr(signal_or_brief, "to_dict") and callable(signal_or_brief.to_dict):
        sig = signal_or_brief.to_dict()
        delta_s = (signal_or_brief.expires_at - signal_or_brief.created_at).total_seconds()
        ttl_total = max(1, int(delta_s))
        expires_str = signal_or_brief.expires_at.astimezone(UTC).strftime("%H:%M:%S UTC")
        created_iso = signal_or_brief.created_at.astimezone(UTC).isoformat()
        raw_metrics = getattr(signal_or_brief, "situation_metrics", [])
        raw_assess = getattr(signal_or_brief, "assessment_points", [])
        raw_risks = getattr(signal_or_brief, "risk_warnings", [])
        strategy_name = (
            getattr(signal_or_brief, "strategy_name", "") or sig.get("strategy_name", "")
        )
    else:
        sig = dict(signal_or_brief)
        ttl_total = int(
            sig.get("ttl_remaining_secs") or sig.get("ttl_secs") or DEFAULT_BRIEF_TTL_SECS
        )
        raw_exp = str(sig.get("expires_at") or "")
        try:
            expires_str = datetime.fromisoformat(raw_exp).astimezone(UTC).strftime("%H:%M:%S UTC")
        except ValueError:
            expires_str = raw_exp or "N/A"
        created_iso = str(sig.get("created_at") or datetime.now(UTC).isoformat())
        raw_metrics = sig.get("situation_metrics") or []
        raw_assess = sig.get("assessment_points") or []
        raw_risks = sig.get("risk_warnings") or []
        strategy_name = str(sig.get("strategy_name") or "")

    metrics: list[BriefMetric] = []
    for item in raw_metrics:
        if isinstance(item, BriefMetric):
            metrics.append(item)
        elif isinstance(item, dict):
            metrics.append(
                BriefMetric(
                    label=str(item.get("label", "")),
                    value=str(item.get("value", "")),
                    group=item.get("group", "indicator"),
                )
            )

    sig_id = str(sig.get("id") or sig.get("signal_id") or "SIG-0000")
    kind = str(sig.get("kind") or "entry").lower()
    pair = str(sig.get("pair") or "UNKNOWN")
    side_lower = str(sig.get("side") or "long").lower()
    side_zh = "做空" if side_lower == "short" else "做多"
    trade_id = sig.get("trade_id")
    ref_price = sig.get("ref_price")
    stake_amount = float(sig.get("stake_amount") or 0.0)
    leverage = float(sig.get("leverage") or 1.0)
    notional = float(sig.get("notional") or round(stake_amount * leverage, 2))
    sl_price = sig.get("stoploss_price")
    tp_price = sig.get("take_profit_price")
    timeframe = str(sig.get("timeframe") or "-")
    entry_tag = str(sig.get("entry_tag") or "-")
    available_margin = float(sig.get("available_margin") or 0.0)
    sizing_options = sig.get("sizing_options") or []
    if kind == "entry" and not sizing_options:
        sizing_options = compute_sizing_options(
            available_margin if available_margin > 0 else stake_amount,
            leverage,
        )

    bluf = str(sig.get("bluf") or "").strip()
    if not bluf:
        if kind == "exit":
            trade_ref = f" #{trade_id}" if trade_id is not None else ""
            bluf = (
                f"建议对 {pair} {side_zh}持仓{trade_ref} 执行平仓: "
                f"参考价 {_fmt_price(ref_price)}, 触发信号 {entry_tag}。"
                "未经人工批准系统不会自动平仓 (交易所 STOP_MARKET 硬止损保持生效)。"
            )
        else:
            bluf = (
                f"建议对 {pair} 执行{side_zh}建仓: 参考价 {_fmt_price(ref_price)}, "
                f"建议杠杆 {leverage:.1f}x, 硬止损 {_fmt_price(sl_price)} (STOP_MARKET)。"
                "人工批准前系统严禁自动下单。"
            )

    return {
        "strategy_name": strip_emojis(strategy_name or "Strategy"),
        "id": strip_emojis(sig_id),
        "kind": kind,
        "pair": strip_emojis(pair),
        "side_lower": side_lower,
        "side_zh": side_zh,
        "trade_id": trade_id,
        "ref_price": ref_price,
        "stake_amount": stake_amount,
        "leverage": leverage,
        "notional": notional,
        "sl_price": sl_price,
        "tp_price": tp_price,
        "timeframe": strip_emojis(timeframe),
        "entry_tag": strip_emojis(entry_tag),
        "confidence": sig.get("confidence"),
        "risk_scale": sig.get("risk_scale"),
        "trace_id": strip_emojis(str(sig.get("trace_id") or "N/A")),
        "bluf": strip_emojis(bluf),
        "situation_metrics": metrics,
        "assessment_points": [strip_emojis(str(p)) for p in raw_assess if str(p).strip()],
        "risk_warnings": [strip_emojis(str(w)) for w in raw_risks if str(w).strip()],
        "ta_summary": strip_emojis(str(sig.get("ta_summary") or "暂无技术指标快照")),
        "account_summary": strip_emojis(str(sig.get("account_summary") or "暂无账户保证金摘要")),
        "reasoning": strip_emojis(str(sig.get("reasoning") or "无附加模型研判说明")),
        "risk_note": strip_emojis(
            str(
                sig.get("risk_note")
                or "已启用实盘人工审批总闸与交易所原生 STOP_MARKET 硬止损, 未经批准严禁自动下单。"
            )
        ),
        "available_margin": available_margin,
        "sizing_options": sizing_options,
        "ttl_total": ttl_total,
        "expires_str": expires_str,
        "created_iso": created_iso,
    }


def _format_sizing_table_lines(sizing_options: list[dict[str, Any]]) -> list[str]:
    if not sizing_options:
        return ["暂无可用仓位测算数据"]
    lines = ["档位          保证金(USDT)  名义价值(USDT)  状态"]
    for opt in sizing_options:
        label = str(opt.get("label") or "-")
        stake = float(opt.get("stake_amount") or 0.0)
        notional = float(opt.get("notional") or 0.0)
        status = "可执行" if opt.get("meets_min_notional", True) else "低于最小额"
        lines.append(f"{label:<11} {stake:>10.2f}  {notional:>12.2f}  {status}")
    return lines


def format_pentagon_brief_sections(signal_or_brief: Any) -> dict[str, str]:
    """Return 5 Chinese Pentagon BLUF sections (strictly zero emoji)."""
    v = _coerce_brief_view(signal_or_brief)
    sig_id = v["id"]
    pair = v["pair"]
    side_zh = v["side_zh"]
    trade_id = v["trade_id"]
    lev_str = f"{v['leverage']:.1f}x"

    if v["kind"] == "exit":
        title = f"[决策简报 // {sig_id}] {pair} — 拟议平仓"
        decision_required = (
            f"- 批准平仓: /approve {sig_id}\n"
            f"- 驳回保留: /reject {sig_id} (TTL {v['ttl_total']}s 超时自动作废, 维持当前持仓)"
        )
    else:
        title = f"[决策简报 // {sig_id}] {pair} — 拟议{side_zh}"
        decision_required = (
            f"- 批准执行 (支持四档仓位): /approve {sig_id} 100%|3/4|1/2|1/4 或指定 USDT 金额\n"
            f"- 驳回放弃: /reject {sig_id} (TTL {v['ttl_total']}s 超时自动作废, 默认不下单)"
        )

    subtitle = (
        f"分类: 实盘人工审批 | 时效截止: {v['expires_str']} (TTL {v['ttl_total']}s) | 状态: 待审批"
    )

    # Build situation from structured BriefMetric if provided, else fallback to ta/account strings
    sit_lines = [f"- 交易对 / 周期: {pair} ({v['timeframe']}) | 信号标签: {v['entry_tag']}"]
    if v["situation_metrics"]:
        ind = [
            f"{m.label}={m.value}" if m.label else m.value
            for m in v["situation_metrics"]
            if m.group in ("indicator", "market")
        ]
        acct = [
            f"{m.label} {m.value}".strip()
            for m in v["situation_metrics"]
            if m.group == "account"
        ]
        sit_lines.append(f"- 指标快照: {' | '.join(ind) if ind else v['ta_summary']}")
        sit_lines.append(f"- 账户敞口: {' | '.join(acct) if acct else v['account_summary']}")
    else:
        sit_lines.append(f"- 指标快照: {v['ta_summary']}")
        sit_lines.append(f"- 账户敞口: {v['account_summary']}")
    situation = "\n".join(sit_lines)

    conf_str = f"{float(v['confidence']):.2f}" if v["confidence"] is not None else "N/A"
    scale_str = f"{float(v['risk_scale']):.2f}" if v["risk_scale"] is not None else "N/A"
    assess_lines = [
        f"- Qwen 置信度: {conf_str} (门槛 0.55) | 风险系数: {scale_str} | Trace ID: {v['trace_id']}"
    ]
    if v["assessment_points"]:
        for pt in v["assessment_points"]:
            assess_lines.append(f"- 研判要点: {pt}")
    else:
        assess_lines.append(f"- 研判依据: {v['reasoning']}")
    assessment = "\n".join(assess_lines)

    risk_text = " | ".join(v["risk_warnings"]) if v["risk_warnings"] else v["risk_note"]
    if v["kind"] == "exit":
        exec_lines = [
            (
                f"- 目标持仓: #{trade_id if trade_id is not None else '-'} ({side_zh}) "
                f"| 参考平仓价: {_fmt_price(v['ref_price'])}"
            ),
            (
                f"- 持仓保证金: {_fmt_usdt(v['stake_amount'])} | 杠杆: {lev_str} "
                f"| 名义价值: {_fmt_usdt(v['notional'])}"
            ),
            f"- 硬止损保护 (STOP_MARKET): {_fmt_price(v['sl_price'])}",
            f"- 风控说明: {risk_text}",
        ]
    else:
        sizing_block = "\n".join(_format_sizing_table_lines(v["sizing_options"]))
        exec_lines = [
            sizing_block,
            (
                f"- 杠杆: {lev_str} | 硬止损 (STOP_MARKET): {_fmt_price(v['sl_price'])} "
                f"| 参考止盈: {_fmt_price(v['tp_price'])}"
            ),
            f"- 风控边界: {risk_text}",
        ]
    execution_risk = "\n".join(exec_lines)

    return {
        "title": strip_emojis(title),
        "subtitle": strip_emojis(subtitle),
        "bluf": strip_emojis(v["bluf"]),
        "situation": strip_emojis(situation),
        "assessment": strip_emojis(assessment),
        "execution_risk": strip_emojis(execution_risk),
        "decision_required": strip_emojis(decision_required),
    }


def render_plain_brief(signal_or_brief: Any) -> str:
    """Render plain-text 5-section Chinese Pentagon BLUF Decision Brief (strictly zero emoji)."""
    sec = format_pentagon_brief_sections(signal_or_brief)
    text = (
        f"{sec['title']}\n"
        f"{sec['subtitle']}\n\n"
        f"一、核心结论 (BLUF)\n"
        f"{sec['bluf']}\n\n"
        f"二、盘面态势与账户敞口\n"
        f"{sec['situation']}\n\n"
        f"三、模型研判依据\n"
        f"{sec['assessment']}\n\n"
        f"四、四档仓位测算与硬风控\n"
        f"{sec['execution_risk']}\n\n"
        f"五、请下达决策指令\n"
        f"{sec['decision_required']}"
    )
    return strip_emojis(text)


def build_telegram_brief_buttons(signal_or_brief: Any) -> list[list[tuple[str, str]]]:
    """Build 2-row Telegram inline keyboard tuples `(label, callback_data)` (zero emoji)."""
    v = _coerce_brief_view(signal_or_brief)
    sig_id = v["id"]
    if v["kind"] == "exit":
        return [
            [
                ("批准平仓", f"approve_sig__{sig_id}__100"),
                ("驳回保留", f"reject_sig__{sig_id}"),
            ]
        ]
    return [
        [
            ("全仓 100%", f"approve_sig__{sig_id}__100"),
            ("3/4仓 75%", f"approve_sig__{sig_id}__75"),
            ("半仓 50%", f"approve_sig__{sig_id}__50"),
            ("1/4仓 25%", f"approve_sig__{sig_id}__25"),
        ],
        [
            ("驳回放弃", f"reject_sig__{sig_id}"),
        ],
    ]


def _shrink_telegram_brief_html(
    title_s: str,
    meta_s: str,
    bluf_s: str,
    pre_s: str,
    expand_s: str,
    hint_s: str,
) -> str:
    def _assemble(t_s: str, m_s: str, b_s: str, p_s: str, e_s: str, h_s: str) -> str:
        return strip_emojis(
            f"<b>{escape(t_s)}</b>\n"
            f"<code>{escape(m_s)}</code>\n\n"
            f"<b>一、核心结论 (BLUF)</b>\n"
            f"{escape(b_s)}\n\n"
            f"<b>二、盘面态势与四档仓位测算</b>\n"
            f"<pre>{escape(p_s)}</pre>\n"
            f"<blockquote expandable><b>三、模型研判依据与风控详情 (点击展开)</b>\n"
            f"{escape(e_s)}</blockquote>\n\n"
            f"<b>五、请下达决策指令</b>\n"
            f"{escape(h_s)}"
        )

    html_msg = _assemble(title_s, meta_s, bluf_s, pre_s, expand_s, hint_s)
    # Deterministic shrink loop accounts for up to 6x HTML entity expansion (<, >, &, ")
    while len(html_msg) > TELEGRAM_HTML_MAX:
        if len(expand_s) > 40:
            expand_s = _clamp_str(expand_s, max(40, int(len(expand_s) * 0.65)))
        elif len(bluf_s) > 40:
            bluf_s = _clamp_str(bluf_s, max(40, int(len(bluf_s) * 0.65)))
        elif len(pre_s) > 80:
            pre_s = _clamp_str(pre_s, max(80, int(len(pre_s) * 0.65)))
        elif len(title_s) > 40:
            title_s = _clamp_str(title_s, max(40, int(len(title_s) * 0.65)))
        else:
            return _assemble(
                _clamp_str(title_s, 40),
                _clamp_str(meta_s, 40),
                _clamp_str(bluf_s, 20),
                _clamp_str(pre_s, 60),
                _clamp_str(expand_s, 20),
                _clamp_str(hint_s, 40),
            )
        html_msg = _assemble(title_s, meta_s, bluf_s, pre_s, expand_s, hint_s)
    return html_msg


def render_telegram_brief(
    signal_or_brief: Any,
    *,
    mode_label: str = "实盘审批",
) -> tuple[str, list[list[tuple[str, str]]]]:
    """Render Telegram HTML Pentagon BLUF Brief (<= 4000 chars, zero emoji) + inline buttons."""
    v = _coerce_brief_view(signal_or_brief)
    sec = format_pentagon_brief_sections(signal_or_brief)
    conf_str = f"{float(v['confidence']):.2f}" if v["confidence"] is not None else "N/A"
    avail_str = (
        _fmt_usdt(v["available_margin"])
        if v["available_margin"] > 0
        else _fmt_usdt(v["stake_amount"])
    )

    pre_lines = [
        f"现价/周期 : {_fmt_price(v['ref_price'])} ({v['timeframe']})",
        f"杠杆/止损 : {v['leverage']:.1f}x / {_fmt_price(v['sl_price'])}",
        f"参考止盈  : {_fmt_price(v['tp_price'])}",
        f"Qwen置信度: {conf_str} | 可用: {avail_str}",
    ]
    if v["kind"] == "entry" and v["sizing_options"]:
        pre_lines.extend(["-" * 36, "档位       保证金(U) 名义(U) 状态"])
        for opt in v["sizing_options"]:
            short_lbl = str(opt.get("label", "-")).replace(" (", " ").replace(")", "")
            stake = float(opt.get("stake_amount") or 0.0)
            notional = float(opt.get("notional") or 0.0)
            st = "可执行" if opt.get("meets_min_notional", True) else "不足额"
            pre_lines.append(f"{short_lbl:<9} {stake:>7.2f} {notional:>7.2f} {st}")
    elif v["kind"] == "exit":
        pre_lines.append(f"目标持仓  : #{v['trade_id'] or '-'} ({v['side_zh']})")
        pre_lines.append(f"持仓保证金: {_fmt_usdt(v['stake_amount'])}")

    detail_lines = (
        [f"{m.label}: {m.value}" if m.label else m.value for m in v["situation_metrics"]]
        if v["situation_metrics"]
        else [f"技术指标: {v['ta_summary']}", f"账户态势: {v['account_summary']}"]
    )
    detail_lines.append(
        f"研判要点: {'; '.join(v['assessment_points'])}"
        if v["assessment_points"]
        else f"模型研判: {v['reasoning']}"
    )
    detail_lines.append(f"Trace ID: {v['trace_id']} | 标签: {v['entry_tag']}")
    risk_text = " | ".join(v["risk_warnings"]) if v["risk_warnings"] else v["risk_note"]
    detail_lines.append(f"风控边界: {risk_text}")

    meta = f"{mode_label} | TTL {v['ttl_total']}s (截止 {v['expires_str']}) | 待审批"
    action_hint = (
        "点击下方按钮选择四档仓位执行, 或点击 [驳回放弃]。"
        if v["kind"] == "entry"
        else "点击下方 [批准平仓] 立即平仓, 或 [驳回保留] 维持持仓。"
    )
    html_msg = _shrink_telegram_brief_html(
        _clamp_str(sec["title"], 180),
        _clamp_str(meta, 120),
        _clamp_str(sec["bluf"], 500),
        _clamp_str("\n".join(pre_lines), 1000),
        "\n".join(detail_lines),
        _clamp_str(action_hint, 160),
    )
    return html_msg, build_telegram_brief_buttons(signal_or_brief)


def render_telegram_pentagon_event(
    *,
    title: str,
    bluf: str,
    fields: list[tuple[str, Any]] | dict[str, Any],
    action: str = "",
    category_label: str = "实盘运行简报",
) -> str:
    """Render HTML-escaped Chinese Pentagon event for Telegram (<= 4000 chars, zero emoji)."""
    now_str = datetime.now(UTC).strftime("%H:%M:%S UTC")
    items = list(fields.items()) if isinstance(fields, dict) else list(fields)
    data_lines = [
        f"- {strip_emojis(str(k))}: {strip_emojis(str(val))}"
        for k, val in items
        if val is not None and str(val) != ""
    ]
    title_s = _clamp_str(title, 180)
    meta_s = _clamp_str(f"{category_label} | {now_str}", 120)
    bluf_s = _clamp_str(bluf, 600)
    body_s = "\n".join(data_lines)
    action_s = _clamp_str(action, 240) if action else ""

    def _assemble(t_s: str, b_s: str, d_s: str, a_s: str) -> str:
        parts = [
            f"<b>{escape(t_s)}</b>",
            f"<code>{escape(meta_s)}</code>",
            "",
            "<b>一、核心结论 (BLUF)</b>",
            escape(b_s),
        ]
        if d_s:
            parts.extend(["", "<b>二、关键数据</b>", f"<pre>{escape(d_s)}</pre>"])
        if a_s:
            parts.extend(["", "<b>三、后续动作</b>", escape(a_s)])
        return strip_emojis("\n".join(parts))

    html_msg = _assemble(title_s, bluf_s, body_s, action_s)
    while len(html_msg) > TELEGRAM_HTML_MAX:
        if len(body_s) > 40:
            body_s = _clamp_str(body_s, max(40, int(len(body_s) * 0.65)))
        elif len(bluf_s) > 40:
            bluf_s = _clamp_str(bluf_s, max(40, int(len(bluf_s) * 0.65)))
        elif len(title_s) > 40:
            title_s = _clamp_str(title_s, max(40, int(len(title_s) * 0.65)))
        else:
            body_s = _clamp_str(body_s, 20)
            bluf_s = _clamp_str(bluf_s, 20)
            html_msg = _assemble(title_s, bluf_s, body_s, "")
            break
        html_msg = _assemble(title_s, bluf_s, body_s, action_s)
    return html_msg


def _embed_char_length(embed: dict[str, Any]) -> int:
    total = len(str(embed.get("title", ""))) + len(str(embed.get("description", "")))
    author = embed.get("author")
    if isinstance(author, dict):
        total += len(str(author.get("name", "")))
    footer = embed.get("footer")
    if isinstance(footer, dict):
        total += len(str(footer.get("text", "")))
    for f in embed.get("fields", []):
        total += len(str(f.get("name", ""))) + len(str(f.get("value", "")))
    return total


def _enforce_discord_embed_limits(embed: dict[str, Any]) -> dict[str, Any]:
    """Clamp all Discord embed text fields (<= 1024/field, <= 5800 total, zero emoji)."""
    if isinstance(embed.get("author"), dict) and "name" in embed["author"]:
        embed["author"]["name"] = _clamp_str(str(embed["author"]["name"]), DISCORD_TITLE_MAX)
    if "title" in embed:
        embed["title"] = _clamp_str(str(embed["title"]), DISCORD_TITLE_MAX)
    if "description" in embed:
        embed["description"] = _clamp_str(str(embed["description"]), DISCORD_DESC_MAX)
    if isinstance(embed.get("footer"), dict) and "text" in embed["footer"]:
        embed["footer"]["text"] = _clamp_str(str(embed["footer"]["text"]), DISCORD_DESC_MAX)

    clamped_fields: list[dict[str, Any]] = []
    for f in embed.get("fields", [])[:25]:
        clamped_fields.append(
            {
                "name": _clamp_str(str(f.get("name", "-")), DISCORD_TITLE_MAX),
                "value": _clamp_str(str(f.get("value", "-")) or "-", DISCORD_FIELD_MAX),
                "inline": bool(f.get("inline", False)),
            }
        )
    embed["fields"] = clamped_fields

    # Enforce total embed char ceiling <= 5800 by proportionally trimming largest non-inline fields
    while _embed_char_length(embed) > DISCORD_TOTAL_EMBED_MAX:
        excess = _embed_char_length(embed) - DISCORD_TOTAL_EMBED_MAX
        if not embed["fields"]:
            embed["description"] = _clamp_str(
                embed.get("description", ""),
                max(120, len(embed.get("description", "")) - excess - 16),
            )
            break
        longest_idx = max(
            range(len(embed["fields"])),
            key=lambda idx: len(embed["fields"][idx]["value"]),
        )
        cur_val = embed["fields"][longest_idx]["value"]
        if len(cur_val) <= 80:
            embed["description"] = _clamp_str(
                embed.get("description", ""),
                max(120, len(embed.get("description", "")) - excess - 16),
            )
            break
        new_limit = max(80, len(cur_val) - excess - 16)
        embed["fields"][longest_idx]["value"] = _clamp_str(cur_val, new_limit)

    return embed


def render_discord_brief_embed(signal_or_brief: Any) -> dict[str, Any]:
    """Render Discord Embed 2.0 Pentagon Decision Brief card (all Chinese headings, zero emoji)."""
    v = _coerce_brief_view(signal_or_brief)
    sec = format_pentagon_brief_sections(signal_or_brief)

    if v["kind"] == "exit":
        color = PENTAGON_COLOR_EXIT
    elif v["side_lower"] == "short":
        color = PENTAGON_COLOR_SHORT
    else:
        color = PENTAGON_COLOR_LONG

    conf_str = f"{float(v['confidence']):.2f}" if v["confidence"] is not None else "N/A"
    kpi_price = f"{_fmt_price(v['ref_price'])} / {v['timeframe']}"
    kpi_risk = f"{v['leverage']:.1f}x / {_fmt_price(v['sl_price'])} (STOP_MARKET)"
    kpi_qwen = f"{conf_str} / {v['trace_id']}"
    risk_text = " | ".join(v["risk_warnings"]) if v["risk_warnings"] else v["risk_note"]

    if v["kind"] == "entry":
        sizing_table = "\n".join(_format_sizing_table_lines(v["sizing_options"]))
        sizing_field_val = (
            f"```text\n{sizing_table}\n```\n"
            f"硬止损 (STOP_MARKET): {_fmt_price(v['sl_price'])} | "
            f"参考止盈: {_fmt_price(v['tp_price'])}\n"
            f"风控边界: {risk_text}"
        )
        decision_val = (
            f"- Telegram 一键按钮: [全仓 100%] [3/4仓 75%] [半仓 50%] [1/4仓 25%] / [驳回放弃]\n"
            f"- 命令行审批: `/approve {v['id']} 100%|3/4|1/2|1/4` 或 `/reject {v['id']}`\n"
            f"- Web 控制台: 进入主控台或交易页人工审批队列确认下单"
        )
    else:
        sizing_field_val = (
            f"目标持仓: #{v['trade_id'] or '-'} ({v['side_zh']})\n"
            f"持仓保证金: {_fmt_usdt(v['stake_amount'])} | 名义价值: {_fmt_usdt(v['notional'])}\n"
            f"风控边界: {risk_text}"
        )
        decision_val = (
            f"- Telegram 一键按钮: [批准平仓] / [驳回保留]\n"
            f"- 命令行审批: `/approve {v['id']}` 或 `/reject {v['id']}`\n"
            f"- Web 控制台: 进入人工审批队列确认平仓"
        )

    embed = _enforce_discord_embed_limits(
        {
            "author": {"name": f"决策简报 | 实盘人工审批 | {v['pair']}"},
            "title": sec["title"],
            "description": f"**一、核心结论 (BLUF)**\n{sec['bluf']}",
            "color": color,
            "fields": [
                {"name": "现价 / 周期", "value": kpi_price, "inline": True},
                {"name": "杠杆 / 硬止损", "value": kpi_risk, "inline": True},
                {"name": "Qwen 置信度 / Trace ID", "value": kpi_qwen, "inline": True},
                {"name": "二、盘面态势与账户敞口", "value": sec["situation"], "inline": False},
                {"name": "三、模型研判依据", "value": sec["assessment"], "inline": False},
                {"name": "四、四档仓位测算与硬风控", "value": sizing_field_val, "inline": False},
                {"name": "五、请下达决策指令", "value": decision_val, "inline": False},
            ],
            "footer": {"text": f"TTL {v['ttl_total']}s | 禁止自动下单, 超时自动作废"},
            "timestamp": v["created_iso"],
        }
    )
    return {"embeds": [embed]}


def format_discord_pentagon_event_embed(
    *,
    category: Literal["system", "alert", "entry", "exit_profit", "exit_loss"],
    title: str,
    bluf: str,
    fields: list[tuple[str, Any]] | dict[str, Any],
    pair: str = "",
    action: str = "",
    footer_text: str = "实盘运行简报 | 零 Emoji 规范",
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Render Discord Embed 2.0 for standard operational/alert events in Chinese Pentagon style."""
    color_map = {
        "system": PENTAGON_COLOR_SYSTEM,
        "alert": PENTAGON_COLOR_ALERT,
        "entry": PENTAGON_COLOR_LONG,
        "exit_profit": PENTAGON_COLOR_LONG,
        "exit_loss": PENTAGON_COLOR_SHORT,
    }
    author_prefix = "风控告警简报" if category == "alert" else "实盘运行简报"
    author_name = f"{author_prefix} | {pair}" if pair else author_prefix

    items = list(fields.items()) if isinstance(fields, dict) else list(fields)
    data_lines = [
        f"- {strip_emojis(str(k))}: {strip_emojis(str(val))}"
        for k, val in items
        if val is not None and str(val) != ""
    ]
    embed_fields: list[dict[str, Any]] = []
    if data_lines:
        embed_fields.append(
            {"name": "二、关键数据", "value": "\n".join(data_lines), "inline": False}
        )
    if action:
        embed_fields.append({"name": "三、后续动作", "value": action, "inline": False})

    embed = _enforce_discord_embed_limits(
        {
            "author": {"name": author_name},
            "title": title,
            "description": f"**一、核心结论 (BLUF)**\n{bluf}",
            "color": color_map.get(category, PENTAGON_COLOR_SYSTEM),
            "fields": embed_fields,
            "footer": {"text": footer_text},
            "timestamp": timestamp or datetime.now(UTC).isoformat(),
        }
    )
    return {"embeds": [embed]}


def format_pentagon_notification(
    title: str,
    bluf: str,
    fields: dict[str, Any] | list[tuple[str, Any]],
    risk: str = "",
    action: str = "",
) -> str:
    """Render a Chinese Pentagon operational status or execution report (strictly zero emoji)."""
    now_str = datetime.now(UTC).strftime("%H:%M:%S UTC")
    items = list(fields.items()) if isinstance(fields, dict) else list(fields)
    detail_lines = [f"- {k}: {v}" for k, v in items if v is not None and str(v) != ""]
    parts = [
        f"[实盘通报] {title}",
        f"分类: 系统通报 | 时间: {now_str}",
        "",
        "一、核心结论 (BLUF)",
        bluf,
    ]
    if detail_lines:
        parts.extend(["", "二、关键数据", *detail_lines])
    if risk:
        parts.extend(["", "三、风控边界", risk])
    if action:
        heading = "四、后续动作" if risk else "三、后续动作"
        parts.extend(["", heading, action])
    return strip_emojis("\n".join(parts))


# Clean aliases matching both protocol naming and earlier callers
format_pentagon_brief = render_plain_brief
format_discord_pentagon_embed = render_discord_brief_embed


def format_telegram_pentagon_brief(
    signal_or_brief: Any,
    *,
    mode_label: str = "实盘审批",
) -> str:
    """Convenience wrapper returning only the rendered Telegram HTML string."""
    html_text, _ = render_telegram_brief(signal_or_brief, mode_label=mode_label)
    return html_text
