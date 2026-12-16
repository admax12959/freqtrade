"""Binance USD-M Perpetual Futures strategy integrating native Qwen 4 tick-level gating.

Design principles:
- Deterministic TA generates candidate signals in populate_entry_trend.
- Native LLMManager runs asynchronously on Colab G4 (port 8001); it NEVER blocks process().
- Tick-evaluated callbacks (confirm_trade_entry, custom_exit, leverage, custom_stake_amount)
  consume dp.get_llm_decision(pair) in O(1) and degrade safely on TIMEOUT/STALE_TTL/CIRCUIT_OPEN.
- Exchange-native STOP_MARKET (stoploss_on_exchange) always remains the hard safety net.
"""

from __future__ import annotations

from datetime import datetime

import talib.abstract as ta
from pandas import DataFrame

from freqtrade.persistence import Trade
from freqtrade.strategy import IStrategy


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
        """Tick-level Qwen entry gate: O(1) cache read + non-blocking audit outcome writeback."""
        if not self.dp or not self.config.get("llm", {}).get("enabled", False):
            return True
        if self.dp.runmode.value not in ("live", "dry_run"):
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
