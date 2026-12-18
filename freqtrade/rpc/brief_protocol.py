"""Strategy-agnostic Trading Decision Brief Protocol & Channel Renderers.

Designed from first principles of information theory and perpetual-futures decision-making:
- Maximum signal-to-noise ratio: every field reduces decision uncertainty; zero meta-jargon,
  zero duplicated numbers, zero boilerplate disclaimers.
- Full local wall-clock timestamps (`YYYY-MM-DD HH:MM:SS`) everywhere.
- Clear Chinese (with optional bilingual English trading terms) across all pushed messages.
- First-class Stop-Loss & Retreat Plan (`RetreatPlan`) with exact hard-stop price, 1R breakeven
  trigger, R:R ratio, indicator-based invalidation retreat, and per-tier max USDT loss.
- Alignment-proof rendering on mobile & desktop for both Discord (Embed + native interactive
  ActionRow Buttons) and Telegram (clean HTML + 2x2 mobile-safe inline buttons), plus
  East-Asian display-width (`wcwidth`) alignment for plain-text logs.
"""

from __future__ import annotations

import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from html import escape
from typing import Any, Literal

from wcwidth import wcswidth


# Unicode emoji / pictograph matcher enforced by default (zero-emoji policy).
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

# Semantic Discord Embed left color bar palette
COLOR_LONG = 0x16A34A  # Emerald green
COLOR_SHORT = 0xDC2626  # Crimson red
COLOR_EXIT = 0xD97706  # Amber
COLOR_ALERT = 0xEF4444  # Alert red
COLOR_SYSTEM = 0x2563EB  # Royal blue
COLOR_SETTLED_OK = 0x0D9488  # Teal (executed)
COLOR_SETTLED_MUTED = 0x64748B  # Slate (rejected / expired)

# Backward-compatible constant aliases
PENTAGON_COLOR_LONG = COLOR_LONG
PENTAGON_COLOR_SHORT = COLOR_SHORT
PENTAGON_COLOR_EXIT = COLOR_EXIT
PENTAGON_COLOR_ALERT = COLOR_ALERT
PENTAGON_COLOR_SYSTEM = COLOR_SYSTEM


class NotificationEnvMode(StrEnum):
    """Explicit 3-state execution environment tag for all outbound notifications."""

    TEST = "测试模式"
    DRY_RUN = "模拟盘模式"
    LIVE = "实战模式"


def resolve_disable_emoji(config: Mapping[str, Any] | None = None) -> bool:
    """Single control point resolving notification emoji suppression (defaults to True)."""
    if not isinstance(config, Mapping):
        return True
    if "disable_emoji" in config:
        return bool(config["disable_emoji"])
    for ch in ("discord", "telegram"):
        ch_cfg = config.get(ch)
        if isinstance(ch_cfg, Mapping) and "disable_emoji" in ch_cfg:
            return bool(ch_cfg["disable_emoji"])
    return True


def resolve_notification_env_mode(
    config: Mapping[str, Any] | None = None,
) -> NotificationEnvMode:
    """Single Control Point resolving outbound notification environment mode.

    Fail-safe priority for capital protection:
    1. Test runner context (`PYTEST_CURRENT_TEST` or `FREQTRADE_TEST_NOTIFICATION=1`) -> TEST
    2. Explicit live config (`config.get("dry_run") is False`) -> LIVE
    3. Dry-run or unspecified config -> DRY_RUN
    """
    if os.environ.get("PYTEST_CURRENT_TEST") or (
        os.environ.get("FREQTRADE_TEST_NOTIFICATION", "").strip().lower() in ("1", "true", "yes")
    ):
        return NotificationEnvMode.TEST
    if isinstance(config, Mapping) and config.get("dry_run") is False:
        return NotificationEnvMode.LIVE
    return NotificationEnvMode.DRY_RUN


def format_notification_env_tag(mode: NotificationEnvMode) -> str:
    return f"[{mode.value}]"


def prefix_notification_env_tag(text: str, mode: NotificationEnvMode) -> str:
    """Idempotently prepend `[测试模式]` / `[模拟盘模式]` / `[实战模式]` to notification text."""
    tag = format_notification_env_tag(mode)
    raw = str(text or "").strip()
    if not raw:
        return tag
    if raw.startswith(tag):
        return raw
    return f"{tag} {raw}"


def resolve_alert_action_text(mode: NotificationEnvMode) -> str:
    if mode is NotificationEnvMode.LIVE:
        return "请立即核查实战模式风险敞口与风控日志。"
    if mode is NotificationEnvMode.TEST:
        return "测试模式告警, 请核查测试日志。"
    return "请核查模拟盘模式风控日志。"


def _resolve_optional_brief_env_mode(
    env_mode: NotificationEnvMode | None,
) -> NotificationEnvMode | None:
    if env_mode is not None:
        return env_mode
    if os.environ.get("PYTEST_CURRENT_TEST") or (
        os.environ.get("FREQTRADE_TEST_NOTIFICATION", "").strip().lower() in ("1", "true", "yes")
    ):
        return NotificationEnvMode.TEST
    return None

# Discord Component constants (API v10)
DISCORD_COMPONENT_ACTION_ROW = 1
DISCORD_COMPONENT_BUTTON = 2
DISCORD_BUTTON_PRIMARY = 1
DISCORD_BUTTON_SECONDARY = 2
DISCORD_BUTTON_SUCCESS = 3
DISCORD_BUTTON_DANGER = 4

# Platform length limits
DISCORD_FIELD_MAX = 1024
DISCORD_TITLE_MAX = 256
DISCORD_DESC_MAX = 2048
DISCORD_TOTAL_EMBED_MAX = 5800
TELEGRAM_HTML_MAX = 4000

DEFAULT_TRADABLE_SAFETY_RATIO = 0.95
DEFAULT_BRIEF_TTL_SECS = 300
DEFAULT_STOPLOSS_MARGIN_RATIO = 0.03

POSITION_TIERS: tuple[tuple[str, float], ...] = (
    ("全仓 100%", 1.0),
    ("3/4 仓", 0.75),
    ("半仓 50%", 0.5),
    ("1/4 仓", 0.25),
)
VALID_POSITION_FRACTIONS: frozenset[float] = frozenset({1.0, 0.75, 0.5, 0.25})

# Bilingual Chinese + English trading term glossary for pushed notifications
_TERM_GLOSSARY: dict[str, str] = {
    "long": "做多 (Long)",
    "short": "做空 (Short)",
    "entry": "建仓委托 (entry)",
    "entry_fill": "建仓成交 (entry_fill)",
    "entry_cancel": "建仓撤单 (entry_cancel)",
    "exit": "平仓委托 (exit)",
    "exit_fill": "平仓成交 (exit_fill)",
    "exit_cancel": "平仓撤单 (exit_cancel)",
    "roi": "目标止盈 (roi)",
    "stop_loss": "硬止损 (stop_loss)",
    "stoploss_on_exchange": "交易所硬止损 (stoploss_on_exchange)",
    "trailing_stop_loss": "追踪止损 (trailing_stop_loss)",
    "force_exit": "人工强平 (force_exit)",
    "emergency_exit": "紧急平仓 (emergency_exit)",
    "exit_signal": "策略平仓信号 (exit_signal)",
    "liquidation": "强平 (liquidation)",
    "llm_risk_exit": "Qwen 风控平仓 (llm_risk_exit)",
    "auto_exit": "策略自动平仓 (auto_exit)",
    "ta_ema_momentum_long": "均线多头动量 (ta_ema_momentum_long)",
    "ta_ema_momentum_short": "均线空头动量 (ta_ema_momentum_short)",
    "ta_ema_cross_exit_long": "均线死叉平多 (ta_ema_cross_exit_long)",
    "ta_ema_cross_exit_short": "均线金叉平空 (ta_ema_cross_exit_short)",
    "running": "运行中 (running)",
    "stopped": "已停止 (stopped)",
    "paused": "已暂停 (paused)",
}


def translate_trading_term(raw: Any) -> str:
    """Translate common English Freqtrade tags/reasons into clear Chinese (with English term)."""
    text = str(raw or "").strip()
    if not text:
        return "-"
    lower = text.lower()
    if lower in _TERM_GLOSSARY:
        return _TERM_GLOSSARY[lower]
    if lower.startswith("approved:"):
        return f"人工批准 ({text})"
    if lower.startswith("approved_exit:"):
        return f"人工批准平仓 ({text})"
    if lower.startswith("strategy_signal:"):
        inner = text.split(":", 1)[1]
        return f"策略信号: {translate_trading_term(inner)}"
    return text


def contains_emoji(text: str) -> bool:
    """Return True if `text` contains any Unicode emoji, pictograph, or variation selector."""
    if not text:
        return False
    return _EMOJI_RE.search(text) is not None


def strip_emojis(text: str) -> str:
    """Strip Unicode emojis, pictographs, and variation selectors, tidying affected lines."""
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


def format_local_datetime(dt: datetime | str | None = None) -> str:
    """Format a datetime into full local wall-clock `YYYY-MM-DD HH:MM:SS`."""
    if dt is None:
        return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(dt, str):
        raw = dt.strip()
        if not raw:
            return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            return raw
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    target = dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    return target.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _display_width(text: str) -> int:
    w = wcswidth(text)
    return w if w >= 0 else len(text)


def pad_display_width(text: str, width: int, align: Literal["left", "right"] = "left") -> str:
    """Pad string using East-Asian terminal display width (`wcwidth`) so CJK columns align."""
    cur = _display_width(text)
    pad = max(0, width - cur)
    if align == "right":
        return (" " * pad) + text
    return text + (" " * pad)


