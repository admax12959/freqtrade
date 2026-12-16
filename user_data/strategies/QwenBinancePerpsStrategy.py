"""Binance USD-M Perpetual Futures strategy integrating native Qwen 4 tick-level gating.

Design principles:
- Deterministic TA generates candidate signals in populate_entry_trend.
- Native LLMManager runs asynchronously on Colab G4 (port 8001); it NEVER blocks process().
- Tick-evaluated callbacks (confirm_trade_entry, custom_exit, leverage, custom_stake_amount)
  consume dp.get_llm_decision(pair) in O(1) and degrade safely on TIMEOUT/STALE_TTL/CIRCUIT_OPEN.
- When `manual_approval_required` is True, confirm_trade_entry and confirm_trade_exit fail closed:
  ZERO automatic orders are placed; every candidate emits a strategy-agnostic Pentagon BLUF
  Decision Brief via `BriefMetric` + `SignalApprovalManager` and waits for explicit human approval.
- Exchange-native STOP_MARKET (stoploss_on_exchange) always remains the hard safety net.
"""

from __future__ import annotations

import logging
import math
from datetime import UTC, datetime, timedelta
from typing import Any

import talib.abstract as ta
from pandas import DataFrame

from freqtrade.persistence import Trade
from freqtrade.rpc.brief_protocol import BriefMetric, RetreatPlan, build_default_retreat_plan
from freqtrade.strategy import IStrategy


logger = logging.getLogger(__name__)

_HARD_SAFETY_EXIT_REASONS: frozenset[str] = frozenset(
    {
        "stop_loss",
        "stoploss_on_exchange",
        "trailing_stop_loss",
        "emergency_exit",
        "liquidation",
    }
)


