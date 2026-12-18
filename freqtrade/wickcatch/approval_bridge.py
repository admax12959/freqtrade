"""Single-queue bridge between ``wick_catch`` and Freqtrade's ``SignalApprovalManager``.

Zero duplicate approval queues: every entry placement and every D2 conservative
cancel-confirmation request goes through ``SignalApprovalManager``, which fans
out to Web UI (``/api/v1/approvals``), Discord (embed + buttons via
``DiscordInteractionGateway``), and Telegram (HTML brief + inline buttons).
All outbound renders honor the single global ``disable_emoji`` switch and
``resolve_notification_env_mode``.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from typing import Any

from freqtrade.rpc.approval import PendingSignal, SignalApprovalManager
from freqtrade.rpc.brief_protocol import BriefMetric
from freqtrade.wickcatch.core.engine import ApprovalChannel, ApprovalState


WICK_ENTRY_TAG_PREFIX = "wick"


def is_wick_signal(signal: PendingSignal) -> bool:
    return bool(signal.entry_tag and signal.entry_tag.startswith(WICK_ENTRY_TAG_PREFIX))


class ApprovalBridge:
    """Thin adapter connecting ``SignalApprovalManager`` to the wick ledger and telemetry."""

    def __init__(
        self,
        manager: SignalApprovalManager,
        *,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._manager = manager
        self._on_event = on_event
        self._manager.add_status_listener(self._handle_status)

    def detach(self) -> None:
        self._manager.remove_status_listener(self._handle_status)

    def submit_entry_approval(
        self,
        *,
        symbol: str,
        tier: int,
        ref_price: float,
        limit_price: float,
        notional: float,
        hard_stop: float,
        episode_id: str,
        run_id: str,
        p_lcb: float | None = None,
        ev_lcb: float | None = None,
        sigma_hat: float | None = None,
        available_margin: float | None = None,
        min_notional: float = 0.0,
    ) -> tuple[PendingSignal | None, bool]:
        """Submit a deep limit bid for mandatory human approval (Web / Discord / Telegram)."""
        if not math.isfinite(limit_price) or limit_price <= 0.0 or limit_price >= ref_price:
            raise ValueError("limit_price must satisfy 0 < limit_price < ref_price")
        if not math.isfinite(notional) or notional <= 0.0:
            raise ValueError("notional must be > 0")
        depth_pct = (1.0 - limit_price / ref_price) * 100.0
        sl_price = round(limit_price * (1.0 - hard_stop), 8)
        metrics: list[BriefMetric] = [
            BriefMetric("深度", f"-{depth_pct:.2f}%", "market"),
            BriefMetric("档位", f"T{tier + 1}", "market"),
            BriefMetric("限价", f"{limit_price:.6f}", "market"),
        ]
        if p_lcb is not None:
            metrics.append(BriefMetric("p_lcb", f"{p_lcb:.4f}", "indicator"))
        if ev_lcb is not None:
            metrics.append(BriefMetric("EV_lcb", f"{ev_lcb * 10000.0:+.2f} bps", "indicator"))
        if sigma_hat is not None:
            metrics.append(BriefMetric("sigma_mad", f"{sigma_hat * 100.0:.3f}%", "indicator"))
        entry_tag = f"{WICK_ENTRY_TAG_PREFIX}:t{tier + 1}"
        bluf = (
            f"流动性接针挂单 {symbol} T{tier + 1}: 限价买入 {limit_price:.6f} "
            f"(较参考价 -{depth_pct:.2f}%), 名义 {notional:.2f}, 需人工批准后才挂出。"
        )
        return self._manager.submit_signal(
            kind="entry",
            pair=symbol,
            side="long",
            ref_price=ref_price,
            limit_price=limit_price,
            stake_amount=notional,
            leverage=1.0,
            notional=notional,
            stoploss_price=sl_price,
            timeframe="1m",
            entry_tag=entry_tag,
            trace_id=episode_id,
            run_id=run_id,
            strategy_name="WickCatchStrategy",
            available_margin=notional if available_margin is None else available_margin,
            min_notional=min_notional,
            situation_metrics=metrics,
            bluf=bluf,
            risk_warnings=[
                "该笔挂单在待审批期间已计入全局共单调崩盘预算。",
                "成交后将立即由交易所侧硬止损与时间衰减退出共同保护。",
            ],
        )

    def submit_cancel_confirmation(
        self,
        *,
        symbol: str,
        trade_id: int,
        order_id: str,
        price: float,
        qty: float,
        reason: str,
        episode_id: str,
        run_id: str,
    ) -> tuple[PendingSignal | None, bool]:
        """D2 conservative: request operator confirmation before cancelling a resting open order."""
        notional = max(0.0, price * qty)
        bluf = (
            f"D2 保守撤单确认 {symbol} (持仓 #{trade_id}, 委托 {order_id}): "
            f"原因 {reason}。未确认前保持原有挂单不动。"
        )
        return self._manager.submit_signal(
            kind="cancel",
            pair=symbol,
            side="long",
            trade_id=trade_id,
            ref_price=max(price, 1e-8),
            stake_amount=notional,
            leverage=1.0,
            notional=notional,
            timeframe="1m",
            entry_tag=f"{WICK_ENTRY_TAG_PREFIX}:cancel",
            trace_id=episode_id,
            run_id=run_id,
            strategy_name="WickCatchStrategy",
            bluf=bluf,
            risk_warnings=[f"触发原因: {reason}", "确认后仅撤销该笔未成交挂单, 不平仓。"],
        )

    def active_entry_reservations(self) -> dict[str, tuple[float, PendingSignal]]:
        """Map ``symbol -> (reserved_notional, signal)`` for every pending/executing wick entry."""
        reserved: dict[str, tuple[float, PendingSignal]] = {}
        state = self._manager.list_state()
        for item in state.get("pending") or []:
            if item.get("kind") != "entry":
                continue
            tag = str(item.get("entry_tag") or "")
            if not tag.startswith(WICK_ENTRY_TAG_PREFIX):
                continue
            status = str(item.get("status") or "")
            if status not in (ApprovalState.PENDING.value, ApprovalState.EXECUTING.value):
                continue
            pair = str(item["pair"])
            notional = float(item.get("notional") or item.get("stake_amount") or 0.0)
            sig = self.find_pending_signal(str(item["id"]))
            if sig is not None:
                prev = reserved.get(pair, (0.0, sig))[0]
                reserved[pair] = (prev + notional, sig)
        return reserved

    def find_pending_signal(self, signal_id: str) -> PendingSignal | None:
        key = signal_id.strip().upper()
        with self._manager._lock:
            return self._manager._pending.get(key) or self._manager._executing.get(key)

    def verify_and_consume_entry_token(self, token: str | None, *, pair: str, side: str) -> bool:
        """Fail-closed: only a valid, unexpired single-use approval token may enter."""
        if not token or not token.startswith("approved:"):
            return False
        return self._manager.consume_token(token, pair=pair, side=side)

    def signal_for_token(self, token: str | None) -> PendingSignal | None:
        if not token or not token.startswith("approved:"):
            return None
        return self._manager.get_signal_for_token(token)

    def _handle_status(self, signal: PendingSignal, status: str) -> None:
        if not is_wick_signal(signal) or self._on_event is None:
            return
        channel = signal.decision_channel or (
            ApprovalChannel.SYSTEM.value
            if status in ("expired", "voided_by_halt", "pending")
            else None
        )
        self._on_event(
            {
                "signal_id": signal.id,
                "kind": signal.kind,
                "symbol": signal.pair,
                "episode_id": signal.trace_id,
                "status": status,
                "channel": channel,
                "limit_price": signal.limit_price,
                "notional": signal.notional,
                "expires_at_ms": int(signal.expires_at.timestamp() * 1000),
                "ts_ms": int(time.time() * 1000),
            }
        )
