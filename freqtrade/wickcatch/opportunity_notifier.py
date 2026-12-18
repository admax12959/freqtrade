"""Non-blocking bypass opportunity notifier for WickCatch.

Runs strictly off the trading hot path via Freqtrade's queued ``RPCManager``
(dedicated daemon threads + ``PriorityQueue`` per channel). Enforces:
- Single control point policy (read from ``config["wick_opportunity"]`` synced by
  ``notifications_store`` on startup and hot-reload).
- Explicit closed enums for filter level and dispatch outcome (no implicit flag state machines).
- Per-candle deduplication, per-symbol cooldown, and same-tick cross-symbol panic coalescing.
- Mandatory 3-state environment tags (``resolve_notification_env_mode``) and global zero-emoji.
- Strict non-executable observe-only framing (zero approval payloads or action buttons).
"""

from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from freqtrade.enums import RPCMessageType
from freqtrade.rpc.brief_protocol import (
    NotificationEnvMode,
    prefix_notification_env_tag,
    resolve_notification_env_mode,
    strip_emojis,
)
from freqtrade.wickcatch.core.engine import (
    ExecutionPolicy,
    GateReason,
    WickActivityLevel,
)


logger = logging.getLogger(__name__)

MIN_COOLDOWN_SEC = 30
MAX_COOLDOWN_SEC = 3600
DEFAULT_COOLDOWN_SEC = 300


class WickOpportunityLevel(StrEnum):
    """Closed filter policy for WickCatch bypass opportunity notifications."""

    MARKET_PANIC_ONLY = "market_panic_only"
    ALL_SPIKES = "all_spikes"
    ELIGIBLE_ONLY = "eligible_only"


class OpportunityDispatchOutcome(StrEnum):
    """Explicit outcome returned by ``WickOpportunityNotifier.process_tick``."""

    SEND_SINGLE = "send_single"
    SEND_BASKET_COALESCED = "send_basket_coalesced"
    SUPPRESSED_EMPTY = "suppressed_empty"
    SUPPRESSED_OBSERVE_ONLY = "suppressed_observe_only"
    SUPPRESSED_BY_POLICY = "suppressed_by_policy"
    SUPPRESSED_DUPLICATE_CANDLE = "suppressed_duplicate_candle"
    SUPPRESSED_BY_COOLDOWN = "suppressed_by_cooldown"
    NO_DISPATCHER = "no_dispatcher"


@dataclass(frozen=True, slots=True)
class WickOpportunityPolicy:
    """Single-control-point policy governing WickCatch opportunity bypass alerts."""

    level: WickOpportunityLevel = WickOpportunityLevel.MARKET_PANIC_ONLY
    cooldown_sec: int = DEFAULT_COOLDOWN_SEC
    notify_in_observe_only: bool = True


@dataclass(frozen=True, slots=True)
class OpportunityCandidate:
    """Immutable snapshot of a single symbol's candidate spike or eligible quote."""

    symbol: str
    activity: WickActivityLevel
    candle_ts_ms: int
    own_price: float | None
    ref_price: float | None
    own_wick_dd: float
    ref_wick_dd: float | None
    own_wick_z: float
    rho_venue: float | None
    basket_dropping: int
    basket_total: int
    basket_breadth: float | None
    gate_reason: GateReason
    suggested_limit_price: float | None
    tier: int | None = None
    is_new_spike: bool = False


@dataclass(frozen=True, slots=True)
class DispatchDecision:
    """Auditable outcome of a single tick's opportunity notification evaluation."""

    outcome: OpportunityDispatchOutcome
    sent_symbols: tuple[str, ...] = ()
    payload: dict[str, Any] | None = None


_ACTIVITY_LABELS: dict[WickActivityLevel, str] = {
    WickActivityLevel.CALM: "常规波动",
    WickActivityLevel.RIPPLE: "轻微下探",
    WickActivityLevel.ISOLATED_PROBE: "孤立假针",
    WickActivityLevel.CROSS_VENUE_SPIKE: "跨所共振插针",
    WickActivityLevel.MARKET_PANIC_SPIKE: "全市场恐慌踩踏",
}

