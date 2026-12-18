"""Human-in-the-Loop Manual Approval Gate & 4-Tier Position Sizing Authority (Zero Emoji)."""

from __future__ import annotations

import logging
import math
import secrets
from collections import deque
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from threading import RLock
from typing import TYPE_CHECKING, Any, Literal

from freqtrade.constants import Config
from freqtrade.enums import RPCMessageType, SignalDirection
from freqtrade.llm.council import DEFAULT_MAX_ENTRY_DRIFT_BPS, check_entry_drift_bps
from freqtrade.persistence import Trade
from freqtrade.rpc.brief_protocol import (
    DEFAULT_TRADABLE_SAFETY_RATIO,
    PENTAGON_COLOR_ALERT,
    PENTAGON_COLOR_EXIT,
    PENTAGON_COLOR_LONG,
    PENTAGON_COLOR_SHORT,
    PENTAGON_COLOR_SYSTEM,
    POSITION_TIERS,
    VALID_POSITION_FRACTIONS,
    BriefMetric,
    DecisionBriefPayload,
    RetreatPlan,
    _calc_stop_margin_loss_ratio,
    build_decision_brief,
    build_default_retreat_plan,
    build_discord_brief_components,
    build_telegram_brief_buttons,
    ceil_usdt,
    compute_min_executable_option,
    compute_sizing_options,
    contains_emoji,
    format_discord_pentagon_embed,
    format_discord_pentagon_event_embed,
    format_local_datetime,
    format_pentagon_brief,
    format_pentagon_brief_sections,
    format_pentagon_notification,
    format_telegram_pentagon_brief,
    render_discord_brief_embed,
    render_plain_brief,
    render_telegram_brief,
    render_telegram_pentagon_event,
    strip_emojis,
    translate_trading_term,
)


if TYPE_CHECKING:
    from freqtrade.rpc.rpc_manager import RPCManager


logger = logging.getLogger(__name__)

__all__ = [
    "BriefMetric",
    "DecisionBriefPayload",
    "PENTAGON_COLOR_ALERT",
    "PENTAGON_COLOR_EXIT",
    "PENTAGON_COLOR_LONG",
    "PENTAGON_COLOR_SHORT",
    "PENTAGON_COLOR_SYSTEM",
    "POSITION_TIERS",
    "PendingSignal",
    "RetreatPlan",
    "SignalApprovalManager",
    "VALID_POSITION_FRACTIONS",
    "build_decision_brief",
    "build_default_retreat_plan",
    "build_discord_brief_components",
    "build_telegram_brief_buttons",
    "ceil_usdt",
    "compute_min_executable_option",
    "compute_sizing_options",
    "contains_emoji",
    "format_discord_pentagon_embed",
    "format_discord_pentagon_event_embed",
    "format_local_datetime",
    "format_pentagon_brief",
    "format_pentagon_brief_sections",
    "format_pentagon_notification",
    "format_telegram_pentagon_brief",
    "is_min_size_token",
    "parse_callback_fraction",
    "parse_position_size_arg",
    "render_discord_brief_embed",
    "render_plain_brief",
    "render_telegram_brief",
    "render_telegram_pentagon_event",
    "resolve_pair_min_notional",
    "resolve_tradable_margin",
    "strip_emojis",
    "translate_trading_term",
]

DEFAULT_APPROVAL_TTL_SECS = 300
DEFAULT_APPROVAL_COOLDOWN_SECS = 300
MIN_APPROVAL_SECS = 30
MAX_APPROVAL_SECS = 3600
MAX_RECENT_SIGNALS = 30
DEFAULT_TOKEN_TTL_SECS = 60

_POSITION_FRACTION_ALIASES: dict[str, float] = {
    "100%": 1.0,
    "all": 1.0,
    "full": 1.0,
    "1/1": 1.0,
    "全仓": 1.0,
    "75%": 0.75,
    "3/4": 0.75,
    "4/3": 0.75,
    "3/4仓": 0.75,
    "50%": 0.5,
    "1/2": 0.5,
    "half": 0.5,
    "半仓": 0.5,
    "25%": 0.25,
    "1/4": 0.25,
    "quarter": 0.25,
    "1/4仓": 0.25,
}

_PCT_CALLBACK_TO_FRACTION: dict[str, float] = {
    "100": 1.0,
    "75": 0.75,
    "50": 0.5,
    "25": 0.25,
}

_MIN_SIZE_TOKENS: frozenset[str] = frozenset({"min", "minimum", "最小", "最小仓", "最小可下"})


def is_min_size_token(raw: str | None) -> bool:
    """Return True if `raw` selects the pair's minimum executable stake floor."""
    if not raw:
        return False
    return str(raw).strip().lower() in _MIN_SIZE_TOKENS


def _safe_pos_float(value: Any, *, allow_str: bool = False) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if not isinstance(value, (int, float)) and not (allow_str and isinstance(value, str)):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if math.isfinite(parsed) and parsed > 0:
        return parsed
    return None


def resolve_tradable_margin(
    wallets: Any,
    config: Config | dict[str, Any],
    *,
    safety_ratio: float = DEFAULT_TRADABLE_SAFETY_RATIO,
    fallback: float = 0.0,
) -> float:
    """Resolve live tradable margin capped by both safety cushion and available_stake_amount."""
    eff_safety = min(DEFAULT_TRADABLE_SAFETY_RATIO, max(0.1, float(safety_ratio)))
    if wallets is not None:
        stake_currency = str(config.get("stake_currency", "USDT"))
        live_free: float | None = None
        try:
            live_free = _safe_pos_float(wallets.get_free(stake_currency))
        except Exception:
            logger.debug("Could not read live free margin from wallets", exc_info=True)

        avail_stake: float | None = None
        get_avail = getattr(wallets, "get_available_stake_amount", None)
        if callable(get_avail):
            try:
                avail_stake = _safe_pos_float(get_avail())
            except Exception:
                logger.debug("Could not read available stake amount", exc_info=True)

        if live_free is not None and avail_stake is not None:
            return min(live_free * eff_safety, avail_stake)
        if live_free is not None:
            return live_free * eff_safety
        if avail_stake is not None:
            return avail_stake
    return max(0.0, float(fallback or 0.0)) * eff_safety


def _resolve_amount_step(exchange: Any, pair: str, market: dict[str, Any]) -> float | None:
    get_prec = getattr(exchange, "get_precision_amount", None)
    raw_prec = None
    if callable(get_prec):
        try:
            raw_prec = get_prec(pair)
        except Exception:
            raw_prec = None
    if raw_prec is None:
        precision = market.get("precision")
        if isinstance(precision, dict):
            raw_prec = precision.get("amount")
    prec_val = _safe_pos_float(raw_prec)
    if prec_val is None:
        return None
    # CCXT precisionMode: TICK_SIZE=4, DECIMAL_PLACES=2
    prec_mode = getattr(exchange, "precisionMode", None)
    if prec_mode == 2 and prec_val >= 1 and float(int(prec_val)) == prec_val:
        return 10.0 ** (-int(prec_val))
    if prec_mode == 4 or prec_val < 1.0:
        return prec_val
    if float(int(prec_val)) == prec_val and prec_val <= 12:
        return 10.0 ** (-int(prec_val))
    return prec_val


def _resolve_step_floor_notional(
    exchange: Any,
    pair: str,
    market: dict[str, Any],
    *,
    base_notional: float,
    raw_cost_min: float,
    price: float,
    contract_size: float,
) -> float | None:
    """Guard against coarse lot precision truncating notional below raw_cost_min."""
    amt_to_prec = getattr(exchange, "amount_to_precision", None)
    if raw_cost_min <= 0 or price <= 0 or not callable(amt_to_prec):
        return None
    try:
        raw_contracts = base_notional / (price * contract_size)
        prec_contracts = _safe_pos_float(amt_to_prec(pair, raw_contracts))
        if (
            prec_contracts is not None
            and (prec_contracts * contract_size * price) + 1e-9 >= raw_cost_min
        ):
            return None
        step = _resolve_amount_step(exchange, pair, market)
        if step is None or step <= 0:
            return None
        min_contracts = math.ceil((raw_cost_min / (price * contract_size)) / step - 1e-9) * step
        step_notional = min_contracts * contract_size * price
        ex_cfg = getattr(exchange, "_config", None)
        reserve = 1.0 + float(
            ex_cfg.get("amount_reserve_percent", 0.05) if isinstance(ex_cfg, dict) else 0.05
        )
        return step_notional * reserve
    except Exception:
        logger.debug("Could not check amount precision floor for %s", pair, exc_info=True)
        return None