class QwenBinancePerpsStrategy(IStrategy):
    INTERFACE_VERSION = 3

    timeframe = "5m"
    can_short = True
    process_only_new_candles = True
    startup_candle_count = 60

    # Hard deterministic risk floor (never overridden by LLM)
    stoploss = -0.03
    minimal_roi = {"0": 0.06, "60": 0.03, "180": 0.015}
    trailing_stop = False

    order_types = {
        "entry": "limit",
        "exit": "limit",
        "stoploss": "market",
        "stoploss_on_exchange": True,
        "stoploss_on_exchange_interval": 60,
        "stoploss_price_type": "mark",
    }

    max_leverage_cap = 3.0
    min_llm_confidence = 0.55

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["rsi"] = ta.RSI(dataframe, timeperiod=14)
        dataframe["ema_fast"] = ta.EMA(dataframe, timeperiod=9)
        dataframe["ema_slow"] = ta.EMA(dataframe, timeperiod=21)
        dataframe["atr"] = ta.ATR(dataframe, timeperiod=14)
        dataframe["adx"] = ta.ADX(dataframe, timeperiod=14)
        bbands = ta.BBANDS(dataframe, timeperiod=20)
        dataframe["bb_width"] = (bbands["upperband"] - bbands["lowerband"]) / bbands[
            "middleband"
        ].replace(0, float("nan"))
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe.loc[
            (
                (dataframe["ema_fast"] > dataframe["ema_slow"])
                & (dataframe["rsi"] > 50)
                & (dataframe["rsi"] < 72)
                & (dataframe["adx"] > 20)
                & (dataframe["volume"] > 0)
            ),
            ["enter_long", "enter_tag"],
        ] = (1, "ta_ema_momentum_long")

        dataframe.loc[
            (
                (dataframe["ema_fast"] < dataframe["ema_slow"])
                & (dataframe["rsi"] < 50)
                & (dataframe["rsi"] > 28)
                & (dataframe["adx"] > 20)
                & (dataframe["volume"] > 0)
            ),
            ["enter_short", "enter_tag"],
        ] = (1, "ta_ema_momentum_short")
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe.loc[
            (dataframe["ema_fast"] < dataframe["ema_slow"]) & (dataframe["rsi"] < 45),
            ["exit_long", "exit_tag"],
        ] = (1, "ta_ema_cross_exit_long")
        dataframe.loc[
            (dataframe["ema_fast"] > dataframe["ema_slow"]) & (dataframe["rsi"] > 55),
            ["exit_short", "exit_tag"],
        ] = (1, "ta_ema_cross_exit_short")
        return dataframe

    # --- Strategy-Agnostic Pentagon Protocol Reference Integration ---

    def _get_free_margin(self) -> float:
        stake_currency = str(self.config.get("stake_currency", "USDT"))
        wallets = getattr(self, "wallets", None)
        if wallets is not None:
            try:
                val = float(wallets.get_free(stake_currency))
                if math.isfinite(val) and val > 0:
                    return val
            except Exception:
                logger.debug("Could not read free margin from wallets", exc_info=True)
        return 0.0

    def _get_pair_min_notional(self, pair: str) -> float:
        exchange = getattr(self.dp, "_exchange", None) if self.dp else None
        markets = getattr(exchange, "markets", None)
        if isinstance(markets, dict):
            market = markets.get(pair)
            if isinstance(market, dict):
                cost_min = (market.get("limits") or {}).get("cost", {}).get("min")
                if _is_num(cost_min) and float(cost_min) > 0:
                    return float(cost_min)
        return 0.0

    def _build_situation_metrics(self, pair: str) -> list[BriefMetric]:
        metrics: list[BriefMetric] = []
        if self.dp:
            try:
                df, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
            except Exception:
                df = None
            if df is not None and not df.empty:
                row = df.iloc[-1]
                ema_fast = row.get("ema_fast")
                ema_slow = row.get("ema_slow")
                if _is_num(ema_fast) and _is_num(ema_slow):
                    rel = (
                        ">"
                        if float(ema_fast) > float(ema_slow)
                        else ("<" if float(ema_fast) < float(ema_slow) else "=")
                    )
                    metrics.append(BriefMetric("EMA趋势", f"EMA9 {rel} EMA21", group="indicator"))
                rsi = row.get("rsi")
                if _is_num(rsi):
                    metrics.append(BriefMetric("RSI(14)", f"{float(rsi):.1f}", group="indicator"))
                adx = row.get("adx")
                if _is_num(adx):
                    metrics.append(BriefMetric("ADX(14)", f"{float(adx):.1f}", group="indicator"))
                atr = row.get("atr")
                if _is_num(atr):
                    metrics.append(BriefMetric("ATR", f"{float(atr):.2f}", group="indicator"))

        stake_currency = str(self.config.get("stake_currency", "USDT"))
        free_margin = self._get_free_margin()
        if free_margin > 0:
            metrics.append(
                BriefMetric("可用保证金", f"{free_margin:.2f} {stake_currency}", group="account")
            )
        max_open = self.config.get("max_open_trades", "-")
        try:
            open_cnt = Trade.get_open_trade_count()
            metrics.append(
                BriefMetric("当前持仓", f"{open_cnt}/{max_open}", group="account")
            )
        except Exception:
            metrics.append(BriefMetric("最大允许持仓", str(max_open), group="account"))
        return metrics

    def _build_retreat_plan(
        self,
        *,
        kind: str,
        pair: str,
        side: str,
        rate: float,
        leverage: float,
        sl_price: float | None,
        tp_price: float | None,
        expires_at: Any = None,
    ) -> RetreatPlan:
        """Build a live indicator-anchored Stop-Loss & Retreat Plan from current candle data."""
        ema_slow_val: float | None = None
        atr_val: float | None = None
        if self.dp:
            try:
                df, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
                if df is not None and not df.empty:
                    row = df.iloc[-1]
                    if _is_num(row.get("ema_slow")):
                        ema_slow_val = float(row["ema_slow"])
                    if _is_num(row.get("atr")):
                        atr_val = float(row["atr"])
            except Exception:
                logger.debug("Could not read candle data for retreat plan", exc_info=True)

        invalidation = ""
        if kind == "entry":
            ema_txt = (
                f" (当前 EMA21~{ema_slow_val:.2f})"
                if ema_slow_val is not None and abs(ema_slow_val) >= 100
                else (f" (当前 EMA21~{ema_slow_val:.4f})" if ema_slow_val is not None else "")
            )
            atr_txt = (
                f"; 单根 {self.timeframe} 反向波动超 1.5xATR (~{atr_val * 1.5:.2f}) 立即减仓"
                if atr_val is not None and atr_val > 0
                else ""
            )
            if side.lower() == "short":
                invalidation = (
                    f"{self.timeframe} 收盘 EMA9 重新上穿 EMA21{ema_txt} "
                    f"或 RSI(14) 站上 55, 空头失效即不等止损提前平仓{atr_txt}"
                )
            else:
                invalidation = (
                    f"{self.timeframe} 收盘 EMA9 重新下穿 EMA21{ema_txt} "
                    f"或 RSI(14) 跌破 45, 多头失效即不等止损提前平仓{atr_txt}"
                )

        return build_default_retreat_plan(
            kind="exit" if kind == "exit" else "entry",
            side=side,
            ref_price=rate,
            stoploss_price=sl_price,
            take_profit_price=tp_price,
            leverage=leverage,
            timeframe=self.timeframe,
            expires_at=expires_at,
            invalidation_exit=invalidation,
        )

    def _compute_sl_tp(
        self, rate: float, side: str, leverage: float
    ) -> tuple[float | None, float | None]:
        if not _is_num(rate) or rate <= 0:
            return None, None
        eff_lev = max(1.0, float(leverage or 1.0))
        sl_roi = abs(float(self.stoploss))
        tp_roi = (
            float(self.minimal_roi.get("0", 0.06))
            if isinstance(self.minimal_roi, dict)
            else 0.06
        )
        sl_delta = sl_roi / eff_lev
        tp_delta = tp_roi / eff_lev
        if side.lower() == "short":
            return _round_price_local(rate * (1.0 + sl_delta)), _round_price_local(
                rate * (1.0 - tp_delta)
            )
        return _round_price_local(rate * (1.0 - sl_delta)), _round_price_local(
            rate * (1.0 + tp_delta)
        )

    def _confirm_manual_entry(
        self,
        *,
        pair: str,
        amount: float,
        rate: float,
        entry_tag: str | None,
        side: str,
    ) -> bool:
        """Fail-closed human-in-the-loop gate for entry signals."""
        tag_str = str(entry_tag or "").strip()
        mgr = self.dp.get_approval_manager() if self.dp else None
        if tag_str.startswith("approved:"):
            if mgr is not None and mgr.consume_token(tag_str, pair=pair, side=side):
                return True
            logger.warning(
                "Denied entry for %s (%s): invalid, expired, or consumed token %s.",
                pair,
                side,
                tag_str,
            )
            return False

        # Only RPC._rpc_force_entry can issue a single-use force-entry permit; bare tag never passes
        if mgr is not None and mgr.consume_force_entry(pair, side):
            return True

        if not self.dp:
            return False

        dec: Any | None = None
        if self.config.get("llm", {}).get("enabled", False):
            dec = self.dp.get_llm_decision(pair)
            if not dec.is_actionable:
                self.dp.record_llm_gate_outcome(
                    dec.trace_id,
                    gate_outcome="degraded",
                    was_entry_candidate=True,
                    candidate_side=side,
                    ref_price=rate,
                )
                return False
            expected_action = "long" if side == "long" else "short"
            if dec.action != expected_action or dec.confidence < self.min_llm_confidence:
                self.dp.record_llm_gate_outcome(
                    dec.trace_id,
                    gate_outcome="blocked",
                    was_entry_candidate=True,
                    candidate_side=side,
                    ref_price=rate,
                )
                return False

        self._submit_manual_entry_brief(
            pair=pair,
            amount=amount,
            rate=rate,
            tag_str=tag_str,
            side=side,
            dec=dec,
        )
        if dec is not None and dec.trace_id:
            self.dp.record_llm_gate_outcome(
                dec.trace_id,
                gate_outcome="pending_approval",
                was_entry_candidate=True,
                candidate_side=side,
                ref_price=rate,
            )
        return False

    def _submit_manual_entry_brief(
        self,
        *,
        pair: str,
        amount: float,
        rate: float,
        tag_str: str,
        side: str,
        dec: Any | None,
    ) -> None:
        mgr = self.dp.get_approval_manager() if self.dp else None
        if mgr is None:
            return
        notional = round(float(amount) * float(rate), 4) if amount > 0 and rate > 0 else 0.0
        if dec is not None and dec.is_actionable and dec.risk_scale > 0:
            est_lev = max(1.0, round(self.max_leverage_cap * min(1.0, dec.risk_scale), 1))
        else:
            est_lev = 1.0
        est_stake = round(notional / est_lev, 4) if est_lev > 0 else notional
        sl_price, tp_price = self._compute_sl_tp(rate, side, est_lev)
        est_expires = datetime.now(UTC) + timedelta(seconds=mgr.ttl_secs)
        retreat_plan = self._build_retreat_plan(
            kind="entry",
            pair=pair,
            side=side,
            rate=rate,
            leverage=est_lev,
            sl_price=sl_price,
            tp_price=tp_price,
            expires_at=est_expires,
        )
        assess_points = [
            dec.reason
            if dec is not None and dec.reason
            else "TA 确定性动量信号触发。"
        ]
        risk_warnings = [
            f"最大杠杆上限 {self.max_leverage_cap:.1f}x",
            f"硬止损 {self.stoploss:.1%} (交易所 STOP_MARKET)",
        ]
        try:
            mgr.submit_signal(
                kind="entry",
                pair=pair,
                side=side,
                ref_price=rate,
                stake_amount=est_stake,
                leverage=est_lev,
                notional=notional,
                stoploss_price=sl_price,
                take_profit_price=tp_price,
                timeframe=self.timeframe,
                entry_tag=tag_str,
                confidence=dec.confidence if dec is not None else None,
                risk_scale=dec.risk_scale if dec is not None else None,
                trace_id=dec.trace_id if dec is not None else "",
                available_margin=self._get_free_margin(),
                min_notional=self._get_pair_min_notional(pair),
                strategy_name=type(self).__name__,
                situation_metrics=self._build_situation_metrics(pair),
                assessment_points=assess_points,
                risk_warnings=risk_warnings,
                retreat_plan=retreat_plan,
            )
        except Exception:
            logger.exception("Failed to submit entry signal for manual approval")

    def confirm_trade_entry(
        self,
        pair: str,
        order_type: str,
        amount: float,
        rate: float,
        time_in_force: str,
        current_time: datetime,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> bool:
        """Tick-level Qwen entry gate + fail-closed Human-in-the-Loop approval gate."""
        runmode_val = self.dp.runmode.value if self.dp else None
        if runmode_val is not None and runmode_val not in ("live", "dry_run"):
            return True

        if self.config.get("manual_approval_required", False):
            return self._confirm_manual_entry(
                pair=pair,
                amount=amount,
                rate=rate,
                entry_tag=entry_tag,
                side=side,
            )

        if not self.dp or not self.config.get("llm", {}).get("enabled", False):
            return True

        dec = self.dp.get_llm_decision(pair)
        if not dec.is_actionable:
            self.dp.record_llm_gate_outcome(
                dec.trace_id,
                gate_outcome="degraded",
                was_entry_candidate=True,
                candidate_side=side,
                ref_price=rate,
            )
            return False

        expected_action = "long" if side == "long" else "short"
        approved = dec.action == expected_action and dec.confidence >= self.min_llm_confidence
        self.dp.record_llm_gate_outcome(
            dec.trace_id,
            gate_outcome="approved" if approved else "blocked",
            was_entry_candidate=True,
            candidate_side=side,
            ref_price=rate,
        )
        return approved

    def confirm_trade_exit(
        self,
        pair: str,
        trade: Trade,
        order_type: str,
        amount: float,
        rate: float,
        time_in_force: str,
        exit_reason: str,
        current_time: datetime,
        **kwargs,
    ) -> bool:
        """Fail-closed manual exit approval gate while preserving emergency hard stop-loss."""
        if not self.config.get("manual_approval_required", False):
            return True

        runmode_val = self.dp.runmode.value if self.dp else None
        if runmode_val is not None and runmode_val not in ("live", "dry_run"):
            return True

        reason_str = str(exit_reason or "").strip()
        if reason_str in _HARD_SAFETY_EXIT_REASONS:
            return True

        mgr = self.dp.get_approval_manager() if self.dp else None
        # Bare/spoofed force_exit string without an RPC permit falls through to fail-closed brief
        if (
            reason_str == "force_exit"
            and mgr is not None
            and mgr.consume_exit_trade(getattr(trade, "id", None))
        ):
            return True

        if reason_str.startswith(("approved_exit:", "approved:")):
            return bool(mgr is not None and mgr.consume_token(reason_str, pair=pair))

        # Block automatic strategy/ROI/custom/LLM exits and emit Exit Pentagon Decision Brief
        if mgr is not None:
            side = "short" if getattr(trade, "is_short", False) else "long"
            trade_id = getattr(trade, "id", None)
            stake_amount = float(getattr(trade, "stake_amount", 0.0) or 0.0)
            lev = float(getattr(trade, "leverage", 1.0) or 1.0)
            notional = (
                round(float(amount) * float(rate), 4)
                if amount > 0 and rate > 0
                else round(stake_amount * lev, 4)
            )
            llm_on = bool(self.dp and self.config.get("llm", {}).get("enabled", False))
            dec = self.dp.get_llm_decision(pair) if llm_on else None
            assess_points = [
                dec.reason
                if dec is not None and dec.is_actionable and dec.reason
                else f"策略自动平仓信号触发 ({reason_str or 'exit_signal'}), 等待人工确认。"
            ]
            risk_warnings = [
                "自动信号平仓已拦截并转为人工审批",
                "交易所原生 STOP_MARKET 硬止损保持有效",
            ]
            est_expires = datetime.now(UTC) + timedelta(seconds=mgr.ttl_secs)
            exit_retreat = self._build_retreat_plan(
                kind="exit",
                pair=pair,
                side=side,
                rate=rate,
                leverage=lev,
                sl_price=getattr(trade, "stop_loss", None),
                tp_price=None,
                expires_at=est_expires,
            )
            try:
                mgr.submit_signal(
                    kind="exit",
                    pair=pair,
                    side=side,
                    trade_id=int(trade_id) if trade_id is not None else None,
                    ref_price=rate,
                    stake_amount=stake_amount,
                    leverage=lev,
                    notional=notional,
                    stoploss_price=getattr(trade, "stop_loss", None),
                    timeframe=self.timeframe,
                    entry_tag=reason_str or "auto_exit",
                    confidence=dec.confidence if dec is not None and dec.is_actionable else None,
                    risk_scale=dec.risk_scale if dec is not None and dec.is_actionable else None,
                    trace_id=dec.trace_id if dec is not None else "",
                    available_margin=self._get_free_margin(),
                    strategy_name=type(self).__name__,
                    situation_metrics=self._build_situation_metrics(pair),
                    assessment_points=assess_points,
                    risk_warnings=risk_warnings,
                    retreat_plan=exit_retreat,
                )
            except Exception:
                logger.exception("Failed to submit exit signal for manual approval")

        return False

    def custom_stake_amount(
        self,
        pair: str,
        current_time: datetime,
        current_rate: float,
        proposed_stake: float,
        min_stake: float | None,
        max_stake: float,
        leverage: float,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float:
        if not self.dp or self.dp.runmode.value not in ("live", "dry_run"):
            return proposed_stake
        # Preserve operator's exact 4-tier / custom stake on human-approved or RPC force entries
        tag_str = str(entry_tag or "").strip()
        mgr = self.dp.get_approval_manager()
        if mgr is not None:
            if tag_str.startswith("approved:") and mgr.has_valid_token(tag_str, pair=pair):
                return proposed_stake
            if mgr.has_force_entry_permit(pair, side):
                return proposed_stake
        dec = self.dp.get_llm_decision(pair)
        if dec.is_actionable and dec.risk_scale > 0:
            scaled = proposed_stake * min(1.0, max(0.25, dec.risk_scale))
            floor_stake = min_stake or 0.0
            return max(floor_stake, min(max_stake, scaled))
        return proposed_stake

    def leverage(
        self,
        pair: str,
        current_time: datetime,
        current_rate: float,
        proposed_leverage: float,
        max_leverage: float,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float:
        base_cap = min(self.max_leverage_cap, max_leverage)
        if not self.dp or self.dp.runmode.value not in ("live", "dry_run"):
            return base_cap
        dec = self.dp.get_llm_decision(pair)
        if dec.is_actionable and dec.risk_scale > 0:
            return max(1.0, round(base_cap * min(1.0, dec.risk_scale), 1))
        return 1.0

    def custom_exit(
        self,
        pair: str,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        **kwargs,
    ) -> str | bool | None:
        if not self.dp or self.dp.runmode.value not in ("live", "dry_run"):
            return None
        dec = self.dp.get_llm_decision(pair)
        if dec.is_actionable and dec.action == "exit" and dec.confidence >= 0.7:
            return "llm_risk_exit"
        return None


def _round_price_local(value: float) -> float:
    av = abs(value)
    if av >= 1000:
        return round(value, 2)
    if av >= 1:
        return round(value, 4)
    if av >= 0.01:
        return round(value, 6)
    return round(value, 8)


def _is_num(value: Any) -> bool:
    try:
        return value is not None and math.isfinite(float(value))
    except (TypeError, ValueError):
        return False