_GATE_LABELS: dict[GateReason, str] = {
    GateReason.ELIGIBLE: "通过风控门控(可挂单)",
    GateReason.COLD_START: "冷启动样本积累中",
    GateReason.EV_LCB_NONPOSITIVE: "期望收益下界未转正",
    GateReason.BUDGET_EXHAUSTED: "风险预算已满",
    GateReason.INPUT_STALE: "行情数据延迟",
    GateReason.DRAINING: "该币暂停新开(仅退出)",
    GateReason.HALTED: "系统已紧急停机",
    GateReason.BELOW_MIN_NOTIONAL: "低于最小名义下单额",
}

_PANIC_OR_CROSS_ACTIVITIES: frozenset[WickActivityLevel] = frozenset(
    {
        WickActivityLevel.CROSS_VENUE_SPIKE,
        WickActivityLevel.MARKET_PANIC_SPIKE,
    }
)

_ALL_SPIKE_ACTIVITIES: frozenset[WickActivityLevel] = frozenset(
    {
        WickActivityLevel.ISOLATED_PROBE,
        WickActivityLevel.CROSS_VENUE_SPIKE,
        WickActivityLevel.MARKET_PANIC_SPIKE,
    }
)


def normalize_wick_opportunity_level(raw: Any) -> WickOpportunityLevel:
    val = str(raw or "").strip().lower()
    for member in WickOpportunityLevel:
        if val == member.value:
            return member
    return WickOpportunityLevel.MARKET_PANIC_ONLY


def clamp_cooldown_sec(raw: Any) -> int:
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_COOLDOWN_SEC
    return max(MIN_COOLDOWN_SEC, min(MAX_COOLDOWN_SEC, val))


def parse_wick_opportunity_policy(config: dict[str, Any] | None) -> WickOpportunityPolicy:
    """Read the authoritative global ``wick_opportunity`` policy from runtime config."""
    raw = (config or {}).get("wick_opportunity")
    if not isinstance(raw, dict):
        return WickOpportunityPolicy()
    return WickOpportunityPolicy(
        level=normalize_wick_opportunity_level(raw.get("level")),
        cooldown_sec=clamp_cooldown_sec(raw.get("cooldown_sec", DEFAULT_COOLDOWN_SEC)),
        notify_in_observe_only=bool(raw.get("notify_in_observe_only", True)),
    )


def resolve_global_disable_emoji(config: dict[str, Any] | None) -> bool:
    """Resolve the single global ``disable_emoji`` switch (defaults to True)."""
    cfg = config or {}
    if "disable_emoji" in cfg:
        return bool(cfg["disable_emoji"])
    for ch in ("discord", "telegram"):
        sub = cfg.get(ch)
        if isinstance(sub, dict) and "disable_emoji" in sub:
            return bool(sub["disable_emoji"])
    return True


def evaluate_candidate_matches_policy(
    candidate: OpportunityCandidate,
    policy: WickOpportunityPolicy,
) -> bool:
    """Pure filter check determining whether a candidate qualifies under ``policy.level``."""
    if policy.level is WickOpportunityLevel.ELIGIBLE_ONLY:
        return candidate.gate_reason is GateReason.ELIGIBLE
    if policy.level is WickOpportunityLevel.ALL_SPIKES:
        return candidate.activity in _ALL_SPIKE_ACTIVITIES or (
            candidate.gate_reason is GateReason.ELIGIBLE
        )
    # Default: MARKET_PANIC_ONLY — cross-venue or market-wide panic only (filters isolated probes).
    return candidate.activity in _PANIC_OR_CROSS_ACTIVITIES


def _fmt_pct(val: float | None) -> str:
    if val is None or not math.isfinite(val):
        return "-"
    return f"-{abs(val) * 100.0:.2f}%"


def _fmt_price(val: float | None) -> str:
    if val is None or not math.isfinite(val) or val <= 0.0:
        return "-"
    if val >= 1000.0:
        return f"{val:,.2f}"
    if val >= 1.0:
        return f"{val:.4f}"
    return f"{val:.6f}"