def resolve_pair_min_notional(
    exchange: Any,
    pair: str,
    *,
    ref_price: float = 0.0,
    leverage: float = 1.0,
    stoploss: float = 0.0,
    fallback: float = 0.0,
) -> float:
    """Compute effective minimum executable notional across all exchange & Freqtrade constraints.

    Unifies:
    1. Exchange `limits.cost.min` (min quote notional),
    2. Exchange `limits.amount.min * contractSize * ref_price` (min lot size),
    3. Freqtrade `exchange.get_min_pair_stake_amount(pair, ref_price, stoploss, leverage)`
       (includes `amount_reserve_percent` and stoploss reserve so `execute_entry` never rejects),
    4. Contract step-size truncation floor so `amount_to_precision(qty) * ref_price >= cost.min`.
    """
    eff_lev = max(1.0, float(leverage or 1.0))
    price = _safe_pos_float(ref_price) or 0.0
    sl_val = (
        float(stoploss) if isinstance(stoploss, (int, float)) and math.isfinite(stoploss) else 0.0
    )

    candidates: list[float] = []
    raw_cost_min = 0.0
    markets = getattr(exchange, "markets", None)
    market = markets.get(pair) if isinstance(markets, dict) else None

    if isinstance(market, dict):
        contract_size = _safe_pos_float(market.get("contractSize"), allow_str=True) or 1.0
        limits = market.get("limits")
        if isinstance(limits, dict):
            cost_lim = limits.get("cost")
            c_min = _safe_pos_float(
                cost_lim.get("min") if isinstance(cost_lim, dict) else None,
                allow_str=True,
            )
            if c_min is not None:
                raw_cost_min = c_min
                candidates.append(c_min)
            a_min = (
                _safe_pos_float(
                    (limits.get("amount") or {}).get("min")
                    if isinstance(limits.get("amount"), dict)
                    else None,
                    allow_str=True,
                )
                if price > 0
                else None
            )
            if a_min is not None:
                candidates.append(a_min * contract_size * price)

        get_min_stake = getattr(exchange, "get_min_pair_stake_amount", None)
        if callable(get_min_stake) and price > 0:
            try:
                ft_min_stake = _safe_pos_float(get_min_stake(pair, price, sl_val, eff_lev))
                if ft_min_stake is not None:
                    candidates.append(ft_min_stake * eff_lev)
            except Exception:
                logger.debug(
                    "Could not query get_min_pair_stake_amount for %s", pair, exc_info=True
                )

        if candidates:
            step_floor = _resolve_step_floor_notional(
                exchange,
                pair,
                market,
                base_notional=max(candidates),
                raw_cost_min=raw_cost_min,
                price=price,
                contract_size=contract_size,
            )
            if step_floor is not None:
                candidates.append(step_floor)

    if candidates:
        return ceil_usdt(max(candidates))
    return max(0.0, float(fallback or 0.0))


def parse_position_size_arg(raw: str) -> tuple[float | None, float | None]:
    """Parse `/approve SIG-XXXX <arg>` into `(position_fraction, stake_amount_usdt)`.

    Accepts tier aliases (`100%`, `75%`, `50%`, `25%`, `all`, `3/4`, `4/3`, `1/2`, `1/4`)
    or a positive numeric USDT stake amount.
    """
    cleaned = str(raw or "").strip().lower()
    if not cleaned:
        return None, None
    if cleaned in _POSITION_FRACTION_ALIASES:
        return _POSITION_FRACTION_ALIASES[cleaned], None
    try:
        amount = float(cleaned)
    except ValueError as exc:
        raise ValueError(
            "仓位参数无效, 请使用 100%/75%/50%/25%/all/3/4/1/2/1/4 或正数 USDT 金额。"
        ) from exc
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError("下单保证金必须为大于 0 的有限数值。")
    return None, amount


def parse_callback_fraction(pct_token: str | None) -> float | None:
    """Parse callback suffix (`100` / `75` / `50` / `25`) to position fraction."""
    if not pct_token:
        return None
    return _PCT_CALLBACK_TO_FRACTION.get(pct_token.strip())