def _round_price(value: float) -> float:
    """Round price with magnitude-aware precision so sub-penny tokens never round to 0.0."""
    av = abs(value)
    if av >= 1000:
        return round(value, 2)
    if av >= 1:
        return round(value, 4)
    if av >= 0.01:
        return round(value, 6)
    return round(value, 8)


def _fmt_price(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return "-"
    av = abs(value)
    if av >= 1000:
        return f"{value:.2f}"
    if av >= 1:
        return f"{value:.4f}"
    if av >= 0.01:
        return f"{value:.6f}"
    return f"{value:.8f}"


def _fmt_usdt(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return "-"
    return f"{value:.2f} USDT"


def ceil_usdt(value: float) -> float:
    """Round a positive USDT figure UP to 2 decimal places so stake*leverage >= min_notional."""
    if not math.isfinite(value) or value <= 0:
        return 0.0
    return math.ceil(value * 100.0 - 1e-9) / 100.0


def _fmt_compact_usdt_threshold(value: float) -> str:
    if not math.isfinite(value) or value <= 0:
        return "0"
    rounded = round(value, 2)
    if abs(rounded - round(rounded)) < 1e-6:
        return f"{rounded:.0f}"
    return f"{rounded:.2f}"


def _fmt_signed_pct(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return ""
    sign = "+" if value >= 0 else ""
    return f"{sign}{value * 100:.2f}%"


def _clamp_str(value: str, limit: int, *, disable_emoji: bool = True) -> str:
    cleaned = strip_emojis(value) if disable_emoji else value
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(limit - 1, 0)] + "…"


def _calc_stop_margin_loss_ratio(
    ref_price: float | None,
    stoploss_price: float | None,
    leverage: float,
    side: str,
) -> float | None:
    """Return estimated margin loss fraction (0..1) at SL, or None when SL is absent/invalid."""
    eff_lev = max(1.0, float(leverage or 1.0))
    if (
        ref_price is not None
        and stoploss_price is not None
        and math.isfinite(ref_price)
        and math.isfinite(stoploss_price)
        and ref_price > 0
        and stoploss_price > 0
    ):
        move = (
            (stoploss_price - ref_price) / ref_price
            if side.lower() == "short"
            else (ref_price - stoploss_price) / ref_price
        )
        if move > 0:
            return min(1.0, move * eff_lev)
    return None


def compute_sizing_options(
    available_margin: float,
    leverage: float,
    *,
    min_notional: float = 0.0,
    tradable_ratio: float = DEFAULT_TRADABLE_SAFETY_RATIO,
    stop_loss_margin_ratio: float | None = None,
) -> list[dict[str, Any]]:
    """Compute the 4-tier position sizing ladder with safety cushion, min-notional & max loss."""
    eff_ratio = min(DEFAULT_TRADABLE_SAFETY_RATIO, max(0.1, float(tradable_ratio)))
    eff_margin = max(0.0, float(available_margin or 0.0)) * eff_ratio
    eff_lev = max(1.0, float(leverage or 1.0))
    min_cost = max(0.0, float(min_notional or 0.0))
    sl_ratio = (
        min(1.0, max(0.0, float(stop_loss_margin_ratio)))
        if stop_loss_margin_ratio is not None and math.isfinite(stop_loss_margin_ratio)
        else None
    )

    options: list[dict[str, Any]] = []
    for label, fraction in POSITION_TIERS:
        stake = round(eff_margin * fraction, 2)
        notional = round(stake * eff_lev, 2)
        max_loss = round(stake * sl_ratio, 2) if sl_ratio is not None else None
        meets = (notional >= min_cost) if min_cost > 0 else (stake > 0)
        options.append(
            {
                "label": label,
                "fraction": fraction,
                "stake_amount": stake,
                "notional": notional,
                "max_loss_usdt": max_loss,
                "min_notional": round(min_cost, 2),
                "meets_min_notional": bool(meets),
            }
        )
    return options


def compute_min_executable_option(
    sizing_options: list[dict[str, Any]],
    leverage: float,
    *,
    min_notional: float = 0.0,
    stop_loss_margin_ratio: float | None = None,
    available_margin: float | None = None,
    tradable_ratio: float = DEFAULT_TRADABLE_SAFETY_RATIO,
) -> dict[str, Any] | None:
    """Return an explicit minimum-executable floor option when some tiers fall below min_notional.

    Returns None when:
    - `min_notional <= 0` or `sizing_options` is empty,
    - all standard tiers already meet `min_notional` (no extra button needed), or
    - tradable margin cannot even cover `min_notional` at `leverage`.
    """
    min_cost = max(0.0, float(min_notional or 0.0))
    if min_cost <= 0 or not sizing_options:
        return None
    if all(bool(opt.get("meets_min_notional", True)) for opt in sizing_options):
        return None

    eff_lev = max(1.0, float(leverage or 1.0))
    max_tradable = max(
        (float(opt.get("stake_amount") or 0.0) for opt in sizing_options),
        default=0.0,
    )
    if max_tradable <= 0 and available_margin is not None and available_margin > 0:
        eff_ratio = min(DEFAULT_TRADABLE_SAFETY_RATIO, max(0.1, float(tradable_ratio)))
        max_tradable = round(float(available_margin) * eff_ratio, 2)
    if max_tradable <= 0:
        return None

    min_stake = ceil_usdt(min_cost / eff_lev)
    if min_stake <= 0 or min_stake > max_tradable + 1e-9:
        return None
    if min_stake > max_tradable:
        min_stake = round(max_tradable, 2)

    min_notional_actual = round(min_stake * eff_lev, 2)
    if min_notional_actual + 1e-9 < min_cost:
        return None

    sl_ratio = (
        min(1.0, max(0.0, float(stop_loss_margin_ratio)))
        if stop_loss_margin_ratio is not None and math.isfinite(stop_loss_margin_ratio)
        else None
    )
    max_loss = round(min_stake * sl_ratio, 2) if sl_ratio is not None else None
    return {
        "label": "最小可下",
        "fraction": round(min(1.0, min_stake / max_tradable), 4),
        "stake_amount": min_stake,
        "notional": min_notional_actual,
        "max_loss_usdt": max_loss,
        "min_notional": round(min_cost, 2),
        "meets_min_notional": True,
        "is_min_floor": True,
    }


def _min_option_from_view(v: dict[str, Any]) -> dict[str, Any] | None:
    if v.get("kind") != "entry":
        return None
    sizing = v.get("sizing_options") or []
    min_n = float(v.get("min_notional") or 0.0)
    if min_n <= 0 and sizing:
        min_n = max((float(opt.get("min_notional") or 0.0) for opt in sizing), default=0.0)
    if min_n <= 0:
        return None
    retreat: RetreatPlan | None = v.get("retreat_plan")
    sl_ratio = (
        retreat.max_margin_loss_pct
        if retreat is not None and retreat.max_margin_loss_pct is not None
        else _calc_stop_margin_loss_ratio(
            v.get("ref_price", 0.0),
            v.get("sl_price"),
            v.get("leverage", 1.0),
            v.get("side_lower", "long"),
        )
    )
    return compute_min_executable_option(
        sizing,
        float(v.get("leverage") or 1.0),
        min_notional=min_n,
        stop_loss_margin_ratio=sl_ratio,
        available_margin=float(v.get("available_margin") or 0.0),
    )


@dataclass(frozen=True)
class BriefMetric:
    """Single pluggable strategy metric item (market, indicator, or account)."""

    label: str
    value: str
    group: Literal["market", "indicator", "account"] = "indicator"

    def to_dict(self) -> dict[str, str]:
        return {
            "label": str(self.label),
            "value": str(self.value),
            "group": self.group,
        }


@dataclass(frozen=True)
class RetreatPlan:
    """First-class Stop-Loss & Fallback/Retreat strategy attached to every trading signal."""

    hard_stop: str
    invalidation_exit: str
    profit_protection: str
    time_and_fallback: str
    stop_distance_pct: float | None = None
    tp_distance_pct: float | None = None
    max_margin_loss_pct: float | None = None
    breakeven_price: float | None = None
    risk_reward_ratio: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "hard_stop": self.hard_stop,
            "invalidation_exit": self.invalidation_exit,
            "profit_protection": self.profit_protection,
            "time_and_fallback": self.time_and_fallback,
            "stop_distance_pct": self.stop_distance_pct,
            "tp_distance_pct": self.tp_distance_pct,
            "max_margin_loss_pct": self.max_margin_loss_pct,
            "breakeven_price": self.breakeven_price,
            "risk_reward_ratio": self.risk_reward_ratio,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RetreatPlan:
        def _opt_float(key: str) -> float | None:
            return float(data[key]) if data.get(key) is not None else None

        return cls(
            hard_stop=str(data.get("hard_stop") or ""),
            invalidation_exit=str(data.get("invalidation_exit") or ""),
            profit_protection=str(data.get("profit_protection") or ""),
            time_and_fallback=str(data.get("time_and_fallback") or ""),
            stop_distance_pct=_opt_float("stop_distance_pct"),
            tp_distance_pct=_opt_float("tp_distance_pct"),
            max_margin_loss_pct=_opt_float("max_margin_loss_pct"),
            breakeven_price=_opt_float("breakeven_price"),
            risk_reward_ratio=_opt_float("risk_reward_ratio"),
        )


def _compute_retreat_math(
    *,
    kind: Literal["entry", "exit", "cancel"],
    is_short: bool,
    ref_price: float | None,
    stoploss_price: float | None,
    take_profit_price: float | None,
    leverage: float,
) -> tuple[float | None, float | None, float | None, float | None, float | None]:
    """Compute `(stop_dist, tp_dist, margin_loss, breakeven_price, risk_reward_ratio)`."""
    if ref_price is None or not math.isfinite(ref_price) or ref_price <= 0:
        return None, None, None, None, None

    eff_lev = max(1.0, float(leverage or 1.0))
    stop_dist: float | None = None
    tp_dist: float | None = None
    margin_loss: float | None = None
    be_price: float | None = None
    rr_ratio: float | None = None

    has_sl = (
        stoploss_price is not None
        and math.isfinite(stoploss_price)
        and stoploss_price > 0
        and ((stoploss_price > ref_price) if is_short else (stoploss_price < ref_price))
    )
    has_tp = (
        take_profit_price is not None
        and math.isfinite(take_profit_price)
        and take_profit_price > 0
        and ((take_profit_price < ref_price) if is_short else (take_profit_price > ref_price))
    )

    if has_sl and stoploss_price is not None:
        stop_dist = (stoploss_price - ref_price) / ref_price
        margin_loss = min(1.0, abs(stop_dist) * eff_lev)
        if kind == "entry":
            step = abs(stoploss_price - ref_price)
            be_raw = (ref_price - step) if is_short else (ref_price + step)
            if be_raw > 0:
                be_price = _round_price(be_raw)

    if has_tp and take_profit_price is not None:
        tp_dist = (take_profit_price - ref_price) / ref_price
        if has_sl and stoploss_price is not None and abs(stoploss_price - ref_price) > 0:
            rr_ratio = round(
                abs(take_profit_price - ref_price) / abs(stoploss_price - ref_price), 2
            )

    return stop_dist, tp_dist, margin_loss, be_price, rr_ratio


def build_default_retreat_plan(
    *,
    kind: Literal["entry", "exit", "cancel"],
    side: str,
    ref_price: float | None,
    stoploss_price: float | None,
    take_profit_price: float | None,
    leverage: float,
    timeframe: str,
    expires_at: datetime | str | None,
    invalidation_exit: str = "",
    profit_protection: str = "",
    time_and_fallback: str = "",
) -> RetreatPlan:
    """Synthesize quantitative Stop-Loss & Retreat Plan from prices, leverage, and timeframe."""
    is_short = side.lower() == "short"
    exp_str = format_local_datetime(expires_at)
    stop_dist, tp_dist, margin_loss, be_price, rr_ratio = _compute_retreat_math(
        kind=kind,
        is_short=is_short,
        ref_price=ref_price,
        stoploss_price=stoploss_price,
        take_profit_price=take_profit_price,
        leverage=leverage,
    )
    has_positive_sl = (
        stoploss_price is not None and math.isfinite(stoploss_price) and stoploss_price > 0
    )

    if kind == "exit":
        hard_stop = (
            f"保留持仓则交易所硬止损 (STOP_MARKET) {_fmt_price(stoploss_price)} 继续兜底"
            if has_positive_sl
            else "保留持仓请立即核对交易所止损单状态"
        )
        return RetreatPlan(
            hard_stop=hard_stop,
            invalidation_exit=(
                invalidation_exit or "若价格继续反向突破关键均线或波动放大, 建议直接市价撤退"
            ),
            profit_protection=(
                profit_protection or "平仓后资金自动回到可用保证金, 避免利润回吐"
            ),
            time_and_fallback=(
                time_and_fallback or f"信号有效至 {exp_str}, 超时未确认默认维持原持仓"
            ),
            stop_distance_pct=stop_dist,
            tp_distance_pct=tp_dist,
            max_margin_loss_pct=margin_loss,
            breakeven_price=None,
            risk_reward_ratio=rr_ratio,
        )

    sl_pct_txt = f" ({_fmt_signed_pct(stop_dist)})" if stop_dist is not None else ""
    loss_pct_txt = f", 最大亏 -{margin_loss * 100:.1f}% 保证金" if margin_loss is not None else ""
    hard_stop = (
        f"标记价 {_fmt_price(stoploss_price)}{sl_pct_txt} 触发交易所硬止损 "
        f"(STOP_MARKET){loss_pct_txt}"
        if has_positive_sl
        else "未设置硬止损价, 下单前请务必先确认止损位"
    )

    if not invalidation_exit:
        tf_lbl = timeframe or "当前周期"
        invalidation_exit = (
            f"{tf_lbl} 收盘重新站回均线上方或 RSI 突破 55, 空头失效即不等止损提前平仓"
            if is_short
            else f"{tf_lbl} 收盘跌破均线支撑或 RSI 跌破 45, 多头失效即不等止损提前平仓"
        )

    if not profit_protection:
        parts: list[str] = []
        if be_price is not None and ref_price is not None:
            parts.append(
                f"浮盈至 1R ({_fmt_price(be_price)}) 止损移至保本价 {_fmt_price(ref_price)}"
            )
        if take_profit_price is not None:
            tp_pct = f" ({_fmt_signed_pct(tp_dist)})" if tp_dist is not None else ""
            parts.append(f"达目标价 {_fmt_price(take_profit_price)}{tp_pct} 分批或全部止盈")
        profit_protection = "; ".join(parts) if parts else "浮盈达 1R 后移至保本, 达目标分批止盈"

    if not time_and_fallback:
        time_and_fallback = (
            f"建仓后 3 小时无趋势延续或模型反转时主动减仓撤退; 本信号 {exp_str} 自动过期"
        )

    return RetreatPlan(
        hard_stop=hard_stop,
        invalidation_exit=invalidation_exit,
        profit_protection=profit_protection,
        time_and_fallback=time_and_fallback,
        stop_distance_pct=stop_dist,
        tp_distance_pct=tp_dist,
        max_margin_loss_pct=margin_loss,
        breakeven_price=be_price,
        risk_reward_ratio=rr_ratio,
    )


@dataclass
class DecisionBriefPayload:
    """Standard strategy-agnostic Trading Decision Brief contract."""

    strategy_name: str
    signal_id: str
    kind: Literal["entry", "exit", "cancel"]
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
    retreat_plan: RetreatPlan | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    trade_id: int | None = None
    stake_amount: float = 0.0
    notional: float = 0.0
    available_margin: float = 0.0
    min_notional: float = 0.0
    entry_tag: str = ""
    confidence: float | None = None
    risk_scale: float | None = None
    trace_id: str = ""

    def synthesize_legacy_summaries(self) -> dict[str, str]:
        """Synthesize backward-compatible ta_summary/account_summary/reasoning/risk_note."""
        ind_parts = [
            f"{m.label} {m.value}".strip() if m.label else m.value
            for m in self.situation_metrics
            if m.group in ("indicator", "market")
        ]
        acct_parts = [
            f"{m.label} {m.value}".strip()
            for m in self.situation_metrics
            if m.group == "account"
        ]
        return {
            "ta_summary": " · ".join(ind_parts),
            "account_summary": " · ".join(acct_parts),
            "reasoning": "; ".join(p for p in self.assessment_points if p),
            "risk_note": "; ".join(w for w in self.risk_warnings if w),
        }


def build_decision_brief(
    *,
    strategy_name: str,
    signal_id: str,
    kind: Literal["entry", "exit", "cancel"],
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
    retreat_plan: RetreatPlan | dict[str, Any] | None = None,
) -> DecisionBriefPayload:
    """Build a strategy-agnostic `DecisionBriefPayload` with automatic retreat plan & risk math."""
    now = created_at or datetime.now(UTC)
    exp = expires_at or (now + timedelta(seconds=max(30, int(ttl_secs))))
    eff_lev = float(leverage) if leverage and leverage > 0 else 1.0
    eff_stake = float(stake_amount) if stake_amount and stake_amount > 0 else 0.0
    eff_notional = float(notional) if notional is not None else round(eff_stake * eff_lev, 4)
    eff_avail = float(available_margin) if available_margin and available_margin > 0 else eff_stake
    eff_min_cost = max(0.0, float(min_notional or 0.0))
    norm_side = side.lower()
    side_zh = "做空" if norm_side == "short" else "做多"

    sl_margin_ratio = _calc_stop_margin_loss_ratio(ref_price, stoploss_price, eff_lev, norm_side)
    computed_sizing = (
        list(sizing_options)
        if sizing_options is not None
        else (
            compute_sizing_options(
                eff_avail,
                eff_lev,
                min_notional=eff_min_cost,
                tradable_ratio=tradable_ratio,
                stop_loss_margin_ratio=sl_margin_ratio,
            )
            if kind == "entry"
            else []
        )
    )

    if isinstance(retreat_plan, RetreatPlan):
        resolved_retreat = retreat_plan
    elif isinstance(retreat_plan, dict):
        resolved_retreat = RetreatPlan.from_dict(retreat_plan)
    else:
        resolved_retreat = build_default_retreat_plan(
            kind=kind,
            side=norm_side,
            ref_price=float(ref_price),
            stoploss_price=float(stoploss_price) if stoploss_price is not None else None,
            take_profit_price=float(take_profit_price) if take_profit_price is not None else None,
            leverage=eff_lev,
            timeframe=timeframe or "-",
            expires_at=exp,
        )

    clean_assess = [str(p).strip() for p in (assessment_points or []) if str(p).strip()]
    clean_risks = [str(w).strip() for w in (risk_warnings or []) if str(w).strip()]
    clean_metrics = [
        BriefMetric(label=str(m.label), value=str(m.value), group=m.group)
        for m in (situation_metrics or [])
    ]

    tag_zh = translate_trading_term(entry_tag) if entry_tag else "策略信号"
    if not bluf:
        if clean_assess:
            bluf = clean_assess[0]
        elif kind == "exit":
            trade_ref = f" #{trade_id}" if trade_id is not None else ""
            bluf = f"{pair} {side_zh}持仓{trade_ref} 触发平仓信号 ({tag_zh})"
        else:
            bluf = f"{pair} {timeframe or ''} {side_zh}信号触发 ({tag_zh})".strip()

    return DecisionBriefPayload(
        strategy_name=str(strategy_name or "Strategy"),
        signal_id=str(signal_id),
        kind=kind,
        pair=str(pair),
        side=norm_side,
        timeframe=str(timeframe or "-"),
        ref_price=float(ref_price),
        leverage=eff_lev,
        stoploss_price=float(stoploss_price) if stoploss_price is not None else None,
        take_profit_price=float(take_profit_price) if take_profit_price is not None else None,
        bluf=str(bluf),
        ttl_secs=max(1, int(ttl_secs)),
        expires_at=exp,
        sizing_options=computed_sizing,
        situation_metrics=clean_metrics,
        assessment_points=clean_assess,
        risk_warnings=clean_risks,
        retreat_plan=resolved_retreat,
        created_at=now,
        trade_id=trade_id,
        stake_amount=eff_stake,
        notional=eff_notional,
        available_margin=round(eff_avail, 4),
        min_notional=eff_min_cost,
        entry_tag=str(entry_tag),
        confidence=float(confidence) if confidence is not None else None,
        risk_scale=float(risk_scale) if risk_scale is not None else None,
        trace_id=str(trace_id),
    )


def _normalize_metrics(raw_metrics: Any) -> list[BriefMetric]:
    metrics: list[BriefMetric] = []
    for item in raw_metrics or []:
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
    return metrics


def _normalize_sizing(
    kind: Literal["entry", "exit", "cancel"],
    raw_sizing: Any,
    available_margin: float,
    stake_amount: float,
    leverage: float,
    min_notional: float,
    sl_ratio: float | None,
) -> list[dict[str, Any]]:
    if kind != "entry":
        return []
    if raw_sizing:
        out: list[dict[str, Any]] = []
        for opt in raw_sizing:
            item = dict(opt)
            if "max_loss_usdt" not in item:
                item["max_loss_usdt"] = (
                    round(float(item.get("stake_amount") or 0.0) * sl_ratio, 2)
                    if sl_ratio is not None
                    else None
                )
            if "min_notional" not in item:
                item["min_notional"] = round(min_notional, 2)
            out.append(item)
        return out
    return compute_sizing_options(
        available_margin if available_margin > 0 else stake_amount,
        leverage,
        min_notional=min_notional,
        stop_loss_margin_ratio=sl_ratio,
    )


def _coerce_brief_view(signal_or_brief: Any) -> dict[str, Any]:
    """Normalize DecisionBriefPayload, PendingSignal, or dict into a unified rendering view."""
    if isinstance(signal_or_brief, DecisionBriefPayload):
        b = signal_or_brief
        syn = b.synthesize_legacy_summaries()
        retreat = b.retreat_plan or build_default_retreat_plan(
            kind=b.kind,
            side=b.side,
            ref_price=b.ref_price,
            stoploss_price=b.stoploss_price,
            take_profit_price=b.take_profit_price,
            leverage=b.leverage,
            timeframe=b.timeframe,
            expires_at=b.expires_at,
        )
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
            "trace_id": b.trace_id or "",
            "bluf": b.bluf,
            "situation_metrics": b.situation_metrics,
            "assessment_points": b.assessment_points,
            "risk_warnings": b.risk_warnings,
            "retreat_plan": retreat,
            "ta_summary": syn["ta_summary"],
            "account_summary": syn["account_summary"],
            "reasoning": syn["reasoning"],
            "risk_note": syn["risk_note"],
            "available_margin": b.available_margin,
            "min_notional": b.min_notional,
            "sizing_options": b.sizing_options,
            "ttl_total": b.ttl_secs,
            "created_str": format_local_datetime(b.created_at),
            "expires_str": format_local_datetime(b.expires_at),
            "created_iso": b.created_at.astimezone(UTC).isoformat(),
        }

    if hasattr(signal_or_brief, "to_dict") and callable(signal_or_brief.to_dict):
        sig = signal_or_brief.to_dict()
        delta_s = (signal_or_brief.expires_at - signal_or_brief.created_at).total_seconds()
        ttl_total = max(1, int(delta_s))
        raw_expires_at: Any = signal_or_brief.expires_at
        created_str = format_local_datetime(signal_or_brief.created_at)
        expires_str = format_local_datetime(raw_expires_at)
        created_iso = signal_or_brief.created_at.astimezone(UTC).isoformat()
        raw_metrics = getattr(signal_or_brief, "situation_metrics", [])
        raw_assess = getattr(signal_or_brief, "assessment_points", [])
        raw_risks = getattr(signal_or_brief, "risk_warnings", [])
        raw_retreat = getattr(signal_or_brief, "retreat_plan", None) or sig.get("retreat_plan")
        strategy_name = (
            getattr(signal_or_brief, "strategy_name", "") or sig.get("strategy_name", "")
        )
    else:
        sig = dict(signal_or_brief)
        ttl_total = int(
            sig.get("ttl_remaining_secs") or sig.get("ttl_secs") or DEFAULT_BRIEF_TTL_SECS
        )
        raw_expires_at = sig.get("expires_at")
        created_str = format_local_datetime(sig.get("created_at"))
        expires_str = format_local_datetime(raw_expires_at)
        created_iso = str(sig.get("created_at") or datetime.now(UTC).isoformat())
        raw_metrics = sig.get("situation_metrics") or []
        raw_assess = sig.get("assessment_points") or []
        raw_risks = sig.get("risk_warnings") or []
        raw_retreat = sig.get("retreat_plan")
        strategy_name = str(sig.get("strategy_name") or "")

    sig_id = str(sig.get("id") or sig.get("signal_id") or "SIG-0000")
    raw_kind = str(sig.get("kind") or "").lower()
    kind: Literal["entry", "exit", "cancel"] = (
        "cancel" if raw_kind == "cancel" else ("exit" if raw_kind == "exit" else "entry")
    )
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
    min_notional = float(sig.get("min_notional") or 0.0)
    sl_ratio = _calc_stop_margin_loss_ratio(ref_price, sl_price, leverage, side_lower)

    sizing_options = _normalize_sizing(
        kind,
        sig.get("sizing_options"),
        available_margin,
        stake_amount,
        leverage,
        min_notional,
        sl_ratio,
    )
    if isinstance(raw_retreat, RetreatPlan):
        retreat = raw_retreat
    elif isinstance(raw_retreat, dict):
        retreat = RetreatPlan.from_dict(raw_retreat)
    else:
        retreat = build_default_retreat_plan(
            kind=kind,
            side=side_lower,
            ref_price=float(ref_price) if ref_price is not None else None,
            stoploss_price=float(sl_price) if sl_price is not None else None,
            take_profit_price=float(tp_price) if tp_price is not None else None,
            leverage=leverage,
            timeframe=timeframe,
            expires_at=raw_expires_at,
        )

    assess_list = [str(p).strip() for p in raw_assess if str(p).strip()]
    reasoning = str(sig.get("reasoning") or "").strip()
    bluf = str(sig.get("bluf") or "").strip()
    if not bluf:
        tag_zh = translate_trading_term(entry_tag)
        if assess_list:
            bluf = assess_list[0]
        elif reasoning:
            bluf = reasoning
        elif kind == "exit":
            trade_ref = f" #{trade_id}" if trade_id is not None else ""
            bluf = f"{pair} {side_zh}持仓{trade_ref} 触发平仓信号 ({tag_zh})"
        else:
            bluf = f"{pair} {timeframe} {side_zh}信号触发 ({tag_zh})"

    return {
        "strategy_name": strategy_name or "Strategy",
        "id": sig_id,
        "kind": kind,
        "pair": pair,
        "side_lower": side_lower,
        "side_zh": side_zh,
        "trade_id": trade_id,
        "ref_price": ref_price,
        "stake_amount": stake_amount,
        "leverage": leverage,
        "notional": notional,
        "sl_price": sl_price,
        "tp_price": tp_price,
        "timeframe": timeframe,
        "entry_tag": entry_tag,
        "confidence": sig.get("confidence"),
        "risk_scale": sig.get("risk_scale"),
        "trace_id": str(sig.get("trace_id") or ""),
        "bluf": bluf,
        "situation_metrics": _normalize_metrics(raw_metrics),
        "assessment_points": assess_list,
        "risk_warnings": [str(w).strip() for w in raw_risks if str(w).strip()],
        "retreat_plan": retreat,
        "ta_summary": str(sig.get("ta_summary") or ""),
        "account_summary": str(sig.get("account_summary") or ""),
        "reasoning": reasoning,
        "risk_note": str(sig.get("risk_note") or ""),
        "available_margin": available_margin,
        "min_notional": min_notional,
        "sizing_options": sizing_options,
        "ttl_total": ttl_total,
        "created_str": created_str,
        "expires_str": expires_str,
        "created_iso": created_iso,
    }


def _direction_icon(kind: str, side_lower: str, *, disable_emoji: bool = True) -> str:
    if disable_emoji:
        return ""
    if kind == "cancel":
        return "\N{LARGE ORANGE CIRCLE} "
    if kind == "exit":
        return "\N{LARGE YELLOW CIRCLE} "
    return "\N{LARGE RED CIRCLE} " if side_lower == "short" else "\N{LARGE GREEN CIRCLE} "


def _indicator_line(v: dict[str, Any]) -> str:
    if v["situation_metrics"]:
        ind = [
            f"{m.label} {m.value}".strip() if m.label else m.value
            for m in v["situation_metrics"]
            if m.group in ("indicator", "market")
        ]
        if ind:
            return " · ".join(ind)
    return v["ta_summary"]


def _account_line(v: dict[str, Any]) -> str:
    if v["situation_metrics"]:
        acct = [
            f"{m.label} {m.value}".strip()
            for m in v["situation_metrics"]
            if m.group == "account"
        ]
        if acct:
            return " · ".join(acct)
    return v["account_summary"]


def _format_confidence_pct(conf: Any) -> str:
    if conf is None:
        return "-"
    try:
        val = float(conf)
    except (TypeError, ValueError):
        return "-"
    if not math.isfinite(val):
        return "-"
    pct = val * 100.0 if val <= 1.0 else val
    return f"{pct:.0f}%"


def _format_rr(retreat: RetreatPlan) -> str:
    if retreat.risk_reward_ratio is not None and math.isfinite(retreat.risk_reward_ratio):
        return f"1 : {retreat.risk_reward_ratio:.1f}"
    return "-"


def _format_aligned_sizing_table(
    sizing_options: list[dict[str, Any]],
    *,
    disable_emoji: bool = True,
    min_option: dict[str, Any] | None = None,
) -> list[str]:
    """East-Asian display-width (`wcwidth`) aligned table for plain-text logs/fallback."""
    if not sizing_options:
        return ["暂无可用仓位测算数据"]

    rows: list[tuple[str, str, str, str, str]] = [
        ("档位", "保证金(U)", "仓位(U)", "最大亏(U)", "状态")
    ]
    display_options = [*sizing_options, *([min_option] if min_option is not None else [])]
    for opt in display_options:
        label = str(opt.get("label") or "-")
        stake = f"{float(opt.get('stake_amount') or 0.0):.2f}"
        notional = f"{float(opt.get('notional') or 0.0):.2f}"
        raw_loss = opt.get("max_loss_usdt")
        max_loss = f"-{float(raw_loss):.2f}" if raw_loss is not None else "未设止损"
        meets = bool(opt.get("meets_min_notional", True))
        min_n = float(opt.get("min_notional") or 0.0)
        if meets:
            status = "可执行" if disable_emoji else "\N{WHITE HEAVY CHECK MARK} 可执行"
        else:
            status = f"低于{_fmt_compact_usdt_threshold(min_n)}U" if min_n > 0 else "不足额"
            if not disable_emoji:
                status = f"\N{NO ENTRY} {status}"
        rows.append((label, stake, notional, max_loss, status))

    widths = [max(_display_width(r[col]) for r in rows) + 2 for col in range(5)]
    lines: list[str] = []
    for idx, r in enumerate(rows):
        line = (
            pad_display_width(r[0], widths[0], "left")
            + pad_display_width(r[1], widths[1], "right")
            + pad_display_width(r[2], widths[2], "right")
            + pad_display_width(r[3], widths[3], "right")
            + "  "
            + r[4]
        )
        lines.append(line.rstrip())
        if idx == 0:
            lines.append("-" * min(58, sum(widths) + 2))
    return lines


def format_pentagon_brief_sections(
    signal_or_brief: Any,
    *,
    disable_emoji: bool = True,
) -> dict[str, str]:
    """Return structured Chinese decision sections (retained function name for compatibility)."""
    v = _coerce_brief_view(signal_or_brief)
    retreat: RetreatPlan = v["retreat_plan"]
    icon = _direction_icon(v["kind"], v["side_lower"], disable_emoji=disable_emoji)

    if v["kind"] == "cancel":
        trade_ref = f" #{v['trade_id']}" if v["trade_id"] is not None else ""
        title = f"{icon}撤单确认 {v['pair']}{trade_ref} · {v['timeframe']}"
        decision_required = f"/approve {v['id']} 确认撤单 | /reject {v['id']} 保留挂单"
    elif v["kind"] == "exit":
        trade_ref = f" #{v['trade_id']}" if v["trade_id"] is not None else ""
        title = f"{icon}平仓 {v['pair']}{trade_ref} · {v['timeframe']}"
        decision_required = f"/approve {v['id']} 确认平仓 | /reject {v['id']} 保留持仓"
    else:
        title = f"{icon}{v['side_zh']} {v['pair']} · {v['timeframe']}"
        min_opt = _min_option_from_view(v)
        size_hint = "100%|3/4|1/2|min" if min_opt is not None else "100%|3/4|1/2|1/4"
        decision_required = (
            f"/approve {v['id']} {size_hint} 或金额 | /reject {v['id']} 放弃"
        )

    subtitle = f"时间 {v['created_str']} | 有效至 {v['expires_str']} | 编号 {v['id']}"
    ind_str = _indicator_line(v)
    acct_str = _account_line(v)
    sit_parts = [f"标的: {v['pair']} ({v['timeframe']}) | 策略: {v['strategy_name']}"]
    if ind_str:
        sit_parts.append(f"盘面指标: {ind_str}")
    if acct_str:
        sit_parts.append(f"账户敞口: {acct_str}")
    situation = "\n".join(sit_parts)

    assess_lines: list[str] = []
    conf_pct = _format_confidence_pct(v["confidence"])
    if conf_pct != "-":
        assess_lines.append(f"Qwen 置信度: {conf_pct}")
    for pt in v["assessment_points"] or ([v["reasoning"]] if v["reasoning"] else []):
        assess_lines.append(f"• {pt}")
    assessment = "\n".join(assess_lines) or v["bluf"]

    retreat_lines = [
        f"• 硬止损: {retreat.hard_stop}",
        f"• 失效撤退: {retreat.invalidation_exit}",
        f"• 盈利保护: {retreat.profit_protection}",
        f"• 超时撤退: {retreat.time_and_fallback}",
    ]
    if v["kind"] == "entry":
        sizing_txt = "\n".join(
            _format_aligned_sizing_table(
                v["sizing_options"],
                disable_emoji=disable_emoji,
                min_option=_min_option_from_view(v),
            )
        )
        execution_risk = f"{sizing_txt}\n\n" + "\n".join(retreat_lines)
    else:
        execution_risk = (
            f"持仓保证金: {_fmt_usdt(v['stake_amount'])} | 杠杆: {v['leverage']:.1f}x | "
            f"名义价值: {_fmt_usdt(v['notional'])}\n" + "\n".join(retreat_lines)
        )

    clean = strip_emojis if disable_emoji else (lambda s: s)
    return {
        "title": clean(title),
        "subtitle": clean(subtitle),
        "bluf": clean(v["bluf"]),
        "situation": clean(situation),
        "assessment": clean(assessment),
        "execution_risk": clean(execution_risk),
        "decision_required": clean(decision_required),
    }


def render_plain_brief(signal_or_brief: Any, *, disable_emoji: bool = True) -> str:
    """Render clean, `wcwidth`-aligned plain-text Chinese Decision Brief."""
    v = _coerce_brief_view(signal_or_brief)
    retreat: RetreatPlan = v["retreat_plan"]
    sec = format_pentagon_brief_sections(signal_or_brief, disable_emoji=disable_emoji)

    sl_pct = (
        f" ({_fmt_signed_pct(retreat.stop_distance_pct)})"
        if retreat.stop_distance_pct is not None
        else ""
    )
    tp_pct = (
        f" ({_fmt_signed_pct(retreat.tp_distance_pct)})"
        if retreat.tp_distance_pct is not None
        else ""
    )
    lines = [
        sec["title"],
        sec["subtitle"],
        f"核心逻辑: {v['bluf']}",
        (
            f"现价 {_fmt_price(v['ref_price'])} | 杠杆 {v['leverage']:.1f}x | "
            f"止损 {_fmt_price(v['sl_price'])}{sl_pct} | "
            f"止盈 {_fmt_price(v['tp_price'])}{tp_pct} | "
            f"盈亏比 {_format_rr(retreat)} | 置信度 {_format_confidence_pct(v['confidence'])}"
        ),
        "",
        "止损与后退策略:",
        f"  • 硬止损: {retreat.hard_stop}",
        f"  • 失效撤退: {retreat.invalidation_exit}",
        f"  • 盈利保护: {retreat.profit_protection}",
        f"  • 超时撤退: {retreat.time_and_fallback}",
    ]
    if v["kind"] == "entry":
        lines.append("")
        lines.append(f"四档仓位 (可用保证金 {_fmt_usdt(v['available_margin'])}):")
        lines.extend(
            _format_aligned_sizing_table(
                v["sizing_options"],
                disable_emoji=disable_emoji,
                min_option=_min_option_from_view(v),
            )
        )
    ind_str = _indicator_line(v)
    if ind_str:
        lines.extend(["", f"盘面指标: {ind_str}"])
    lines.extend(["", f"执行指令: {sec['decision_required']}"])
    text = "\n".join(lines)
    return strip_emojis(text) if disable_emoji else text


def build_telegram_brief_buttons(
    signal_or_brief: Any,
    *,
    disable_emoji: bool = True,
) -> list[list[tuple[str, str]]]:
    """Build mobile-friendly Telegram inline keyboard with only executable entry tiers."""
    v = _coerce_brief_view(signal_or_brief)
    sig_id = v["id"]
    if v["kind"] == "cancel":
        ok_lbl = "确认撤单" if disable_emoji else "\N{LARGE ORANGE CIRCLE} 确认撤单"
        rj_lbl = "保留挂单" if disable_emoji else "\N{HEAVY MULTIPLICATION X} 保留挂单"
        return [
            [
                (ok_lbl, f"approve_sig__{sig_id}__100"),
                (rj_lbl, f"reject_sig__{sig_id}"),
            ]
        ]

    if v["kind"] == "exit":
        ok_lbl = "确认平仓" if disable_emoji else "\N{LARGE YELLOW CIRCLE} 确认平仓"
        rj_lbl = "保留持仓" if disable_emoji else "\N{HEAVY MULTIPLICATION X} 保留持仓"
        return [
            [
                (ok_lbl, f"approve_sig__{sig_id}__100"),
                (rj_lbl, f"reject_sig__{sig_id}"),
            ]
        ]

    icon = _direction_icon("entry", v["side_lower"], disable_emoji=disable_emoji)
    side_zh = v["side_zh"]
    sizing_by_pct: dict[str, dict[str, Any]] = {}
    for opt in v.get("sizing_options") or []:
        frac = float(opt.get("fraction") or 0.0)
        sizing_by_pct[str(round(frac * 100))] = opt

    tier_defs = (
        ("全仓 100%", "100"),
        ("3/4 仓", "75"),
        ("半仓 50%", "50"),
        ("1/4 仓", "25"),
    )
    exec_buttons: list[tuple[str, str]] = []
    for lbl, pct in tier_defs:
        opt = sizing_by_pct.get(pct)
        if opt is None or bool(opt.get("meets_min_notional", True)):
            exec_buttons.append((f"{icon}{side_zh} {lbl}", f"approve_sig__{sig_id}__{pct}"))

    min_opt = _min_option_from_view(v)
    if min_opt is not None:
        exec_buttons.append(
            (
                f"{icon}{side_zh} 最小 {float(min_opt['stake_amount']):.2f}U",
                f"approve_sig__{sig_id}__min",
            )
        )

    rows: list[list[tuple[str, str]]] = [
        exec_buttons[idx : idx + 2] for idx in range(0, len(exec_buttons), 2)
    ]
    rj_lbl = "驳回放弃" if disable_emoji else "\N{HEAVY MULTIPLICATION X} 驳回放弃"
    rows.append([(rj_lbl, f"reject_sig__{sig_id}")])
    return rows


def build_discord_brief_components(
    signal_or_brief: Any,
    *,
    disabled: bool = False,
    disable_emoji: bool = True,
) -> list[dict[str, Any]]:
    """Build native Discord API v10 ActionRow + Interactive Buttons for entry/exit signals."""
    v = _coerce_brief_view(signal_or_brief)
    sig_id = v["id"]

    if v["kind"] == "cancel":
        return [
            {
                "type": DISCORD_COMPONENT_ACTION_ROW,
                "components": [
                    {
                        "type": DISCORD_COMPONENT_BUTTON,
                        "style": DISCORD_BUTTON_DANGER,
                        "label": "确认撤单",
                        "custom_id": f"ft_ap:{sig_id}:100",
                        "disabled": disabled,
                    },
                    {
                        "type": DISCORD_COMPONENT_BUTTON,
                        "style": DISCORD_BUTTON_SECONDARY,
                        "label": "保留挂单",
                        "custom_id": f"ft_rj:{sig_id}",
                        "disabled": disabled,
                    },
                ],
            }
        ]

    if v["kind"] == "exit":
        return [
            {
                "type": DISCORD_COMPONENT_ACTION_ROW,
                "components": [
                    {
                        "type": DISCORD_COMPONENT_BUTTON,
                        "style": DISCORD_BUTTON_PRIMARY,
                        "label": "确认平仓",
                        "custom_id": f"ft_ap:{sig_id}:100",
                        "disabled": disabled,
                    },
                    {
                        "type": DISCORD_COMPONENT_BUTTON,
                        "style": DISCORD_BUTTON_SECONDARY,
                        "label": "保留持仓",
                        "custom_id": f"ft_rj:{sig_id}",
                        "disabled": disabled,
                    },
                ],
            }
        ]

    side_zh = v["side_zh"]
    btn_style = DISCORD_BUTTON_DANGER if v["side_lower"] == "short" else DISCORD_BUTTON_SUCCESS
    icon = _direction_icon("entry", v["side_lower"], disable_emoji=disable_emoji)
    sizing_by_pct: dict[str, dict[str, Any]] = {}
    for opt in v.get("sizing_options") or []:
        frac = float(opt.get("fraction") or 0.0)
        sizing_by_pct[str(round(frac * 100))] = opt

    tier_defs = (
        ("全仓 100%", "100"),
        ("3/4 仓", "75"),
        ("半仓 50%", "50"),
        ("1/4 仓", "25"),
    )
    row1_buttons: list[dict[str, Any]] = []
    for lbl, pct in tier_defs:
        opt = sizing_by_pct.get(pct)
        tier_ok = True if opt is None else bool(opt.get("meets_min_notional", True))
        row1_buttons.append(
            {
                "type": DISCORD_COMPONENT_BUTTON,
                "style": btn_style if tier_ok else DISCORD_BUTTON_SECONDARY,
                "label": f"{icon}{side_zh} {lbl}",
                "custom_id": f"ft_ap:{sig_id}:{pct}",
                "disabled": disabled or (not tier_ok),
            }
        )

    min_opt = _min_option_from_view(v)
    if min_opt is not None:
        row1_buttons.append(
            {
                "type": DISCORD_COMPONENT_BUTTON,
                "style": btn_style,
                "label": f"{icon}{side_zh} 最小 {float(min_opt['stake_amount']):.2f}U",
                "custom_id": f"ft_ap:{sig_id}:min",
                "disabled": disabled,
            }
        )

    row2_buttons = [
        {
            "type": DISCORD_COMPONENT_BUTTON,
            "style": DISCORD_BUTTON_SECONDARY,
            "label": "驳回放弃",
            "custom_id": f"ft_rj:{sig_id}",
            "disabled": disabled,
        },
        {
            "type": DISCORD_COMPONENT_BUTTON,
            "style": DISCORD_BUTTON_SECONDARY,
            "label": "刷新报价与余量",
            "custom_id": f"ft_rf:{sig_id}",
            "disabled": disabled,
        },
    ]
    return [
        {"type": DISCORD_COMPONENT_ACTION_ROW, "components": row1_buttons},
        {"type": DISCORD_COMPONENT_ACTION_ROW, "components": row2_buttons},
    ]


def _format_telegram_sizing_lines(
    sizing_options: list[dict[str, Any]],
    *,
    disable_emoji: bool = True,
    min_option: dict[str, Any] | None = None,
) -> list[str]:
    lines: list[str] = []
    display_options = [*sizing_options, *([min_option] if min_option is not None else [])]
    for opt in display_options:
        label = str(opt.get("label") or "-")
        stake = float(opt.get("stake_amount") or 0.0)
        notional = float(opt.get("notional") or 0.0)
        raw_loss = opt.get("max_loss_usdt")
        meets = bool(opt.get("meets_min_notional", True))
        min_n = float(opt.get("min_notional") or 0.0)
        if meets:
            mark = "[可]" if disable_emoji else "\N{WHITE HEAVY CHECK MARK}"
            tail = (
                f"最大亏 <code>-{float(raw_loss):.2f} U</code>"
                if raw_loss is not None
                else "未设硬止损"
            )
        else:
            mark = "[低]" if disable_emoji else "\N{NO ENTRY}"
            tail = (
                f"低于最小额 <code>{_fmt_compact_usdt_threshold(min_n)} U</code>"
                if min_n > 0
                else "低于最小额"
            )
        lines.append(
            f"{mark} <b>{escape(label)}</b>: <code>{stake:.2f} U</code> → 仓位 "
            f"<code>{notional:.2f} U</code> | {tail}"
        )
    return lines


def _format_discord_sizing_lines(
    sizing_options: list[dict[str, Any]],
    *,
    disable_emoji: bool = True,
    min_option: dict[str, Any] | None = None,
) -> str:
    lines: list[str] = []
    display_options = [*sizing_options, *([min_option] if min_option is not None else [])]
    for opt in display_options:
        label = str(opt.get("label") or "-")
        stake = float(opt.get("stake_amount") or 0.0)
        notional = float(opt.get("notional") or 0.0)
        raw_loss = opt.get("max_loss_usdt")
        meets = bool(opt.get("meets_min_notional", True))
        min_n = float(opt.get("min_notional") or 0.0)
        if meets:
            mark = "[可]" if disable_emoji else "\N{WHITE HEAVY CHECK MARK}"
            tail = f"最大亏 `-{float(raw_loss):.2f} U`" if raw_loss is not None else "未设硬止损"
        else:
            mark = "[低]" if disable_emoji else "\N{NO ENTRY}"
            tail = (
                f"低于最小额 `{_fmt_compact_usdt_threshold(min_n)} U`"
                if min_n > 0
                else "低于最小额"
            )
        lines.append(
            f"{mark} **{label}** | 保证金 `{stake:.2f} U` → 仓位 `{notional:.2f} U` | {tail}"
        )
    return "\n".join(lines) if lines else "暂无可用仓位测算"


def render_telegram_brief(
    signal_or_brief: Any,
    *,
    mode_label: str | None = None,
    env_mode: NotificationEnvMode | None = None,
    disable_emoji: bool = True,
) -> tuple[str, list[list[tuple[str, str]]]]:
    """Render clean, alignment-proof Telegram HTML Decision Brief (<= 4000 chars) + 2x2 buttons."""
    v = _coerce_brief_view(signal_or_brief)
    retreat: RetreatPlan = v["retreat_plan"]
    icon = _direction_icon(v["kind"], v["side_lower"], disable_emoji=disable_emoji)
    resolved_env_mode = _resolve_optional_brief_env_mode(env_mode)
    resolved_mode_label = (
        mode_label
        if mode_label is not None
        else (f"{resolved_env_mode.value}审批" if resolved_env_mode is not None else "实战模式审批")
    )
    tag_prefix = f"{format_notification_env_tag(resolved_env_mode)} " if resolved_env_mode else ""

    if v["kind"] == "cancel":
        trade_ref = f" #{v['trade_id']}" if v["trade_id"] is not None else ""
        header = (
            f"{icon}<b>{escape(tag_prefix)}撤单确认 {escape(v['pair'])}{escape(trade_ref)}</b>  "
            f"<code>{escape(v['timeframe'])}</code>"
        )
    elif v["kind"] == "exit":
        trade_ref = f" #{v['trade_id']}" if v["trade_id"] is not None else ""
        header = (
            f"{icon}<b>{escape(tag_prefix)}平仓 {escape(v['pair'])}{escape(trade_ref)}</b>  "
            f"<code>{escape(v['timeframe'])} · {v['leverage']:.1f}x</code>"
        )
    else:
        header = (
            f"{icon}<b>{escape(tag_prefix)}{escape(v['side_zh'])} {escape(v['pair'])}</b>  "
            f"<code>{escape(v['timeframe'])} · {v['leverage']:.1f}x</code>"
        )

    meta = (
        f"<code>{escape(v['created_str'])} · 有效至 {escape(v['expires_str'])} · "
        f"{escape(v['id'])} · {escape(resolved_mode_label)}</code>"
    )

    sl_pct = (
        f" ({_fmt_signed_pct(retreat.stop_distance_pct)})"
        if retreat.stop_distance_pct is not None
        else ""
    )
    tp_pct = (
        f" ({_fmt_signed_pct(retreat.tp_distance_pct)})"
        if retreat.tp_distance_pct is not None
        else ""
    )
    conf_pct = _format_confidence_pct(v["confidence"])
    rr_txt = _format_rr(retreat)

    price_block = (
        f"<b>价格与风控</b>\n"
        f"现价 <code>{escape(_fmt_price(v['ref_price']))}</code> | "
        f"止损 <code>{escape(_fmt_price(v['sl_price']))}</code>{escape(sl_pct)} | "
        f"止盈 <code>{escape(_fmt_price(v['tp_price']))}</code>{escape(tp_pct)}\n"
        f"盈亏比 (R:R) <code>{escape(rr_txt)}</code> | Qwen 置信度 <code>{escape(conf_pct)}</code>"
    )

    hard_s = _clamp_str(retreat.hard_stop, 260, disable_emoji=disable_emoji)
    inv_s = _clamp_str(retreat.invalidation_exit, 260, disable_emoji=disable_emoji)
    prof_s = _clamp_str(retreat.profit_protection, 260, disable_emoji=disable_emoji)
    time_s = _clamp_str(retreat.time_and_fallback, 260, disable_emoji=disable_emoji)

    def _build_retreat_html(limit: int) -> str:
        return (
            f"<b>止损与后退策略</b>\n"
            f"• 硬止损: {escape(_clamp_str(hard_s, limit, disable_emoji=disable_emoji))}\n"
            f"• 失效撤退: {escape(_clamp_str(inv_s, limit, disable_emoji=disable_emoji))}\n"
            f"• 盈利保护: {escape(_clamp_str(prof_s, limit, disable_emoji=disable_emoji))}\n"
            f"• 超时撤退: {escape(_clamp_str(time_s, limit, disable_emoji=disable_emoji))}"
        )

    if v["kind"] == "entry" and v["sizing_options"]:
        avail = v["available_margin"] if v["available_margin"] > 0 else v["stake_amount"]
        sizing_lines = _format_telegram_sizing_lines(
            v["sizing_options"],
            disable_emoji=disable_emoji,
            min_option=_min_option_from_view(v),
        )
        sizing_block = (
            f"<b>四档仓位</b> (可用保证金 <code>{avail:.2f} U</code>)\n"
            + "\n".join(sizing_lines)
        )
    else:
        sizing_block = (
            f"<b>目标持仓</b>\n"
            f"持仓 <code>#{escape(str(v['trade_id'] or '-'))}</code> ({escape(v['side_zh'])}) | "
            f"保证金 <code>{escape(_fmt_usdt(v['stake_amount']))}</code> | "
            f"名义 <code>{escape(_fmt_usdt(v['notional']))}</code>"
        )

    detail_lines: list[str] = [f"• 逻辑: {v['bluf']}"]
    ind_str = _indicator_line(v)
    if ind_str:
        detail_lines.append(f"• 指标: {ind_str}")
    acct_str = _account_line(v)
    if acct_str:
        detail_lines.append(f"• 账户: {acct_str}")
    detail_lines.append(
        f"• 策略: {v['strategy_name']} ({translate_trading_term(v['entry_tag'])})"
    )
    if v["trace_id"]:
        detail_lines.append(f"• 追踪号 (Trace): {v['trace_id']}")

    expand_body = "\n".join(detail_lines)

    def _assemble(exp_txt: str, retreat_limit: int) -> str:
        msg = (
            f"{header}\n"
            f"{meta}\n\n"
            f"{price_block}\n\n"
            f"{_build_retreat_html(retreat_limit)}\n\n"
            f"{sizing_block}\n\n"
            f"<blockquote expandable><b>研判依据与盘面详情</b> (点击展开)\n"
            f"{escape(exp_txt)}</blockquote>"
        )
        return strip_emojis(msg) if disable_emoji else msg

    retreat_lim = 260
    html_msg = _assemble(expand_body, retreat_lim)
    while len(html_msg) > TELEGRAM_HTML_MAX:
        if len(expand_body) > 40:
            expand_body = _clamp_str(
                expand_body, max(40, int(len(expand_body) * 0.6)), disable_emoji=disable_emoji
            )
        elif retreat_lim > 48:
            retreat_lim = max(48, int(retreat_lim * 0.6))
        else:
            expand_body = _clamp_str(expand_body, 20, disable_emoji=disable_emoji)
            retreat_lim = 32
            html_msg = _assemble(expand_body, retreat_lim)
            break
        html_msg = _assemble(expand_body, retreat_lim)

    return html_msg, build_telegram_brief_buttons(signal_or_brief, disable_emoji=disable_emoji)


def render_telegram_pentagon_event(
    *,
    title: str,
    bluf: str,
    fields: list[tuple[str, Any]] | dict[str, Any],
    action: str = "",
    category_label: str = "实盘通知",
    disable_emoji: bool = True,
) -> str:
    """Render clean Chinese HTML operational/alert event for Telegram (tag-safe <= 4000 chars)."""
    now_str = format_local_datetime()
    items = [
        (str(k), str(val))
        for k, val in (list(fields.items()) if isinstance(fields, dict) else list(fields))
        if val is not None and str(val) != ""
    ]
    title_s = _clamp_str(title, 180, disable_emoji=disable_emoji)
    bluf_s = _clamp_str(bluf, 600, disable_emoji=disable_emoji)
    action_s = _clamp_str(action, 240, disable_emoji=disable_emoji) if action else ""
    val_limit = 900

    def _assemble(pairs: list[tuple[str, str]], b_s: str, v_lim: int, a_s: str) -> str:
        parts = [
            f"<b>{escape(title_s)}</b>",
            f"<code>{escape(now_str)} · {escape(category_label)}</code>",
        ]
        if b_s:
            parts.extend(["", escape(b_s)])
        if pairs:
            parts.append("")
            for k, val in pairs:
                clamped_v = _clamp_str(val, v_lim, disable_emoji=disable_emoji)
                parts.append(f"• <b>{escape(k)}</b>: <code>{escape(clamped_v)}</code>")
        if a_s:
            parts.extend(["", f"<b>建议操作</b>: {escape(a_s)}"])
        res = "\n".join(parts)
        return strip_emojis(res) if disable_emoji else res

    html_msg = _assemble(items, bluf_s, val_limit, action_s)
    while len(html_msg) > TELEGRAM_HTML_MAX:
        if val_limit > 80:
            val_limit = max(80, int(val_limit * 0.6))
        elif len(items) > 1:
            items = items[:-1]
        elif len(bluf_s) > 80:
            bluf_s = _clamp_str(
                bluf_s, max(80, int(len(bluf_s) * 0.6)), disable_emoji=disable_emoji
            )
        elif action_s:
            action_s = ""
        else:
            items = [(k, _clamp_str(v, 40, disable_emoji=disable_emoji)) for k, v in items[:1]]
            bluf_s = _clamp_str(bluf_s, 40, disable_emoji=disable_emoji)
            html_msg = _assemble(items, bluf_s, 40, "")
            break
        html_msg = _assemble(items, bluf_s, val_limit, action_s)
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


def _shrink_embed_once(embed: dict[str, Any], excess: int, *, disable_emoji: bool) -> bool:
    """Apply one deterministic reduction step toward DISCORD_TOTAL_EMBED_MAX."""
    fields = embed.get("fields") or []
    if fields:
        longest_idx = max(range(len(fields)), key=lambda idx: len(fields[idx]["value"]))
        cur_val = fields[longest_idx]["value"]
        if len(cur_val) > 80:
            fields[longest_idx]["value"] = _clamp_str(
                cur_val, max(80, len(cur_val) - excess - 16), disable_emoji=disable_emoji
            )
            return True
    cur_desc = str(embed.get("description", ""))
    if len(cur_desc) > 120:
        embed["description"] = _clamp_str(
            cur_desc, max(120, len(cur_desc) - excess - 16), disable_emoji=disable_emoji
        )
        return True
    if isinstance(embed.get("footer"), dict) and len(str(embed["footer"].get("text", ""))) > 80:
        embed["footer"]["text"] = _clamp_str(
            str(embed["footer"]["text"]), 80, disable_emoji=disable_emoji
        )
        return True
    if fields:
        fields.pop()
        return True
    if len(str(embed.get("title", ""))) > 80:
        embed["title"] = _clamp_str(str(embed["title"]), 80, disable_emoji=disable_emoji)
        return True
    return False


def _enforce_discord_embed_limits(
    embed: dict[str, Any],
    *,
    disable_emoji: bool = True,
) -> dict[str, Any]:
    """Clamp all Discord embed text fields (<= 1024/field, <= 5800 total)."""
    if isinstance(embed.get("author"), dict) and "name" in embed["author"]:
        embed["author"]["name"] = _clamp_str(
            str(embed["author"]["name"]), DISCORD_TITLE_MAX, disable_emoji=disable_emoji
        )
    if "title" in embed:
        embed["title"] = _clamp_str(
            str(embed["title"]), DISCORD_TITLE_MAX, disable_emoji=disable_emoji
        )
    if "description" in embed:
        embed["description"] = _clamp_str(
            str(embed["description"]), DISCORD_DESC_MAX, disable_emoji=disable_emoji
        )
    if isinstance(embed.get("footer"), dict) and "text" in embed["footer"]:
        embed["footer"]["text"] = _clamp_str(
            str(embed["footer"]["text"]), DISCORD_DESC_MAX, disable_emoji=disable_emoji
        )

    embed["fields"] = [
        {
            "name": _clamp_str(
                str(f.get("name", "-")), DISCORD_TITLE_MAX, disable_emoji=disable_emoji
            ),
            "value": _clamp_str(
                str(f.get("value", "-")) or "-", DISCORD_FIELD_MAX, disable_emoji=disable_emoji
            ),
            "inline": bool(f.get("inline", False)),
        }
        for f in embed.get("fields", [])[:25]
    ]

    while _embed_char_length(embed) > DISCORD_TOTAL_EMBED_MAX:
        excess = _embed_char_length(embed) - DISCORD_TOTAL_EMBED_MAX
        if not _shrink_embed_once(embed, excess, disable_emoji=disable_emoji):
            break

    return embed


def render_discord_brief_embed(  # noqa: C901
    signal_or_brief: Any,
    *,
    include_components: bool = True,
    disable_emoji: bool = True,
    settled_status: str | None = None,
    settled_detail: str | None = None,
    env_mode: NotificationEnvMode | None = None,
) -> dict[str, Any]:
    """Render high-SNR Discord Embed + native interactive ActionRow buttons."""
    v = _coerce_brief_view(signal_or_brief)
    retreat: RetreatPlan = v["retreat_plan"]
    icon = _direction_icon(v["kind"], v["side_lower"], disable_emoji=disable_emoji)
    resolved_env_mode = _resolve_optional_brief_env_mode(env_mode)

    if settled_status in ("executed", "approved"):
        color = COLOR_SETTLED_OK
    elif settled_status in ("rejected", "expired", "failed"):
        color = COLOR_SETTLED_MUTED
    elif v["kind"] in ("exit", "cancel"):
        color = COLOR_EXIT
    elif v["side_lower"] == "short":
        color = COLOR_SHORT
    else:
        color = COLOR_LONG

    if v["kind"] == "cancel":
        trade_ref = f" #{v['trade_id']}" if v["trade_id"] is not None else ""
        title = f"{icon}撤单确认 {v['pair']}{trade_ref} · {v['timeframe']}"
    elif v["kind"] == "exit":
        trade_ref = f" #{v['trade_id']}" if v["trade_id"] is not None else ""
        title = f"{icon}平仓 {v['pair']}{trade_ref} · {v['timeframe']}"
    else:
        title = f"{icon}{v['side_zh']} {v['pair']} · {v['timeframe']}"

    if settled_status:
        status_map = {
            "executing": "执行中",
            "executed": "已执行",
            "approved": "已批准",
            "rejected": "已驳回",
            "expired": "已过期",
            "failed": "执行失败",
        }
        title = f"[{status_map.get(settled_status, settled_status)}] {title}"

    if resolved_env_mode is not None:
        title = prefix_notification_env_tag(title, resolved_env_mode)

    desc_lines: list[str] = [v["bluf"]]
    ind_str = _indicator_line(v)
    if ind_str:
        desc_lines.append(f"`{ind_str}`")
    if settled_detail:
        desc_lines.append(f"**处理结果**: {settled_detail}")

    sl_pct = (
        f" ({_fmt_signed_pct(retreat.stop_distance_pct)})"
        if retreat.stop_distance_pct is not None
        else ""
    )
    tp_pct = (
        f" ({_fmt_signed_pct(retreat.tp_distance_pct)})"
        if retreat.tp_distance_pct is not None
        else ""
    )
    kpi_price = f"`{_fmt_price(v['ref_price'])}` · `{v['leverage']:.1f}x`"
    kpi_sl_tp = (
        f"止损 `{_fmt_price(v['sl_price'])}`{sl_pct}\n"
        f"止盈 `{_fmt_price(v['tp_price'])}`{tp_pct}"
    )
    kpi_rr_conf = f"`{_format_rr(retreat)}` · `{_format_confidence_pct(v['confidence'])}`"

    retreat_val = (
        f"• **硬止损**: {retreat.hard_stop}\n"
        f"• **失效撤退**: {retreat.invalidation_exit}\n"
        f"• **盈利保护**: {retreat.profit_protection}\n"
        f"• **超时撤退**: {retreat.time_and_fallback}"
    )

    embed_fields: list[dict[str, Any]] = [
        {"name": "现价 · 杠杆", "value": kpi_price, "inline": True},
        {"name": "止损 · 止盈", "value": kpi_sl_tp, "inline": True},
        {"name": "盈亏比 (R:R) · 置信度", "value": kpi_rr_conf, "inline": True},
        {"name": "止损与后退策略", "value": retreat_val, "inline": False},
    ]

    if v["kind"] == "entry":
        avail = v["available_margin"] if v["available_margin"] > 0 else v["stake_amount"]
        embed_fields.append(
            {
                "name": f"四档仓位 (可用保证金 {avail:.2f} USDT)",
                "value": _format_discord_sizing_lines(
                    v["sizing_options"],
                    disable_emoji=disable_emoji,
                    min_option=_min_option_from_view(v),
                ),
                "inline": False,
            }
        )
    else:
        embed_fields.append(
            {
                "name": "当前持仓",
                "value": (
                    f"持仓 `#{v['trade_id'] or '-'}` ({v['side_zh']}) | "
                    f"保证金 `{_fmt_usdt(v['stake_amount'])}` | "
                    f"名义 `{_fmt_usdt(v['notional'])}`"
                ),
                "inline": False,
            }
        )

    footer_prefix = f"{resolved_env_mode.value} · " if resolved_env_mode is not None else ""
    footer_text = (
        f"{footer_prefix}编号 {v['id']} · 策略 {v['strategy_name']} · "
        f"发出 {v['created_str']} · 有效至 {v['expires_str']}"
    )
    embed = _enforce_discord_embed_limits(
        {
            "title": title,
            "description": "\n".join(desc_lines),
            "color": color,
            "fields": embed_fields,
            "footer": {"text": footer_text},
        },
        disable_emoji=disable_emoji,
    )

    payload: dict[str, Any] = {"embeds": [embed]}
    if include_components:
        payload["components"] = build_discord_brief_components(
            signal_or_brief,
            disabled=bool(settled_status),
            disable_emoji=disable_emoji,
        )
    return payload


def format_discord_pentagon_event_embed(
    *,
    category: Literal["system", "alert", "entry", "exit_profit", "exit_loss"],
    title: str,
    bluf: str,
    fields: list[tuple[str, Any]] | dict[str, Any],
    pair: str = "",
    action: str = "",
    footer_text: str = "",
    timestamp: str | None = None,
    disable_emoji: bool = True,
) -> dict[str, Any]:
    """Render clean Chinese Discord Embed for operational/trade/alert events (full local time)."""
    color_map = {
        "system": COLOR_SYSTEM,
        "alert": COLOR_ALERT,
        "entry": COLOR_LONG,
        "exit_profit": COLOR_LONG,
        "exit_loss": COLOR_SHORT,
    }
    now_str = format_local_datetime(timestamp)
    items = list(fields.items()) if isinstance(fields, dict) else list(fields)
    embed_fields: list[dict[str, Any]] = []

    use_inline = len(items) <= 9
    for k, val in items:
        if val is None or str(val) == "":
            continue
        embed_fields.append(
            {
                "name": str(k),
                "value": f"`{val}`" if len(str(val)) <= 40 else str(val),
                "inline": use_inline and len(str(val)) <= 28,
            }
        )
    if action:
        embed_fields.append({"name": "建议操作", "value": action, "inline": False})

    resolved_footer = footer_text or f"时间 {now_str}"
    if now_str not in resolved_footer:
        resolved_footer = f"{resolved_footer} · {now_str}"

    embed = _enforce_discord_embed_limits(
        {
            "title": title,
            "description": bluf,
            "color": color_map.get(category, COLOR_SYSTEM),
            "fields": embed_fields,
            "footer": {"text": resolved_footer},
        },
        disable_emoji=disable_emoji,
    )
    return {"embeds": [embed]}


def format_pentagon_notification(
    title: str,
    bluf: str,
    fields: dict[str, Any] | list[tuple[str, Any]],
    risk: str = "",
    action: str = "",
    *,
    disable_emoji: bool = True,
) -> str:
    """Render a clean Chinese operational notification with full `YYYY-MM-DD HH:MM:SS` timestamp."""
    now_str = format_local_datetime()
    items = list(fields.items()) if isinstance(fields, dict) else list(fields)
    detail_lines = [f"• {k}: {v}" for k, v in items if v is not None and str(v) != ""]
    parts = [
        f"{title}",
        f"时间: {now_str}",
        "",
        bluf,
    ]
    if detail_lines:
        parts.extend(["", *detail_lines])
    if risk:
        parts.extend(["", f"风控提示: {risk}"])
    if action:
        parts.extend(["", f"建议操作: {action}"])
    text = "\n".join(parts)
    return strip_emojis(text) if disable_emoji else text


# Backward-compatible aliases
format_pentagon_brief = render_plain_brief
format_discord_pentagon_embed = render_discord_brief_embed


def format_telegram_pentagon_brief(
    signal_or_brief: Any,
    *,
    mode_label: str = "实盘审批",
    disable_emoji: bool = True,
) -> str:
    """Convenience wrapper returning only the rendered Telegram HTML string."""
    html_text, _ = render_telegram_brief(
        signal_or_brief, mode_label=mode_label, disable_emoji=disable_emoji
    )
    return html_text