def _execution_label(policy: ExecutionPolicy) -> str:
    if policy is ExecutionPolicy.OBSERVE_ONLY:
        return "仅观察-未下单"
    return "待人工审批"


def _activity_priority(activity: WickActivityLevel) -> int:
    if activity is WickActivityLevel.MARKET_PANIC_SPIKE:
        return 3
    if activity is WickActivityLevel.CROSS_VENUE_SPIKE:
        return 2
    if activity is WickActivityLevel.ISOLATED_PROBE:
        return 1
    return 0


def build_wick_opportunity_message(
    candidates: list[OpportunityCandidate],
    *,
    execution_policy: ExecutionPolicy,
    env_mode: NotificationEnvMode,
    disable_emoji: bool = True,
) -> dict[str, Any]:
    """Build a structured, plain-Chinese, zero-emoji ``RPCWickOpportunityMsg``."""
    ordered = sorted(
        candidates,
        key=lambda c: (_activity_priority(c.activity), c.own_wick_dd, c.symbol),
        reverse=True,
    )
    primary = ordered[0]
    symbols = [c.symbol for c in ordered]
    is_basket = len(ordered) > 1
    exec_label = _execution_label(execution_policy)
    act_label = _ACTIVITY_LABELS.get(primary.activity, primary.activity.value)
    gate_label = _GATE_LABELS.get(primary.gate_reason, primary.gate_reason.value)

    if is_basket:
        pair_label = f"{primary.symbol} 等 {len(ordered)} 币"
        raw_title = f"{act_label}机会 ({pair_label})"
    else:
        pair_label = primary.symbol
        raw_title = f"{act_label}机会 · {primary.symbol}"
    title = prefix_notification_env_tag(raw_title, env_mode)

    breadth_str = (
        f"{primary.basket_dropping}/{primary.basket_total} "
        f"({primary.basket_breadth * 100.0:.0f}%)"
        if (primary.basket_total > 0 and primary.basket_breadth is not None)
        else "-"
    )
    rho_str = (
        f"{primary.rho_venue:.2f}"
        if (primary.rho_venue is not None and math.isfinite(primary.rho_venue))
        else "-"
    )

    if is_basket:
        summary = (
            f"执行策略: {exec_label} | {len(ordered)} 个币同步插针 "
            f"(全市场同跌 {breadth_str}), 最大跌幅 "
            f"{primary.symbol} {_fmt_pct(primary.own_wick_dd)}。"
        )
    else:
        limit_part = (
            f", 理论接针价 {_fmt_price(primary.suggested_limit_price)}"
            if primary.suggested_limit_price is not None
            else ""
        )
        summary = (
            f"执行策略: {exec_label} | {primary.symbol} 出现{act_label}, "
            f"本所跌幅 {_fmt_pct(primary.own_wick_dd)} (OKX {_fmt_pct(primary.ref_wick_dd)}, "
            f"跨所同步度 {rho_str}), 全市场同跌 {breadth_str}{limit_part}。"
        )

    lines: list[str] = [
        title,
        f"执行策略: {exec_label}",
        f"事件定性: {act_label} | 风控门控: {gate_label}",
        f"全市场下跌广度: {breadth_str}",
    ]
    for item in ordered[:6]:
        item_act = _ACTIVITY_LABELS.get(item.activity, item.activity.value)
        item_gate = _GATE_LABELS.get(item.gate_reason, item.gate_reason.value)
        line = (
            f"- {item.symbol} [{item_act}]: 本所 {_fmt_pct(item.own_wick_dd)} "
            f"(z={item.own_wick_z:.2f}), OKX {_fmt_pct(item.ref_wick_dd)}, "
            f"现价 {_fmt_price(item.own_price or item.ref_price)}, "
            f"理论接针价 {_fmt_price(item.suggested_limit_price)}, 门控: {item_gate}"
        )
        lines.append(line)
    if len(ordered) > 6:
        lines.append(f"- 其余 {len(ordered) - 6} 个币种请前往 Web UI 实时接针页查看。")

    body = "\n".join(lines)
    if disable_emoji:
        title = strip_emojis(title)
        summary = strip_emojis(summary)
        body = strip_emojis(body)

    return {
        "type": RPCMessageType.WICK_OPPORTUNITY,
        "pair": pair_label,
        "symbols": symbols,
        "activity": primary.activity.value,
        "activity_label": act_label,
        "execution_policy": execution_policy.value,
        "execution_label": exec_label,
        "env_mode": env_mode.value,
        "own_wick_dd": float(primary.own_wick_dd),
        "ref_wick_dd": float(primary.ref_wick_dd) if primary.ref_wick_dd is not None else None,
        "own_wick_z": float(primary.own_wick_z),
        "rho_venue": float(primary.rho_venue) if primary.rho_venue is not None else None,
        "basket_dropping": int(primary.basket_dropping),
        "basket_total": int(primary.basket_total),
        "basket_breadth": (
            float(primary.basket_breadth) if primary.basket_breadth is not None else None
        ),
        "ref_price": float(primary.own_price or primary.ref_price)
        if (primary.own_price or primary.ref_price) is not None
        else None,
        "suggested_limit_price": (
            float(primary.suggested_limit_price)
            if primary.suggested_limit_price is not None
            else None
        ),
        "gate_reason": primary.gate_reason.value,
        "gate_label": gate_label,
        "title": title,
        "summary": summary,
        "msg": body,
    }