def _fmt_usdt(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return "N/A"
    return f"{value:.2f} USDT"


def _clamp_secs(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(MIN_APPROVAL_SECS, min(MAX_APPROVAL_SECS, parsed))


@dataclass
class PendingSignal:
    """Signal awaiting explicit human operator approval before any exchange order is created."""

    id: str
    kind: Literal["entry", "exit", "cancel"]
    pair: str
    side: str
    trade_id: int | None
    ref_price: float
    stake_amount: float
    leverage: float
    notional: float
    stoploss_price: float | None
    take_profit_price: float | None
    timeframe: str
    entry_tag: str
    confidence: float | None
    risk_scale: float | None
    reasoning: str
    trace_id: str
    ta_summary: str
    account_summary: str
    risk_note: str
    brief_text: str
    created_at: datetime
    expires_at: datetime
    available_margin: float = 0.0
    min_notional: float = 0.0
    sizing_options: list[dict[str, Any]] = field(default_factory=list)
    strategy_name: str = ""
    situation_metrics: list[BriefMetric] = field(default_factory=list)
    assessment_points: list[str] = field(default_factory=list)
    risk_warnings: list[str] = field(default_factory=list)
    retreat_plan: RetreatPlan | None = None
    bluf: str = ""
    status: str = "pending"
    decision_note: str = ""
    decision_channel: Literal["web", "discord", "telegram", "system"] | None = None
    decided_at: datetime | None = None
    executed_trade_id: int | None = None
    run_id: str | None = None
    binding_epoch: int = 0
    limit_price: float | None = None

    def ttl_remaining_secs(self, now: datetime | None = None) -> int:
        if self.status != "pending":
            return 0
        ref = now or datetime.now(UTC)
        return max(0, int((self.expires_at - ref).total_seconds()))

    def to_brief_payload(self) -> DecisionBriefPayload:
        ttl_secs = max(1, int((self.expires_at - self.created_at).total_seconds()))
        return build_decision_brief(
            strategy_name=self.strategy_name or "Strategy",
            signal_id=self.id,
            kind=self.kind,
            pair=self.pair,
            side=self.side,
            timeframe=self.timeframe,
            ref_price=self.ref_price,
            leverage=self.leverage,
            stake_amount=self.stake_amount,
            notional=self.notional,
            available_margin=self.available_margin,
            min_notional=self.min_notional,
            stoploss_price=self.stoploss_price,
            take_profit_price=self.take_profit_price,
            ttl_secs=ttl_secs,
            expires_at=self.expires_at,
            created_at=self.created_at,
            trade_id=self.trade_id,
            entry_tag=self.entry_tag,
            confidence=self.confidence,
            risk_scale=self.risk_scale,
            trace_id=self.trace_id,
            bluf=self.bluf,
            sizing_options=self.sizing_options,
            situation_metrics=self.situation_metrics,
            assessment_points=self.assessment_points,
            risk_warnings=self.risk_warnings,
            retreat_plan=self.retreat_plan,
        )

    def to_dict(self, now: datetime | None = None) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "pair": self.pair,
            "side": self.side,
            "trade_id": self.trade_id,
            "ref_price": self.ref_price,
            "stake_amount": self.stake_amount,
            "leverage": self.leverage,
            "notional": self.notional,
            "stoploss_price": self.stoploss_price,
            "take_profit_price": self.take_profit_price,
            "timeframe": self.timeframe,
            "entry_tag": self.entry_tag,
            "confidence": self.confidence,
            "risk_scale": self.risk_scale,
            "reasoning": self.reasoning,
            "trace_id": self.trace_id,
            "ta_summary": self.ta_summary,
            "account_summary": self.account_summary,
            "risk_note": self.risk_note,
            "brief_text": self.brief_text,
            "created_at": self.created_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "ttl_remaining_secs": self.ttl_remaining_secs(now),
            "available_margin": self.available_margin,
            "min_notional": self.min_notional,
            "sizing_options": [dict(opt) for opt in self.sizing_options],
            "retreat_plan": self.retreat_plan.to_dict() if self.retreat_plan is not None else None,
            "bluf": self.bluf,
            "strategy_name": self.strategy_name,
            "status": self.status,
            "decision_note": self.decision_note,
            "decision_channel": self.decision_channel,
            "decided_at": self.decided_at.isoformat() if self.decided_at is not None else None,
            "executed_trade_id": self.executed_trade_id,
            "limit_price": self.limit_price,
        }


@dataclass(frozen=True)
class _ForceEntryPermit:
    permit_id: str
    pair: str
    side: str
    expires_at: datetime


@dataclass(frozen=True)
class _ForceExitPermit:
    permit_id: str
    trade_id: int
    expires_at: datetime
    run_id: str | None = None
    trace_id: str | None = None


@dataclass(frozen=True)
class _AuthorizedToken:
    token: str
    signal_id: str
    kind: Literal["entry", "exit", "cancel"]
    pair: str
    side: str
    trade_id: int | None
    expires_at: datetime


class SignalApprovalManager:
    """Thread-safe Human-in-the-Loop approval queue and one-time execution token authority."""

    def __init__(self, config: Config, rpc_manager: RPCManager | None = None) -> None:
        self._config = config
        self._rpc_manager: RPCManager | None = rpc_manager
        self._lock = RLock()
        self._pending: dict[str, PendingSignal] = {}
        self._executing: dict[str, PendingSignal] = {}
        self._recent: deque[PendingSignal] = deque(maxlen=MAX_RECENT_SIGNALS)
        self._cooldowns: dict[tuple[str, str, str], datetime] = {}
        self._authorized_tokens: dict[str, _AuthorizedToken] = {}
        self._authorized_exit_trades: dict[int, str] = {}
        self._force_entry_permits: dict[str, _ForceEntryPermit] = {}
        self._force_exit_permits: dict[str, _ForceExitPermit] = {}
        self._on_signal_submitted: Callable[[str, str], None] | None = None
        self._on_signal_terminal: Callable[[str, str, str | None], None] | None = None
        self._listeners: list[Callable[[PendingSignal, str], None]] = []

    @property
    def max_entry_drift_bps(self) -> float:
        raw = self._config.get("llm", {}).get("max_entry_drift_bps", DEFAULT_MAX_ENTRY_DRIFT_BPS)
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return DEFAULT_MAX_ENTRY_DRIFT_BPS
        return val if math.isfinite(val) and val >= 0.0 else DEFAULT_MAX_ENTRY_DRIFT_BPS

    def attach_decision_run_callbacks(
        self,
        *,
        on_submitted: Callable[[str, str], None] | None = None,
        on_terminal: Callable[[str, str, str | None], None] | None = None,
    ) -> None:
        """Register callbacks syncing approval lifecycle into LLM decision_runs."""
        with self._lock:
            self._on_signal_submitted = on_submitted
            self._on_signal_terminal = on_terminal

    def add_status_listener(self, listener: Callable[[PendingSignal, str], None]) -> None:
        """Register an additive observer called on every approval transition (outside locks)."""
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def remove_status_listener(self, listener: Callable[[PendingSignal, str], None]) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def _emit_status(self, signals: list[PendingSignal], status: str) -> None:
        if not signals:
            return
        with self._lock:
            listeners = list(self._listeners)
        for sig in signals:
            for listener in listeners:
                try:
                    listener(sig, status)
                except Exception:
                    logger.debug(
                        "Approval status listener failed for %s (%s)", sig.id, status, exc_info=True
                    )

    def _notify_submitted(self, signal: PendingSignal) -> None:
        self._emit_status([signal], "pending")
        if not signal.run_id:
            return
        with self._lock:
            cb = self._on_signal_submitted
        if cb is None:
            return
        try:
            cb(signal.run_id, signal.id)
        except Exception:
            logger.debug("Approval on_submitted callback failed for %s", signal.id, exc_info=True)

    def _notify_terminal_many(self, signals: list[PendingSignal], human_decision: str) -> None:
        if not signals:
            return
        self._emit_status(signals, human_decision)
        with self._lock:
            cb = self._on_signal_terminal
        if cb is None:
            return
        for sig in signals:
            if not sig.run_id and not sig.id:
                continue
            try:
                cb(sig.run_id or "", human_decision, sig.id)
            except Exception:
                logger.debug(
                    "Approval on_terminal callback failed for %s (%s)",
                    sig.id,
                    human_decision,
                    exc_info=True,
                )

    @property
    def enabled(self) -> bool:
        return bool(self._config.get("manual_approval_required", False))

    @property
    def ttl_secs(self) -> int:
        return _clamp_secs(self._config.get("approval_ttl_secs"), DEFAULT_APPROVAL_TTL_SECS)

    @property
    def cooldown_secs(self) -> int:
        return _clamp_secs(
            self._config.get("approval_cooldown_secs"), DEFAULT_APPROVAL_COOLDOWN_SECS
        )

    @property
    def tradable_safety_ratio(self) -> float:
        raw = self._config.get("tradable_balance_ratio", DEFAULT_TRADABLE_SAFETY_RATIO)
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return DEFAULT_TRADABLE_SAFETY_RATIO
        return min(DEFAULT_TRADABLE_SAFETY_RATIO, max(0.1, val))

    def attach_rpc_manager(self, rpc_manager: RPCManager | None) -> None:
        with self._lock:
            self._rpc_manager = rpc_manager

    def _exchange_floors_leverage(self, rpc: Any | None = None) -> bool:
        target_rpc = rpc if rpc is not None else self._rpc_manager
        inner_rpc = getattr(target_rpc, "_rpc", None)
        ft = getattr(target_rpc, "_freqtrade", None) or getattr(inner_rpc, "_freqtrade", None)
        exchange = getattr(ft, "exchange", None)
        ft_has = getattr(exchange, "_ft_has", None)
        if isinstance(ft_has, dict) and "floor_leverage" in ft_has:
            return ft_has.get("floor_leverage") is True
        ex_name = str(self._config.get("exchange", {}).get("name", "")).lower()
        trading_mode = str(self._config.get("trading_mode", "")).lower()
        return ex_name == "binance" and trading_mode == "futures"

    @staticmethod
    def _rebuild_retreat_for_leverage(
        retreat_plan: RetreatPlan | dict[str, Any],
        *,
        kind: Literal["entry", "exit", "cancel"],
        side: str,
        ref_price: float,
        stoploss_price: float | None,
        take_profit_price: float | None,
        leverage: float,
        timeframe: str,
        expires_at: datetime,
    ) -> RetreatPlan:
        base = (
            retreat_plan
            if isinstance(retreat_plan, RetreatPlan)
            else RetreatPlan.from_dict(retreat_plan)
        )
        return build_default_retreat_plan(
            kind=kind,
            side=side,
            ref_price=ref_price,
            stoploss_price=stoploss_price,
            take_profit_price=take_profit_price,
            leverage=leverage,
            timeframe=timeframe,
            expires_at=expires_at,
            invalidation_exit=base.invalidation_exit,
            profit_protection=base.profit_protection,
            time_and_fallback=base.time_and_fallback,
        )

    def _normalize_leverage(self, leverage: float, rpc: Any | None = None) -> float:
        raw = float(leverage) if leverage and math.isfinite(leverage) and leverage > 0 else 1.0
        raw = max(raw, 1.0)
        if self._exchange_floors_leverage(rpc):
            floored = max(1.0, float(math.floor(round(raw, 6))))
            if floored != raw:
                logger.info(
                    "Approval leverage normalized for integer-only exchange: %.4fx -> %.1fx",
                    raw,
                    floored,
                )
            return floored
        return raw

    def _generate_signal_id_locked(self) -> str:
        existing = (
            set(self._pending.keys()) | set(self._executing.keys()) | {s.id for s in self._recent}
        )
        for _ in range(64):
            candidate = f"SIG-{secrets.token_hex(2).upper()}"
            if candidate not in existing:
                return candidate
        return f"SIG-{secrets.token_hex(3).upper()}"

    def _expire_stale_locked(self, now: datetime | None = None) -> list[PendingSignal]:
        ref = now or datetime.now(UTC)
        expired: list[PendingSignal] = []
        for sig_id in list(self._pending.keys()):
            sig = self._pending[sig_id]
            if ref >= sig.expires_at:
                del self._pending[sig_id]
                sig.status = "expired"
                sig.decision_channel = "system"
                sig.decided_at = ref
                sig.decision_note = sig.decision_note or "TTL 超时自动作废"
                self._recent.append(sig)
                expired.append(sig)
                logger.info(
                    "Approval signal expired: id=%s kind=%s pair=%s side=%s trace_id=%s",
                    sig.id,
                    sig.kind,
                    sig.pair,
                    sig.side,
                    sig.trace_id or "-",
                )

        for tok in list(self._authorized_tokens.keys()):
            auth = self._authorized_tokens[tok]
            if ref >= auth.expires_at:
                del self._authorized_tokens[tok]
                if (
                    auth.trade_id is not None
                    and self._authorized_exit_trades.get(auth.trade_id) == tok
                ):
                    del self._authorized_exit_trades[auth.trade_id]

        for pid in list(self._force_entry_permits.keys()):
            if ref >= self._force_entry_permits[pid].expires_at:
                del self._force_entry_permits[pid]

        for pid in list(self._force_exit_permits.keys()):
            if ref >= self._force_exit_permits[pid].expires_at:
                del self._force_exit_permits[pid]

        for key in list(self._cooldowns.keys()):
            if ref >= self._cooldowns[key]:
                del self._cooldowns[key]

        return expired

    def _find_recent_locked(self, signal_id: str) -> PendingSignal | None:
        for sig in reversed(self._recent):
            if sig.id == signal_id:
                return sig
        return None

    def _broadcast(self, msg: dict[str, Any]) -> None:
        with self._lock:
            mgr = self._rpc_manager
        if mgr is None:
            return
        try:
            mgr.send_msg(msg)  # type: ignore[arg-type]
        except Exception:
            logger.exception("Failed to broadcast approval notification via RPCManager")

    def _resolve_live_tradable_margin(self, rpc: Any, fallback: float) -> float:
        """Compute live tradable margin with safety cushion, capped by available_stake_amount."""
        ft = getattr(rpc, "_freqtrade", None)
        wallets = getattr(ft, "wallets", None)
        return resolve_tradable_margin(
            wallets,
            self._config,
            safety_ratio=self.tradable_safety_ratio,
            fallback=fallback,
        )

    @staticmethod
    def _resolve_min_notional(
        rpc: Any,
        pair: str,
        fallback: float,
        *,
        ref_price: float = 0.0,
        leverage: float = 1.0,
    ) -> float:
        ft = getattr(rpc, "_freqtrade", None)
        exchange = getattr(ft, "exchange", None)
        strategy = getattr(ft, "strategy", None)
        stoploss = float(getattr(strategy, "stoploss", 0.0) or 0.0)
        return resolve_pair_min_notional(
            exchange,
            pair,
            ref_price=ref_price,
            leverage=leverage,
            stoploss=stoploss,
            fallback=fallback,
        )

    def submit_brief(
        self,
        brief: DecisionBriefPayload,
        *,
        min_notional: float = 0.0,
        run_id: str | None = None,
        binding_epoch: int = 0,
        limit_price: float | None = None,
        now: datetime | None = None,
    ) -> tuple[PendingSignal | None, bool]:
        """Submit a strategy-agnostic `DecisionBriefPayload` directly to the approval queue."""
        syn = brief.synthesize_legacy_summaries()
        return self.submit_signal(
            kind=brief.kind,
            pair=brief.pair,
            side=brief.side,
            ref_price=brief.ref_price,
            stake_amount=brief.stake_amount,
            leverage=brief.leverage,
            notional=brief.notional,
            trade_id=brief.trade_id,
            stoploss_price=brief.stoploss_price,
            take_profit_price=brief.take_profit_price,
            timeframe=brief.timeframe,
            entry_tag=brief.entry_tag,
            confidence=brief.confidence,
            risk_scale=brief.risk_scale,
            reasoning=syn["reasoning"],
            trace_id=brief.trace_id,
            ta_summary=syn["ta_summary"],
            account_summary=syn["account_summary"],
            risk_note=syn["risk_note"],
            available_margin=brief.available_margin,
            min_notional=min_notional,
            strategy_name=brief.strategy_name,
            situation_metrics=brief.situation_metrics,
            assessment_points=brief.assessment_points,
            risk_warnings=brief.risk_warnings,
            retreat_plan=brief.retreat_plan,
            bluf=brief.bluf,
            run_id=run_id,
            binding_epoch=binding_epoch,
            limit_price=limit_price,
            now=now,
        )

    def submit_signal(
        self,
        *,
        kind: Literal["entry", "exit", "cancel"],
        pair: str,
        side: str,
        ref_price: float,
        stake_amount: float = 0.0,
        leverage: float = 1.0,
        notional: float | None = None,
        trade_id: int | None = None,
        stoploss_price: float | None = None,
        take_profit_price: float | None = None,
        timeframe: str = "",
        entry_tag: str = "",
        confidence: float | None = None,
        risk_scale: float | None = None,
        reasoning: str = "",
        trace_id: str = "",
        ta_summary: str = "",
        account_summary: str = "",
        risk_note: str = "",
        available_margin: float = 0.0,
        min_notional: float = 0.0,
        strategy_name: str = "",
        situation_metrics: list[BriefMetric] | None = None,
        assessment_points: list[str] | None = None,
        risk_warnings: list[str] | None = None,
        retreat_plan: RetreatPlan | dict[str, Any] | None = None,
        bluf: str = "",
        run_id: str | None = None,
        binding_epoch: int = 0,
        limit_price: float | None = None,
        now: datetime | None = None,
    ) -> tuple[PendingSignal | None, bool]:
        """Submit a candidate signal for human approval.

        Deduplicates per (kind, pair, side) while an unexpired pending signal exists
        or while within `approval_cooldown_secs`. Returns `(signal, created)`.
        """
        ref = now or datetime.now(UTC)
        norm_side = side.lower()
        dedup_key = (kind, pair, norm_side)
        expired: list[PendingSignal] = []

        with self._lock:
            expired = self._expire_stale_locked(ref)

            for existing in self._pending.values():
                if (existing.kind, existing.pair, existing.side) == dedup_key:
                    logger.debug(
                        "Approval submit deduplicated (pending): existing=%s kind=%s pair=%s "
                        "side=%s ttl_rem=%ds",
                        existing.id,
                        kind,
                        pair,
                        norm_side,
                        existing.ttl_remaining_secs(ref),
                    )
                    res_existing: PendingSignal | None = existing
                    break
            else:
                res_existing = None

            if res_existing is None:
                for inflight in self._executing.values():
                    if (inflight.kind, inflight.pair, inflight.side) == dedup_key:
                        logger.debug(
                            "Approval submit deduplicated (executing): existing=%s kind=%s pair=%s "
                            "side=%s",
                            inflight.id,
                            kind,
                            pair,
                            norm_side,
                        )
                        res_existing = inflight
                        break

            if res_existing is not None:
                result_signal: PendingSignal | None = res_existing
                created = False
                payload = None
            else:
                cooldown_until = self._cooldowns.get(dedup_key)
                if cooldown_until is not None and ref < cooldown_until:
                    rem = max(0, int((cooldown_until - ref).total_seconds()))
                    logger.debug(
                        "Approval submit suppressed (cooldown): kind=%s pair=%s side=%s "
                        "cooldown_rem=%ds",
                        kind,
                        pair,
                        norm_side,
                        rem,
                    )
                    result_signal = None
                    created = False
                    payload = None
                else:
                    sig_id = self._generate_signal_id_locked()
                    ttl = self.ttl_secs
                    expires_at = ref + timedelta(seconds=ttl)
                    raw_leverage = (
                        max(1.0, float(leverage))
                        if leverage and math.isfinite(leverage) and leverage > 0
                        else 1.0
                    )
                    eff_leverage = self._normalize_leverage(raw_leverage)
                    lev_changed = not math.isclose(
                        eff_leverage, raw_leverage, rel_tol=0.0, abs_tol=1e-9
                    )
                    eff_stake = float(stake_amount) if stake_amount and stake_amount > 0 else 0.0
                    eff_notional = (
                        round(eff_stake * eff_leverage, 4)
                        if (notional is None or (kind == "entry" and lev_changed and eff_stake > 0))
                        else float(notional)
                    )
                    resolved_tf = timeframe or str(self._config.get("timeframe", ""))
                    eff_retreat_plan = (
                        self._rebuild_retreat_for_leverage(
                            retreat_plan,
                            kind=kind,
                            side=norm_side,
                            ref_price=float(ref_price),
                            stoploss_price=stoploss_price,
                            take_profit_price=take_profit_price,
                            leverage=eff_leverage,
                            timeframe=resolved_tf or "-",
                            expires_at=expires_at,
                        )
                        if (lev_changed and retreat_plan is not None)
                        else retreat_plan
                    )
                    eff_avail = (
                        float(available_margin)
                        if available_margin and available_margin > 0
                        else eff_stake
                    )
                    eff_min_cost = max(0.0, float(min_notional or 0.0))

                    strat_label = strategy_name or str(self._config.get("strategy", "Strategy"))
                    brief_payload = build_decision_brief(
                        strategy_name=strat_label,
                        signal_id=sig_id,
                        kind=kind,
                        pair=pair,
                        side=norm_side,
                        timeframe=resolved_tf,
                        ref_price=float(ref_price),
                        leverage=eff_leverage,
                        stake_amount=eff_stake,
                        notional=eff_notional,
                        available_margin=eff_avail,
                        min_notional=eff_min_cost,
                        tradable_ratio=self.tradable_safety_ratio,
                        stoploss_price=stoploss_price,
                        take_profit_price=take_profit_price,
                        ttl_secs=ttl,
                        expires_at=expires_at,
                        created_at=ref,
                        trade_id=trade_id,
                        entry_tag=entry_tag,
                        confidence=confidence,
                        risk_scale=risk_scale,
                        trace_id=trace_id,
                        bluf=bluf,
                        situation_metrics=situation_metrics,
                        assessment_points=assessment_points,
                        risk_warnings=risk_warnings,
                        retreat_plan=eff_retreat_plan,
                    )
                    syn = brief_payload.synthesize_legacy_summaries()

                    signal = PendingSignal(
                        id=sig_id,
                        kind=kind,
                        pair=brief_payload.pair,
                        side=norm_side,
                        trade_id=trade_id,
                        ref_price=float(ref_price),
                        stake_amount=eff_stake,
                        leverage=eff_leverage,
                        notional=eff_notional,
                        stoploss_price=brief_payload.stoploss_price,
                        take_profit_price=brief_payload.take_profit_price,
                        timeframe=brief_payload.timeframe,
                        entry_tag=brief_payload.entry_tag,
                        confidence=brief_payload.confidence,
                        risk_scale=brief_payload.risk_scale,
                        reasoning=reasoning or syn["reasoning"],
                        trace_id=brief_payload.trace_id,
                        ta_summary=ta_summary or syn["ta_summary"],
                        account_summary=account_summary or syn["account_summary"],
                        risk_note=risk_note or syn["risk_note"],
                        brief_text="",
                        created_at=ref,
                        expires_at=expires_at,
                        available_margin=brief_payload.available_margin,
                        min_notional=eff_min_cost,
                        sizing_options=brief_payload.sizing_options,
                        strategy_name=brief_payload.strategy_name,
                        situation_metrics=brief_payload.situation_metrics,
                        assessment_points=brief_payload.assessment_points,
                        risk_warnings=brief_payload.risk_warnings,
                        retreat_plan=brief_payload.retreat_plan,
                        bluf=brief_payload.bluf,
                        status="pending",
                        run_id=str(run_id) if run_id else None,
                        binding_epoch=int(binding_epoch or 0),
                        limit_price=float(limit_price) if limit_price is not None else None,
                    )
                    signal.brief_text = render_plain_brief(signal)
                    self._pending[sig_id] = signal
                    self._cooldowns[dedup_key] = ref + timedelta(seconds=self.cooldown_secs)
                    sig_dict = signal.to_dict(ref)
                    sig_dict["strategy_name"] = signal.strategy_name
                    sig_dict["situation_metrics"] = [m.to_dict() for m in signal.situation_metrics]
                    sig_dict["assessment_points"] = list(signal.assessment_points)
                    sig_dict["risk_warnings"] = list(signal.risk_warnings)
                    sig_dict["retreat_plan"] = (
                        signal.retreat_plan.to_dict() if signal.retreat_plan is not None else None
                    )
                    sig_dict["bluf"] = signal.bluf
                    payload = {
                        "type": RPCMessageType.STRATEGY_MSG,
                        "msg": signal.brief_text,
                        "approval_signal": sig_dict,
                    }
                    result_signal = signal
                    created = True

        self._notify_terminal_many(expired, "expired")
        if not created or result_signal is None or payload is None:
            return result_signal, False

        self._notify_submitted(result_signal)
        logger.info(
            "Approval signal created: id=%s kind=%s pair=%s side=%s ref_price=%s "
            "stake=%.4f lev=%.1fx notional=%.4f sl=%s tp=%s avail_margin=%.2f "
            "min_notional=%.2f conf=%s risk_scale=%s ttl=%ds trace_id=%s run_id=%s",
            result_signal.id,
            result_signal.kind,
            result_signal.pair,
            result_signal.side,
            result_signal.ref_price,
            result_signal.stake_amount,
            result_signal.leverage,
            result_signal.notional,
            result_signal.stoploss_price,
            result_signal.take_profit_price,
            result_signal.available_margin,
            result_signal.min_notional,
            result_signal.confidence,
            result_signal.risk_scale,
            self.ttl_secs,
            result_signal.trace_id or "-",
            result_signal.run_id or "-",
        )
        self._broadcast(payload)
        return result_signal, True

    # --- One-Time Cryptographic / Atomic Execution Token Authority ---

    def authorize_token(
        self,
        signal_id: str,
        *,
        kind: Literal["entry", "exit", "cancel"] = "entry",
        pair: str = "",
        side: str = "",
        trade_id: int | None = None,
        ttl_secs: int = DEFAULT_TOKEN_TTL_SECS,
        now: datetime | None = None,
    ) -> str:
        """Issue a short-lived single-use execution token for an approved signal."""
        ref = now or datetime.now(UTC)
        prefix = (
            "approved_cancel"
            if kind == "cancel"
            else ("approved_exit" if kind == "exit" else "approved")
        )
        token = f"{prefix}:{signal_id.strip().upper()}"
        auth = _AuthorizedToken(
            token=token,
            signal_id=signal_id.strip().upper(),
            kind=kind,
            pair=pair,
            side=side.lower(),
            trade_id=trade_id,
            expires_at=ref + timedelta(seconds=max(5, int(ttl_secs))),
        )
        with self._lock:
            self._expire_stale_locked(ref)
            self._authorized_tokens[token] = auth
            if kind == "exit" and trade_id is not None:
                self._authorized_exit_trades[trade_id] = token
        return token

    def has_valid_token(
        self,
        token: str | None,
        *,
        pair: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Non-destructively verify whether `token` is currently authorized and unexpired."""
        if not token:
            return False
        ref = now or datetime.now(UTC)
        with self._lock:
            self._expire_stale_locked(ref)
            auth = self._authorized_tokens.get(token)
            if auth is None or ref >= auth.expires_at:
                return False
            return not (pair and auth.pair and auth.pair != pair)

    def consume_token(
        self,
        token: str | None,
        *,
        pair: str | None = None,
        side: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Atomically verify and consume a single-use human-approval token."""
        if not token:
            return False
        ref = now or datetime.now(UTC)
        with self._lock:
            self._expire_stale_locked(ref)
            auth = self._authorized_tokens.get(token)
            if auth is None or ref >= auth.expires_at:
                return False
            if pair and auth.pair and auth.pair != pair:
                return False
            if side and auth.side and auth.side != side.lower():
                return False
            del self._authorized_tokens[token]
            if (
                auth.trade_id is not None
                and self._authorized_exit_trades.get(auth.trade_id) == token
            ):
                del self._authorized_exit_trades[auth.trade_id]
            return True

    def authorize_force_entry(
        self,
        pair: str,
        side: str,
        *,
        ttl_secs: int = DEFAULT_TOKEN_TTL_SECS,
        now: datetime | None = None,
    ) -> str:
        """Issue a scoped single-use permit for an RPC-originated human force_entry."""
        ref = now or datetime.now(UTC)
        permit_id = f"fe-{secrets.token_hex(6)}"
        permit = _ForceEntryPermit(
            permit_id=permit_id,
            pair=pair,
            side=side.lower(),
            expires_at=ref + timedelta(seconds=max(5, int(ttl_secs))),
        )
        with self._lock:
            self._expire_stale_locked(ref)
            self._force_entry_permits[permit_id] = permit
        return permit_id

    def has_force_entry_permit(
        self,
        pair: str,
        side: str,
        *,
        now: datetime | None = None,
    ) -> bool:
        """Non-destructively check whether an RPC force_entry permit is active for (pair, side)."""
        ref = now or datetime.now(UTC)
        norm_side = side.lower()
        with self._lock:
            self._expire_stale_locked(ref)
            return any(
                p.pair == pair and p.side == norm_side and ref < p.expires_at
                for p in self._force_entry_permits.values()
            )

    def consume_force_entry(
        self,
        pair: str,
        side: str,
        *,
        now: datetime | None = None,
    ) -> bool:
        """Atomically consume one active RPC force_entry permit for (pair, side)."""
        ref = now or datetime.now(UTC)
        norm_side = side.lower()
        with self._lock:
            self._expire_stale_locked(ref)
            for pid, permit in list(self._force_entry_permits.items()):
                if permit.pair == pair and permit.side == norm_side and ref < permit.expires_at:
                    del self._force_entry_permits[pid]
                    return True
            return False

    def revoke_force_entry(self, permit_id: str | None) -> None:
        if not permit_id:
            return
        with self._lock:
            self._force_entry_permits.pop(permit_id, None)

    def authorize_force_exit(
        self,
        trade_id: int,
        *,
        run_id: str | None = None,
        trace_id: str | None = None,
        ttl_secs: int = DEFAULT_TOKEN_TTL_SECS,
        now: datetime | None = None,
    ) -> str:
        """Issue a scoped single-use permit for an RPC-originated human force_exit."""
        ref = now or datetime.now(UTC)
        permit_id = f"fx-{secrets.token_hex(6)}"
        permit = _ForceExitPermit(
            permit_id=permit_id,
            trade_id=int(trade_id),
            expires_at=ref + timedelta(seconds=max(5, int(ttl_secs))),
            run_id=str(run_id) if run_id else None,
            trace_id=str(trace_id) if trace_id else None,
        )
        with self._lock:
            expired = self._expire_stale_locked(ref)
            self._force_exit_permits[permit_id] = permit
        self._notify_terminal_many(expired, "expired")
        return permit_id

    def get_force_exit_context(
        self,
        trade_id: int | None,
        *,
        now: datetime | None = None,
    ) -> tuple[str | None, str | None]:
        """Return active `(run_id, trace_id)` attached to a trade's force-exit permit."""
        if trade_id is None:
            return None, None
        ref = now or datetime.now(UTC)
        tid = int(trade_id)
        with self._lock:
            for permit in self._force_exit_permits.values():
                if permit.trade_id == tid and ref < permit.expires_at:
                    return permit.run_id, permit.trace_id
        return None, None

    def revoke_force_exit(self, permit_id: str | None) -> None:
        if not permit_id:
            return
        with self._lock:
            self._force_exit_permits.pop(permit_id, None)

    def consume_exit_trade(
        self,
        trade_id: int | None,
        *,
        now: datetime | None = None,
    ) -> bool:
        """Atomically consume an authorized human exit token OR RPC force_exit permit."""
        if trade_id is None:
            return False
        ref = now or datetime.now(UTC)
        tid = int(trade_id)
        with self._lock:
            self._expire_stale_locked(ref)
            consumed = False
            token = self._authorized_exit_trades.pop(tid, None)
            if token:
                auth = self._authorized_tokens.pop(token, None)
                if auth is not None and ref < auth.expires_at:
                    consumed = True
            for pid, permit in list(self._force_exit_permits.items()):
                if permit.trade_id == tid and ref < permit.expires_at:
                    del self._force_exit_permits[pid]
                    consumed = True
                    break
            return consumed

    def get_signal_for_token(self, token: str | None) -> PendingSignal | None:
        """Resolve the `PendingSignal` bound to an ``approved:<SIG-ID>`` execution token."""
        if not token or ":" not in token:
            return None
        prefix, sig_id = token.split(":", 1)
        if prefix not in ("approved", "approved_exit"):
            return None
        sig_key = sig_id.strip().upper()
        if not sig_key:
            return None
        with self._lock:
            return (
                self._executing.get(sig_key)
                or self._pending.get(sig_key)
                or self._find_recent_locked(sig_key)
            )

    def get_trace_id_for_token(self, token: str | None) -> str:
        """Resolve the LLM ``trace_id`` bound to an ``approved:<SIG-ID>`` execution token."""
        sig = self.get_signal_for_token(token)
        return str(sig.trace_id or "") if sig is not None else ""

    def get_run_id_for_token(self, token: str | None) -> str | None:
        """Resolve the LLM ``run_id`` bound to an ``approved:<SIG-ID>`` execution token."""
        sig = self.get_signal_for_token(token)
        return sig.run_id if sig is not None else None

    def void_pending_entries_on_halt(
        self,
        *,
        reason: str = "账户触发持久化停机锁存, 待审批入场单已自动作废",
        now: datetime | None = None,
    ) -> list[dict[str, str]]:
        """Atomically void all pending entry signals and entry permits on halt transition.

        Pending exit signals are NEVER voided so operators can always close open positions.
        Returns list of ``{"signal_id", "run_id"}`` dicts for decision_runs sync.
        """
        ref = now or datetime.now(UTC)
        voided_signals: list[PendingSignal] = []
        voided_records: list[dict[str, str]] = []
        with self._lock:
            expired = self._expire_stale_locked(ref)
            for sig_id in list(self._pending.keys()):
                sig = self._pending[sig_id]
                if sig.kind != "entry":
                    continue
                del self._pending[sig_id]
                sig.status = "expired"
                sig.decision_channel = "system"
                sig.decided_at = ref
                sig.decision_note = reason
                self._recent.append(sig)
                voided_signals.append(sig)
                voided_records.append(
                    {
                        "signal_id": sig.id,
                        "run_id": sig.run_id or "",
                    }
                )
            for tok in list(self._authorized_tokens.keys()):
                if self._authorized_tokens[tok].kind == "entry":
                    del self._authorized_tokens[tok]
            self._force_entry_permits.clear()

        self._notify_terminal_many(expired, "expired")
        self._notify_terminal_many(voided_signals, "voided_by_halt")
        if voided_signals:
            logger.warning(
                "Voided %d pending entry approval signal(s) due to persistent halt: %s",
                len(voided_signals),
                ", ".join(s.id for s in voided_signals),
            )
        return voided_records

    def revoke_token(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            auth = self._authorized_tokens.pop(token, None)
            if (
                auth is not None
                and auth.trade_id is not None
                and self._authorized_exit_trades.get(auth.trade_id) == token
            ):
                del self._authorized_exit_trades[auth.trade_id]

    # --- Operator Actions (REST API & Telegram) ---

    def get_pending(self, now: datetime | None = None) -> list[PendingSignal]:
        ref = now or datetime.now(UTC)
        with self._lock:
            expired = self._expire_stale_locked(ref)
            result = list(self._pending.values())
        self._notify_terminal_many(expired, "expired")
        return result

    def refresh_pending_signal(
        self,
        signal_id: str,
        *,
        rpc: Any,
        now: datetime | None = None,
    ) -> PendingSignal | None:
        """Refresh live available margin and 4-tier sizing options on an active pending signal."""
        ref = now or datetime.now(UTC)
        sig_key = signal_id.strip().upper()
        with self._lock:
            self._expire_stale_locked(ref)
            signal = self._pending.get(sig_key)
            if signal is None:
                return None
            if signal.kind == "entry":
                live_free = self._resolve_live_tradable_margin(rpc, signal.available_margin)
                # Convert tradable back to raw free estimate when ratio < 1
                ratio = self.tradable_safety_ratio
                raw_avail = round(live_free / ratio, 4) if ratio > 0 else live_free
                if raw_avail > 0:
                    signal.available_margin = raw_avail
                prev_lev = signal.leverage
                signal.leverage = self._normalize_leverage(signal.leverage, rpc=rpc)
                min_cost = self._resolve_min_notional(
                    rpc,
                    signal.pair,
                    signal.min_notional,
                    ref_price=signal.ref_price,
                    leverage=signal.leverage,
                )
                signal.min_notional = min_cost
                if not math.isclose(signal.leverage, prev_lev, rel_tol=0.0, abs_tol=1e-9):
                    if signal.stake_amount > 0:
                        signal.notional = round(signal.stake_amount * signal.leverage, 4)
                    if signal.retreat_plan is not None:
                        signal.retreat_plan = self._rebuild_retreat_for_leverage(
                            signal.retreat_plan,
                            kind=signal.kind,
                            side=signal.side,
                            ref_price=signal.ref_price,
                            stoploss_price=signal.stoploss_price,
                            take_profit_price=signal.take_profit_price,
                            leverage=signal.leverage,
                            timeframe=signal.timeframe or "-",
                            expires_at=signal.expires_at,
                        )
                sl_ratio = (
                    signal.retreat_plan.max_margin_loss_pct
                    if signal.retreat_plan is not None
                    else _calc_stop_margin_loss_ratio(
                        signal.ref_price, signal.stoploss_price, signal.leverage, signal.side
                    )
                )
                signal.sizing_options = compute_sizing_options(
                    signal.available_margin,
                    signal.leverage,
                    min_notional=min_cost,
                    tradable_ratio=ratio,
                    stop_loss_margin_ratio=sl_ratio,
                )
            return signal

    def list_state(self, now: datetime | None = None) -> dict[str, Any]:
        ref = now or datetime.now(UTC)
        with self._lock:
            expired = self._expire_stale_locked(ref)
            active = [*self._executing.values(), *self._pending.values()]
            state = {
                "manual_approval_required": self.enabled,
                "pending": [s.to_dict(ref) for s in active],
                "recent": [s.to_dict(ref) for s in reversed(self._recent)],
            }
        self._notify_terminal_many(expired, "expired")
        return state

    @staticmethod
    def _resolve_live_entry_price(rpc: Any, pair: str, side: str) -> tuple[float | None, bool]:
        """Fetch live reference price strictly outside locks for bidirectional drift checks."""
        ft = getattr(rpc, "_freqtrade", None)
        exchange = getattr(ft, "exchange", None)
        if exchange is None:
            return None, False

        has_source = False
        get_rate = getattr(exchange, "get_rate", None)
        if callable(get_rate):
            has_source = True
            try:
                rate = get_rate(
                    pair, side="entry", is_short=(side.lower() == "short"), refresh=False
                )
                px = _safe_pos_float(rate)
                if px is not None:
                    return px, True
            except Exception:
                logger.debug("Approval live get_rate failed for %s", pair, exc_info=True)

        fetch_ticker = getattr(exchange, "fetch_ticker", None)
        if callable(fetch_ticker):
            has_source = True
            try:
                ticker = fetch_ticker(pair)
                if isinstance(ticker, dict):
                    for key in ("last", "mark", "close"):
                        px = _safe_pos_float(ticker.get(key))
                        if px is not None:
                            return px, True
            except Exception:
                logger.debug("Approval live fetch_ticker failed for %s", pair, exc_info=True)

        return None, has_source

    def _validate_entry_claim_locked(
        self,
        signal: PendingSignal,
        *,
        sig_key: str,
        llm: Any | None,
        live_price: float | None,
        has_price_source: bool,
        rpc: Any,
        position_fraction: float | None,
        stake_amount: float | None,
        eff_lev: float,
        use_min_stake: bool,
        expired_out: list[PendingSignal],
    ) -> tuple[float | None, str]:
        if llm is not None and llm.is_entry_halted():
            return None, f"账户处于 LLM 持久化停机锁存状态, 禁止批准入场信号 {sig_key}。"

        if llm is not None and signal.binding_epoch > 0:
            cur_epoch = int(getattr(llm, "current_binding_epoch", 0) or 0)
            if cur_epoch > 0 and signal.binding_epoch != cur_epoch:
                del self._pending[sig_key]
                signal.status = "expired"
                signal.decision_channel = "system"
                signal.decided_at = datetime.now(UTC)
                signal.decision_note = (
                    f"绑定纪元已变更 ({signal.binding_epoch} != {cur_epoch}), 已作废"
                )
                self._recent.append(signal)
                expired_out.append(signal)
                return (
                    None,
                    (
                        f"信号 {sig_key} 所属绑定纪元 ({signal.binding_epoch}) "
                        f"已过期 (当前纪元 {cur_epoch}), 已自动作废。"
                    ),
                )

        if signal.limit_price is not None and signal.limit_price > 0 and live_price is not None:
            if signal.side.lower() == "short" and signal.limit_price <= live_price:
                return (
                    None,
                    (
                        f"{signal.pair} 限价空单挂单价 {signal.limit_price} 低于或等于实时价 "
                        f"{live_price}, 会立即吃单, 已拒绝执行入场。"
                    ),
                )
            if signal.side.lower() != "short" and signal.limit_price >= live_price:
                return (
                    None,
                    (
                        f"{signal.pair} 限价买单挂单价 {signal.limit_price} 高于或等于实时价 "
                        f"{live_price}, 会立即吃单, 已拒绝执行入场。"
                    ),
                )
        elif signal.ref_price > 0:
            max_drift = self.max_entry_drift_bps
            if live_price is not None:
                drift_ok, drift_bps = check_entry_drift_bps(live_price, signal.ref_price, max_drift)
                if not drift_ok:
                    drift_str = f"{drift_bps:.1f}" if drift_bps is not None else "N/A"
                    return (
                        None,
                        (
                            f"{signal.pair} 实时价格 {live_price} 相对信号参考价 "
                            f"{signal.ref_price} 双向漂移 {drift_str} bps 超过上限 "
                            f"{max_drift:.1f} bps, 已拒绝执行入场。"
                        ),
                    )
            elif llm is not None and signal.run_id and has_price_source:
                return (
                    None,
                    f"无法获取 {signal.pair} 实时市场价以校验入场漂移, 已按 fail-closed 拒绝批准。",
                )

        return self._resolve_and_check_entry_stake(
            signal,
            rpc=rpc,
            position_fraction=position_fraction,
            stake_amount=stake_amount,
            eff_lev=eff_lev,
            use_min_stake=use_min_stake,
        )

    def _claim_signal_for_execution(
        self,
        sig_key: str,
        *,
        rpc: Any,
        position_fraction: float | None,
        stake_amount: float | None,
        leverage: float | None,
        use_min_stake: bool,
        ref: datetime,
    ) -> tuple[PendingSignal | None, str | None, float | None, float, str]:
        """Validate signal under strict `halt_lock -> approval_manager._lock` order and claim.

        Resolves any live market price BEFORE acquiring locks (zero network I/O under locks).
        Returns `(signal, token, eff_stake, eff_lev, error_detail)`.
        """
        peek_entry: tuple[str, str, float] | None = None
        with self._lock:
            peek_sig = self._pending.get(sig_key)
            if (
                peek_sig is not None
                and peek_sig.kind == "entry"
                and (
                    peek_sig.ref_price > 0
                    or (peek_sig.limit_price is not None and peek_sig.limit_price > 0)
                )
            ):
                peek_entry = (peek_sig.pair, peek_sig.side, peek_sig.ref_price)

        live_price: float | None = None
        has_price_source = False
        if peek_entry is not None:
            live_price, has_price_source = self._resolve_live_entry_price(
                rpc, peek_entry[0], peek_entry[1]
            )

        ft = getattr(rpc, "_freqtrade", None)
        llm = getattr(ft, "llm", None)
        halt_lock = getattr(llm, "halt_lock", None) if llm is not None else None
        lock_ctx = halt_lock if halt_lock is not None else nullcontext()

        expired: list[PendingSignal] = []
        result: tuple[PendingSignal | None, str | None, float | None, float, str]

        with lock_ctx, self._lock:
            expired = self._expire_stale_locked(ref)
            inflight = self._executing.get(sig_key)
            if inflight is not None:
                result = (
                    inflight,
                    None,
                    None,
                    1.0,
                    f"信号 {sig_key} 正在执行中, 请勿重复操作。",
                )
            else:
                signal = self._pending.get(sig_key)
                if signal is None:
                    recent = self._find_recent_locked(sig_key)
                    if recent is not None:
                        result = (
                            recent,
                            None,
                            None,
                            1.0,
                            f"信号 {sig_key} 已处于终态 ({recent.status}), 无法重复批准。",
                        )
                    else:
                        result = (None, None, None, 1.0, f"未找到待审批信号 {sig_key}。")
                else:
                    raw_lev = leverage if leverage is not None else (signal.leverage or 1.0)
                    eff_lev = self._normalize_leverage(raw_lev, rpc=rpc)
                    eff_stake: float | None = stake_amount
                    claim_err = ""
                    if signal.kind == "entry":
                        eff_stake, claim_err = self._validate_entry_claim_locked(
                            signal,
                            sig_key=sig_key,
                            llm=llm,
                            live_price=live_price,
                            has_price_source=has_price_source,
                            rpc=rpc,
                            position_fraction=position_fraction,
                            stake_amount=stake_amount,
                            eff_lev=eff_lev,
                            use_min_stake=use_min_stake,
                            expired_out=expired,
                        )

                    if claim_err:
                        result = (signal, None, None, eff_lev, claim_err)
                    else:
                        del self._pending[sig_key]
                        signal.status = "executing"
                        self._executing[sig_key] = signal
                        token = self.authorize_token(
                            signal.id,
                            kind=signal.kind,
                            pair=signal.pair,
                            side=signal.side,
                            trade_id=signal.trade_id,
                            now=ref,
                        )
                        result = (signal, token, eff_stake, eff_lev, "")

        self._notify_terminal_many(expired, "expired")
        if result[1] is not None and result[0] is not None:
            self._emit_status([result[0]], "executing")
        return result

    def _resolve_and_check_entry_stake(
        self,
        signal: PendingSignal,
        *,
        rpc: Any,
        position_fraction: float | None,
        stake_amount: float | None,
        eff_lev: float,
        use_min_stake: bool = False,
    ) -> tuple[float | None, str]:
        min_cost = self._resolve_min_notional(
            rpc,
            signal.pair,
            signal.min_notional,
            ref_price=signal.ref_price,
            leverage=eff_lev,
        )
        min_stake_req = ceil_usdt(min_cost / eff_lev) if min_cost > 0 else 0.0

        if use_min_stake:
            tradable_margin = self._resolve_live_tradable_margin(rpc, signal.available_margin)
            if tradable_margin <= 0:
                return (
                    None,
                    "当前可用保证金不足, 无法按最小可下档位计算下单金额, 信号仍保留待审批。",
                )
            if min_stake_req > 0:
                if min_stake_req > tradable_margin + 1e-9:
                    return (
                        None,
                        (
                            f"当前可用保证金 {tradable_margin:.2f} USDT 低于 {signal.pair} "
                            f"最小可执行保证金 {min_stake_req:.2f} USDT "
                            f"(最小名义额 {min_cost:.2f} USDT), "
                            f"信号 {signal.id} 仍保留为待审批状态。"
                        ),
                    )
                eff_stake = min(min_stake_req, round(tradable_margin, 2))
            else:
                eff_stake = signal.stake_amount or round(tradable_margin * 0.25, 2)
        else:
            eff_stake = stake_amount
            if eff_stake is None and position_fraction is not None:
                tradable_margin = self._resolve_live_tradable_margin(rpc, signal.available_margin)
                if tradable_margin <= 0:
                    return (
                        None,
                        "当前可用保证金不足, 无法按所选档位计算下单金额, 信号仍保留待审批。",
                    )
                eff_stake = round(tradable_margin * position_fraction, 2)
            elif eff_stake is None:
                eff_stake = signal.stake_amount or None

        if eff_stake is not None and min_cost > 0:
            eff_notional = round(eff_stake * eff_lev, 2)
            if eff_notional + 1e-9 < min_cost:
                return (
                    None,
                    (
                        f"所选仓位名义价值 {eff_notional:.2f} USDT 低于 {signal.pair} "
                        f"交易所最小下单额 {min_cost:.2f} USDT "
                        f"(最小保证金 {min_stake_req:.2f} USDT), "
                        f"信号 {signal.id} 仍保留为待审批状态, "
                        f"请改选更大仓位档位、最小可下档位或输入不少于 "
                        f"{min_stake_req:.2f} USDT 的自定义金额。"
                    ),
                )
        return eff_stake, ""

    @staticmethod
    def _validate_approve_params(
        position_fraction: float | None,
        stake_amount: float | None,
        leverage: float | None,
        use_min_stake: bool = False,
    ) -> str:
        if stake_amount is not None and (not math.isfinite(stake_amount) or stake_amount <= 0):
            return "保证金金额 (stake_amount) 必须为大于 0 的有限数值。"
        if leverage is not None and (not math.isfinite(leverage) or leverage < 1.0):
            return "杠杆倍数 (leverage) 必须为大于等于 1.0 的有限数值。"
        if position_fraction is not None and position_fraction not in VALID_POSITION_FRACTIONS:
            return "仓位档位 (position_fraction) 仅支持 1.0 / 0.75 / 0.5 / 0.25。"
        if use_min_stake and (position_fraction is not None or stake_amount is not None):
            return "最小可下档位 (use_min_stake) 不能与固定比例或自定义保证金同时指定。"
        return ""

    def approve_and_execute(
        self,
        signal_id: str,
        *,
        rpc: Any,
        position_fraction: float | None = None,
        stake_amount: float | None = None,
        leverage: float | None = None,
        use_min_stake: bool = False,
        note: str = "",
        channel: Literal["web", "discord", "telegram", "system"] = "system",
        now: datetime | None = None,
    ) -> tuple[bool, PendingSignal | None, str]:
        """Atomically validate, check min-notional, execute via RPC, and broadcast report."""
        ref = now or datetime.now(UTC)
        sig_key = signal_id.strip().upper()
        clean_note = strip_emojis(note or "").strip()

        param_err = self._validate_approve_params(
            position_fraction, stake_amount, leverage, use_min_stake=use_min_stake
        )
        if param_err:
            return False, None, param_err

        signal, token, eff_stake, eff_lev, claim_err = self._claim_signal_for_execution(
            sig_key,
            rpc=rpc,
            position_fraction=position_fraction,
            stake_amount=stake_amount,
            leverage=leverage,
            use_min_stake=use_min_stake,
            ref=ref,
        )
        if claim_err or signal is None or token is None:
            logger.warning(
                "Approval claim rejected: id=%s fraction=%s stake=%s lev=%s reason=%s",
                sig_key,
                position_fraction,
                stake_amount,
                leverage,
                claim_err,
            )
            return False, signal, claim_err

        logger.info(
            "Approval signal executing: id=%s kind=%s pair=%s side=%s fraction=%s "
            "stake=%s lev=%.1fx trace_id=%s note=%s",
            signal.id,
            signal.kind,
            signal.pair,
            signal.side,
            position_fraction,
            eff_stake,
            eff_lev,
            signal.trace_id or "-",
            clean_note or "-",
        )

        executed_trade_id: int | None = None
        try:
            executed_trade_id = self._execute_claimed_signal(
                signal, rpc=rpc, token=token, eff_stake=eff_stake, eff_lev=eff_lev
            )
        except Exception as exc:
            try:
                Trade.rollback()
            except Exception:
                logger.debug("Trade.rollback() skipped after failed approval", exc_info=True)
            err_detail = strip_emojis(str(exc)) or type(exc).__name__
            with self._lock:
                self._executing.pop(sig_key, None)
                signal.status = "failed"
                signal.decision_channel = channel
                signal.decided_at = datetime.now(UTC)
                signal.decision_note = (
                    f"{clean_note} | 执行失败: {err_detail}".strip(" |")
                    if clean_note
                    else f"执行失败: {err_detail}"
                )
                self._recent.append(signal)
            self._broadcast_failure_report(signal, err_detail)
            self._emit_status([signal], "failed")
            logger.error(
                "Approval signal execution failed: id=%s kind=%s pair=%s side=%s error=%s",
                signal.id,
                signal.kind,
                signal.pair,
                signal.side,
                err_detail,
            )
            return False, signal, f"信号 {signal.id} 执行失败: {err_detail}"
        finally:
            self.revoke_token(token)

        with self._lock:
            self._executing.pop(sig_key, None)
            signal.status = "approved"
            signal.decision_channel = channel
            signal.decided_at = datetime.now(UTC)
            if use_min_stake:
                tier_tag = "档位 最小可下"
                signal.decision_note = (
                    f"{clean_note} ({tier_tag})".strip() if clean_note else tier_tag
                )
            elif position_fraction is not None:
                tier_tag = f"档位 {int(position_fraction * 100)}%"
                signal.decision_note = (
                    f"{clean_note} ({tier_tag})".strip() if clean_note else tier_tag
                )
            else:
                signal.decision_note = clean_note
            signal.executed_trade_id = executed_trade_id
            self._recent.append(signal)

        self._notify_terminal_many([signal], "approved")
        trade_ref = f"持仓 #{executed_trade_id}" if executed_trade_id is not None else "已提交"
        logger.info(
            "Approval signal executed: id=%s kind=%s pair=%s side=%s trade_id=%s "
            "actual_stake=%.4f actual_lev=%.1fx notional=%.4f trace_id=%s",
            signal.id,
            signal.kind,
            signal.pair,
            signal.side,
            executed_trade_id,
            signal.stake_amount,
            signal.leverage,
            signal.notional,
            signal.trace_id or "-",
        )
        self._broadcast_success_report(signal, trade_ref)
        return True, signal, f"信号 {signal.id} 已批准并提交执行 ({trade_ref})。"

    @staticmethod
    def _execute_claimed_signal(
        signal: PendingSignal,
        *,
        rpc: Any,
        token: str,
        eff_stake: float | None,
        eff_lev: float,
    ) -> int | None:
        if signal.kind == "entry":
            order_side = (
                SignalDirection.SHORT if signal.side.lower() == "short" else SignalDirection.LONG
            )
            trade = rpc._rpc_force_entry(
                signal.pair,
                signal.limit_price,
                order_side=order_side,
                stake_amount=eff_stake,
                enter_tag=token,
                leverage=eff_lev,
            )
            actual_stake = getattr(trade, "stake_amount", None) if trade is not None else None
            if (
                isinstance(actual_stake, (int, float))
                and not isinstance(actual_stake, bool)
                and math.isfinite(actual_stake)
                and actual_stake > 0
            ):
                signal.stake_amount = float(actual_stake)
            elif eff_stake is not None:
                signal.stake_amount = float(eff_stake)

            actual_lev = getattr(trade, "leverage", None) if trade is not None else None
            if (
                isinstance(actual_lev, (int, float))
                and not isinstance(actual_lev, bool)
                and math.isfinite(actual_lev)
                and actual_lev >= 1.0
            ):
                signal.leverage = float(actual_lev)
            else:
                signal.leverage = float(eff_lev)

            signal.notional = round(signal.stake_amount * signal.leverage, 4)
            trade_id = getattr(trade, "id", None) if trade is not None else None
            return int(trade_id) if trade_id is not None else None
        if signal.kind == "cancel":
            if signal.trade_id is None:
                raise ValueError(f"撤单信号 {signal.id} 缺少持仓编号。")
            rpc._rpc_cancel_open_order(signal.trade_id)
            return signal.trade_id
        if signal.trade_id is None:
            raise ValueError(f"平仓信号 {signal.id} 缺少持仓编号。")
        if signal.run_id or signal.trace_id:
            rpc._rpc_force_exit(
                str(signal.trade_id),
                run_id=signal.run_id,
                trace_id=signal.trace_id or None,
            )
        else:
            rpc._rpc_force_exit(str(signal.trade_id))
        return signal.trade_id

    def _broadcast_failure_report(self, signal: PendingSignal, err_detail: str) -> None:
        report = format_pentagon_notification(
            title=f"{signal.id} 执行失败 — {signal.pair}",
            bluf=f"人工已批准信号 {signal.id}, 但交易所下单未成功: {err_detail}",
            fields={
                "信号编号": signal.id,
                "类型 / 方向": (
                    f"{ {'cancel': '撤单', 'exit': '平仓'}.get(signal.kind, '建仓') } / "
                    f"{'做空' if signal.side == 'short' else '做多'}"
                ),
                "交易对": signal.pair,
                "状态": "执行失败",
            },
            risk="本次单次审批令牌已立即吊销, 系统未创建自动重试单。",
        )
        self._broadcast({"type": RPCMessageType.STRATEGY_MSG, "msg": report})

    def _broadcast_success_report(self, signal: PendingSignal, trade_ref: str) -> None:
        side_zh = "做空" if signal.side == "short" else "做多"
        action_zh = (
            "撤单"
            if signal.kind == "cancel"
            else ("平仓" if signal.kind == "exit" else f"{side_zh}建仓")
        )
        report = format_pentagon_notification(
            title=f"{signal.id} 执行回报 — {signal.pair}",
            bluf=f"操作员已批准 {signal.id} ({action_zh}), 委托已提交至交易所 ({trade_ref})。",
            fields={
                "信号编号": signal.id,
                "交易对": signal.pair,
                "动作 / 方向": action_zh,
                "保证金": _fmt_usdt(signal.stake_amount),
                "杠杆": f"{signal.leverage:.1f}x",
                "名义价值": _fmt_usdt(signal.notional),
                "持仓引用": trade_ref,
                "操作备注": signal.decision_note or "-",
            },
            risk="单次审批令牌已核销; 后续仓位受交易所原生 STOP_MARKET 硬止损保护。",
        )
        self._broadcast({"type": RPCMessageType.STRATEGY_MSG, "msg": report})

    def reject_signal(
        self,
        signal_id: str,
        *,
        note: str = "",
        channel: Literal["web", "discord", "telegram", "system"] = "system",
        now: datetime | None = None,
    ) -> tuple[bool, PendingSignal | None, str]:
        """Atomically reject a pending signal and broadcast zero-emoji Chinese confirmation."""
        ref = now or datetime.now(UTC)
        sig_key = signal_id.strip().upper()
        clean_note = strip_emojis(note or "").strip()

        with self._lock:
            expired = self._expire_stale_locked(ref)
            inflight = self._executing.get(sig_key)
            if inflight is not None:
                res_reject: tuple[bool, PendingSignal | None, str] = (
                    False,
                    inflight,
                    f"信号 {sig_key} 正在执行中, 无法驳回。",
                )
                rejected_sig: PendingSignal | None = None
            else:
                signal = self._pending.pop(sig_key, None)
                if signal is None:
                    recent = self._find_recent_locked(sig_key)
                    if recent is not None:
                        res_reject = (
                            False,
                            recent,
                            f"信号 {sig_key} 已处于终态 ({recent.status}), 无需重复驳回。",
                        )
                    else:
                        res_reject = (False, None, f"未找到待审批信号 {sig_key}。")
                    rejected_sig = None
                else:
                    signal.status = "rejected"
                    signal.decision_channel = channel
                    signal.decided_at = ref
                    signal.decision_note = clean_note or "人工驳回"
                    self._recent.append(signal)
                    rejected_sig = signal
                    res_reject = (True, signal, "")

        self._notify_terminal_many(expired, "expired")
        if rejected_sig is None:
            return res_reject

        self._notify_terminal_many([rejected_sig], "rejected")
        signal = rejected_sig

        logger.info(
            "Approval signal rejected: id=%s kind=%s pair=%s side=%s note=%s trace_id=%s",
            signal.id,
            signal.kind,
            signal.pair,
            signal.side,
            signal.decision_note,
            signal.trace_id or "-",
        )
        detail = f"信号 {signal.id} 已驳回作废, 未提交任何订单。"
        side_zh = "做空" if signal.side == "short" else "做多"
        report = format_pentagon_notification(
            title=f"{signal.id} 驳回确认 — {signal.pair}",
            bluf=f"操作员已驳回信号 {signal.id} ({signal.pair} {side_zh}), 系统不下单。",
            fields={
                "信号编号": signal.id,
                "交易对": signal.pair,
                "方向": side_zh,
                "状态": "已驳回",
                "操作备注": signal.decision_note,
            },
        )
        self._broadcast({"type": RPCMessageType.STRATEGY_MSG, "msg": report})
        return True, signal, detail