def build_sample_wick_opportunity_msg(
    *,
    bot_name: str = "",
    disable_emoji: bool = True,
) -> dict[str, Any]:
    """Build a synthetic ``[测试模式]`` sample opportunity payload for channel test endpoints."""
    now_candle_ms = (int(time.time() * 1000) // 60_000) * 60_000
    samples = [
        OpportunityCandidate(
            symbol="BTC/USDT",
            activity=WickActivityLevel.MARKET_PANIC_SPIKE,
            candle_ts_ms=now_candle_ms,
            own_price=92450.0,
            ref_price=92480.0,
            own_wick_dd=0.0215,
            ref_wick_dd=0.0204,
            own_wick_z=4.25,
            rho_venue=0.95,
            basket_dropping=3,
            basket_total=3,
            basket_breadth=1.0,
            gate_reason=GateReason.COLD_START,
            suggested_limit_price=90600.0,
            tier=0,
            is_new_spike=True,
        ),
        OpportunityCandidate(
            symbol="ETH/USDT",
            activity=WickActivityLevel.MARKET_PANIC_SPIKE,
            candle_ts_ms=now_candle_ms,
            own_price=3180.0,
            ref_price=3182.0,
            own_wick_dd=0.0260,
            ref_wick_dd=0.0248,
            own_wick_z=4.60,
            rho_venue=0.95,
            basket_dropping=3,
            basket_total=3,
            basket_breadth=1.0,
            gate_reason=GateReason.COLD_START,
            suggested_limit_price=3095.0,
            tier=0,
            is_new_spike=True,
        ),
    ]
    msg = build_wick_opportunity_message(
        samples,
        execution_policy=ExecutionPolicy.OBSERVE_ONLY,
        env_mode=NotificationEnvMode.TEST,
        disable_emoji=disable_emoji,
    )
    if bot_name:
        msg["bot_name"] = bot_name
    return msg


class WickOpportunityNotifier:
    """Stateful, non-blocking bypass dispatcher with candle dedup, cooldown, and coalescing."""

    def __init__(
        self,
        *,
        config: dict[str, Any],
        execution_policy: ExecutionPolicy,
        rpc_manager: Any | None = None,
    ) -> None:
        self._config = config
        self._execution_policy = execution_policy
        self._rpc_manager = rpc_manager
        self._lock = threading.Lock()
        self._last_sent_ts_by_symbol: dict[str, int] = {}
        self._last_candle_ts_by_symbol: dict[str, int] = {}
        self._sent_count = 0
        self._suppressed_count = 0
        self._error_count = 0
        self._last_sent_ts_ms: int | None = None

    def set_rpc_manager(self, rpc_manager: Any | None) -> None:
        with self._lock:
            self._rpc_manager = rpc_manager

    def snapshot_stats(self) -> dict[str, Any]:
        with self._lock:
            policy = parse_wick_opportunity_policy(self._config)
            return {
                "enabled": self._rpc_manager is not None,
                "level": policy.level.value,
                "cooldown_sec": policy.cooldown_sec,
                "notify_in_observe_only": policy.notify_in_observe_only,
                "sent_count": self._sent_count,
                "suppressed_count": self._suppressed_count,
                "error_count": self._error_count,
                "last_sent_ts_ms": self._last_sent_ts_ms,
            }

    def process_tick(
        self,
        candidates: list[OpportunityCandidate],
        *,
        ts_ms: int,
    ) -> DispatchDecision:
        """Evaluate candidates for this tick and enqueue at most one coalesced RPC message."""
        if not candidates:
            return DispatchDecision(OpportunityDispatchOutcome.SUPPRESSED_EMPTY)

        policy = parse_wick_opportunity_policy(self._config)
        if (
            self._execution_policy is ExecutionPolicy.OBSERVE_ONLY
            and not policy.notify_in_observe_only
        ):
            with self._lock:
                self._suppressed_count += len(candidates)
            return DispatchDecision(OpportunityDispatchOutcome.SUPPRESSED_OBSERVE_ONLY)

        matching = [c for c in candidates if evaluate_candidate_matches_policy(c, policy)]
        if not matching:
            with self._lock:
                self._suppressed_count += len(candidates)
            return DispatchDecision(OpportunityDispatchOutcome.SUPPRESSED_BY_POLICY)

        cooldown_ms = policy.cooldown_sec * 1000
        ready: list[OpportunityCandidate] = []
        dup_candle_hits = 0
        cooldown_hits = 0

        with self._lock:
            rpc = self._rpc_manager
            if rpc is None:
                self._suppressed_count += len(matching)
                return DispatchDecision(OpportunityDispatchOutcome.NO_DISPATCHER)

            for cand in matching:
                prev_candle = self._last_candle_ts_by_symbol.get(cand.symbol)
                if prev_candle is not None and cand.candle_ts_ms <= prev_candle:
                    dup_candle_hits += 1
                    continue
                prev_sent = self._last_sent_ts_by_symbol.get(cand.symbol)
                if prev_sent is not None and (ts_ms - prev_sent) < cooldown_ms:
                    cooldown_hits += 1
                    continue
                ready.append(cand)

            if not ready:
                self._suppressed_count += dup_candle_hits + cooldown_hits
                outcome = (
                    OpportunityDispatchOutcome.SUPPRESSED_BY_COOLDOWN
                    if cooldown_hits > 0
                    else OpportunityDispatchOutcome.SUPPRESSED_DUPLICATE_CANDLE
                )
                return DispatchDecision(outcome)

            for cand in ready:
                self._last_sent_ts_by_symbol[cand.symbol] = ts_ms
                self._last_candle_ts_by_symbol[cand.symbol] = cand.candle_ts_ms

        env_mode = resolve_notification_env_mode(self._config)
        disable_emoji = resolve_global_disable_emoji(self._config)
        payload = build_wick_opportunity_message(
            ready,
            execution_policy=self._execution_policy,
            env_mode=env_mode,
            disable_emoji=disable_emoji,
        )
        outcome = (
            OpportunityDispatchOutcome.SEND_BASKET_COALESCED
            if len(ready) > 1
            else OpportunityDispatchOutcome.SEND_SINGLE
        )

        try:
            rpc.send_msg(payload)
            with self._lock:
                self._sent_count += 1
                self._suppressed_count += dup_candle_hits + cooldown_hits
                self._last_sent_ts_ms = ts_ms
        except Exception:
            logger.warning(
                "WickCatch bypass opportunity dispatch failed; trading hot path unaffected.",
                exc_info=True,
            )
            with self._lock:
                self._error_count += 1

        return DispatchDecision(
            outcome=outcome,
            sent_symbols=tuple(c.symbol for c in ready),
            payload=payload,
        )
