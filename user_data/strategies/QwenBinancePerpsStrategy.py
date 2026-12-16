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

import pandas as pd
import talib.abstract as ta
from pandas import DataFrame

from freqtrade.enums import CandleType, RunMode
from freqtrade.exchange import timeframe_to_seconds
from freqtrade.llm.council import DEFAULT_MAX_ENTRY_DRIFT_BPS, check_entry_drift_bps
from freqtrade.llm.types import CouncilDecision
from freqtrade.persistence import Trade
from freqtrade.rpc.approval import resolve_pair_min_notional, resolve_tradable_margin
from freqtrade.rpc.brief_protocol import (
    BriefMetric,
    RetreatPlan,
    build_default_retreat_plan,
    ceil_usdt,
)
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


_BINANCE_OI_TIMEFRAMES: frozenset[str] = frozenset(
    {"5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d"}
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

    @property
    def protections(self) -> list[dict[str, Any]]:
        """Per-pair protections (global account drawdown is owned solely by LLM HaltEvaluator)."""
        return [
            {
                "method": "CooldownPeriod",
                "stop_duration_candles": 3,
            },
            {
                "method": "StoplossGuard",
                "lookback_period_candles": 24,
                "trade_limit": 2,
                "stop_duration_candles": 12,
                "only_per_pair": True,
            },
        ]

    def bot_loop_start(self, current_time: datetime, **kwargs) -> None:
        """Clear per-tick immutable decision cache on every bot loop iteration."""
        self._tick_cache_active = True
        self._tick_decision_cache: dict[str, tuple[Any, CouncilDecision | None, int | None]] = {}

    def _log_once(self, key: tuple[Any, ...], level: int, msg: str, *args: Any) -> None:
        """Emit a log entry once per unique key (bounded FIFO dict) to prevent 5s tick log spam."""
        seen: dict[tuple[Any, ...], None] | None = getattr(self, "_logged_keys", None)
        if seen is None:
            seen = {}
            self._logged_keys = seen
        if key in seen:
            return
        if len(seen) >= 256:
            seen.pop(next(iter(seen)))
        seen[key] = None
        logger.log(level, msg, *args)

    def _record_gate_once(
        self,
        trace_id: str,
        *,
        gate_outcome: str,
        was_entry_candidate: bool = True,
        candidate_side: str = "",
        ref_price: float | None = None,
    ) -> None:
        """Record an audit gate outcome once per `(trace_id, gate_outcome, candidate_side)`."""
        if not trace_id or not self.dp:
            return
        seen: dict[tuple[str, str, str], None] | None = getattr(self, "_recorded_gate_keys", None)
        if seen is None:
            seen = {}
            self._recorded_gate_keys = seen
        key = (trace_id, gate_outcome, candidate_side)
        if key in seen:
            return
        if len(seen) >= 256:
            seen.pop(next(iter(seen)))
        seen[key] = None
        self.dp.record_llm_gate_outcome(
            trace_id,
            gate_outcome=gate_outcome,
            was_entry_candidate=was_entry_candidate,
            candidate_side=candidate_side,
            ref_price=ref_price,
        )

    def _oi_timeframe(self) -> str:
        """Return an open-interest timeframe supported by Binance `openInterestHist`."""
        return self.timeframe if self.timeframe in _BINANCE_OI_TIMEFRAMES else "5m"

    def informative_pairs(self) -> list[tuple[str, str, str]]:
        """Subscribe to funding rate & open interest informative feeds on live/dry-run futures."""
        if not self.dp or str(self.config.get("trading_mode", "")).lower() != "futures":
            return []
        if self.dp.runmode not in (RunMode.LIVE, RunMode.DRY_RUN):
            return []
        try:
            pairs = self.dp.current_whitelist()
        except Exception:
            return []
        if not pairs:
            return []
        exchange = getattr(self.dp, "_exchange", None)
        check_support = getattr(exchange, "check_candle_type_support", None)
        supports_fr = (
            check_support(CandleType.FUNDING_RATE) is True if callable(check_support) else False
        )
        supports_oi = (
            check_support(CandleType.OPEN_INTEREST) is True if callable(check_support) else False
        )
        fr_tf = "1h"
        if supports_fr:
            try:
                fr_tf = str(self.dp.get_funding_rate_timeframe() or "1h")
            except Exception:
                fr_tf = "1h"
        oi_tf = self._oi_timeframe()
        info_pairs: list[tuple[str, str, str]] = []
        for pair in pairs:
            if supports_fr:
                info_pairs.append((pair, fr_tf, CandleType.FUNDING_RATE.value))
            if supports_oi:
                info_pairs.append((pair, oi_tf, CandleType.OPEN_INTEREST.value))
        return info_pairs

    @staticmethod
    def _merge_asof_column(
        dataframe: DataFrame,
        informative: DataFrame,
        value_col: str,
        target_col: str,
        *,
        tolerance: pd.Timedelta | None = None,
    ) -> None:
        """Backward-align `value_col` from `informative` onto `dataframe` by UTC `date`."""
        if (
            dataframe.empty
            or informative.empty
            or "date" not in dataframe.columns
            or "date" not in informative.columns
            or value_col not in informative.columns
        ):
            return
        left_dates = pd.to_datetime(dataframe["date"], utc=True, errors="coerce").dt.as_unit("ns")
        right_dates = pd.to_datetime(informative["date"], utc=True, errors="coerce").dt.as_unit(
            "ns"
        )
        right = (
            pd.DataFrame(
                {
                    "_date_ns": right_dates.to_numpy(),
                    target_col: pd.to_numeric(informative[value_col], errors="coerce").to_numpy(),
                }
            )
            .dropna(subset=["_date_ns", target_col])
            .sort_values("_date_ns", kind="mergesort")
            .drop_duplicates(subset=["_date_ns"], keep="last")
        )
        if right.empty:
            return
        left_all = pd.DataFrame(
            {"_orig_pos": range(len(dataframe)), "_date_ns": left_dates.to_numpy()}
        )
        left_valid = left_all.dropna(subset=["_date_ns"]).sort_values("_date_ns", kind="mergesort")
        if left_valid.empty:
            return
        merge_kwargs: dict[str, Any] = {"on": "_date_ns", "direction": "backward"}
        if tolerance is not None:
            merge_kwargs["tolerance"] = tolerance
        merged = pd.merge_asof(left_valid, right, **merge_kwargs)
        result = pd.Series(float("nan"), index=range(len(dataframe)), dtype="float64")
        result.iloc[merged["_orig_pos"].to_numpy()] = merged[target_col].to_numpy()
        dataframe[target_col] = result.to_numpy()

    def _load_funding_rate_feature(
        self, dataframe: DataFrame, pair: str, candle_ts: int | None
    ) -> None:
        try:
            fr_tf = "1h"
            get_fr_tf = getattr(self.dp, "get_funding_rate_timeframe", None)
            if callable(get_fr_tf):
                raw_tf = get_fr_tf()
                if isinstance(raw_tf, str) and raw_tf:
                    fr_tf = raw_tf
            fr_df = self.dp.get_pair_dataframe(pair, fr_tf, CandleType.FUNDING_RATE)
            if isinstance(fr_df, DataFrame) and not fr_df.empty:
                src_col = "funding_rate" if "funding_rate" in fr_df.columns else "open"
                self._merge_asof_column(dataframe, fr_df, src_col, "funding_rate")
        except Exception as exc:
            self._log_once(
                ("perps_fr_hist_err", pair, candle_ts),
                logging.WARNING,
                "Failed loading funding_rate informative df: pair=%s candle_ts=%s err=%s",
                pair,
                candle_ts,
                exc,
            )

        try:
            fr_info = self.dp.funding_rate(pair)
            if not isinstance(fr_info, dict):
                return
            raw_fr = fr_info.get("fundingRate")
            if not isinstance(raw_fr, bool) and _is_num(raw_fr):
                dataframe.loc[dataframe.index[-1], "funding_rate"] = float(raw_fr)
            raw_mp = fr_info.get("markPrice")
            if not isinstance(raw_mp, bool) and _is_num(raw_mp) and float(raw_mp) > 0:
                dataframe.loc[dataframe.index[-1], "mark_price"] = float(raw_mp)
        except Exception as exc:
            self._log_once(
                ("perps_fr_live_err", pair, candle_ts),
                logging.WARNING,
                "Failed fetching live funding_rate: pair=%s candle_ts=%s err=%s",
                pair,
                candle_ts,
                exc,
            )

    def _load_open_interest_feature(
        self, dataframe: DataFrame, pair: str, candle_ts: int | None
    ) -> None:
        try:
            oi_tf = self._oi_timeframe()
            oi_df = self.dp.get_pair_dataframe(pair, oi_tf, CandleType.OPEN_INTEREST)
            if not isinstance(oi_df, DataFrame) or oi_df.empty or "date" not in oi_df.columns:
                return
            oi_work = oi_df.copy()
            oi_col = "open_interest_amount"
            if (
                oi_col not in oi_work.columns
                or pd.to_numeric(oi_work[oi_col], errors="coerce").dropna().empty
            ):
                oi_col = "open_interest_value"
            if oi_col not in oi_work.columns:
                return
            oi_work["date"] = pd.to_datetime(oi_work["date"], utc=True, errors="coerce").dt.as_unit(
                "ns"
            )
            oi_work = (
                oi_work.dropna(subset=["date"])
                .sort_values("date", kind="mergesort")
                .drop_duplicates(subset=["date"], keep="last")
                .reset_index(drop=True)
            )
            if len(oi_work) < 2:
                return
            oi_tf_secs = timeframe_to_seconds(oi_tf)
            oi_series = pd.to_numeric(oi_work[oi_col], errors="coerce").replace(0, float("nan"))
            chg = oi_series.pct_change(fill_method=None) * 100.0
            # Mask multi-bar gaps so an N-bar jump is not reported as a single-bar OI change.
            gap_secs = oi_work["date"].diff().dt.total_seconds()
            chg = chg.where(gap_secs <= oi_tf_secs * 1.5)
            oi_work["_oi_chg_pct"] = chg
            self._merge_asof_column(
                dataframe,
                oi_work,
                "_oi_chg_pct",
                "open_interest_change_pct",
                tolerance=pd.Timedelta(seconds=max(oi_tf_secs * 3, 900)),
            )
        except Exception as exc:
            self._log_once(
                ("perps_oi_err", pair, candle_ts),
                logging.WARNING,
                "Failed loading open_interest informative df: pair=%s candle_ts=%s err=%s",
                pair,
                candle_ts,
                exc,
            )

    def _populate_perps_features(self, dataframe: DataFrame, pair: str) -> None:
        """Populate funding_rate, mark_price, and open_interest_change_pct for futures candles."""
        for col in ("funding_rate", "open_interest_change_pct", "mark_price"):
            if col not in dataframe.columns:
                dataframe[col] = float("nan")

        if (
            dataframe.empty
            or not pair
            or not self.dp
            or str(self.config.get("trading_mode", "")).lower() != "futures"
            or self.dp.runmode not in (RunMode.LIVE, RunMode.DRY_RUN)
        ):
            return

        candle_ts = _df_last_candle_ts(dataframe)
        self._load_funding_rate_feature(dataframe, pair, candle_ts)
        self._load_open_interest_feature(dataframe, pair, candle_ts)

        last_fr = dataframe.iloc[-1].get("funding_rate")
        last_oi = dataframe.iloc[-1].get("open_interest_change_pct")
        last_mp = dataframe.iloc[-1].get("mark_price")
        if not _is_num(last_fr):
            self._log_once(
                ("perps_fr_missing", pair, candle_ts),
                logging.WARNING,
                "Perps feature funding_rate unavailable after refresh: pair=%s candle_ts=%s "
                "oi_chg_pct=%s",
                pair,
                candle_ts,
                round(float(last_oi), 4) if _is_num(last_oi) else None,
            )
        else:
            self._log_once(
                ("perps_ok", pair, candle_ts),
                logging.INFO,
                "Perps features populated: pair=%s candle_ts=%s funding_rate=%.6f "
                "oi_chg_pct=%s mark_price=%s",
                pair,
                candle_ts,
                float(last_fr),
                f"{float(last_oi):.4f}%" if _is_num(last_oi) else "N/A",
                f"{float(last_mp):.4f}" if _is_num(last_mp) else "N/A",
            )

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
        self._populate_perps_features(dataframe, str((metadata or {}).get("pair") or ""))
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

    def _latest_candle_ts(self, pair: str) -> int | None:
        if not self.dp:
            return None
        try:
            df, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        except Exception:
            return None
        return _df_last_candle_ts(df)

    def _is_llm_in_flight(self, pair: str, candle_ts: int | None) -> bool:
        if not self.dp or candle_ts is None:
            return False
        checker = getattr(self.dp, "is_llm_in_flight", None)
        return bool(callable(checker) and checker(pair, candle_ts) is True)

    def _is_llm_entry_halted(self) -> bool:
        if not self.dp:
            return False
        checker = getattr(self.dp, "is_llm_entry_halted", None)
        return bool(callable(checker) and checker() is True)

    def _get_tick_council_decision(
        self, pair: str
    ) -> tuple[Any, CouncilDecision | None, int | None]:
        """Return (LLMDecision, CouncilDecision | None, candle_ts) cached per tick.

        NEVER caches PENDING_IN_FLIGHT so fresh results are visible immediately on the next tick.
        """
        use_cache = bool(getattr(self, "_tick_cache_active", False))
        cache: dict[str, tuple[Any, CouncilDecision | None, int | None]] | None = getattr(
            self, "_tick_decision_cache", None
        )
        if use_cache and cache is not None and pair in cache:
            return cache[pair]

        candle_ts = self._latest_candle_ts(pair)
        in_flight = self._is_llm_in_flight(pair, candle_ts)
        if candle_ts is not None:
            dec = self.dp.get_llm_decision(pair, expected_candle_ts=candle_ts)
        else:
            dec = self.dp.get_llm_decision(pair)

        raw_council = (
            self.dp.get_llm_council_decision(pair)
            if self.dp and hasattr(self.dp, "get_llm_council_decision")
            else None
        )
        council_dec = raw_council if isinstance(raw_council, CouncilDecision) else None
        result = (dec, council_dec, candle_ts)
        if use_cache and cache is not None and not in_flight:
            cache[pair] = result
        return result

    def _get_llm_decision(self, pair: str) -> tuple[Any, int | None]:
        dec, _council_dec, candle_ts = self._get_tick_council_decision(pair)
        return dec, candle_ts

    def _max_entry_drift_bps(self) -> float:
        raw = self.config.get("llm", {}).get("max_entry_drift_bps", DEFAULT_MAX_ENTRY_DRIFT_BPS)
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return DEFAULT_MAX_ENTRY_DRIFT_BPS
        return val if math.isfinite(val) and val >= 0.0 else DEFAULT_MAX_ENTRY_DRIFT_BPS

    def _exchange_floors_leverage(self) -> bool:
        exchange = getattr(self.dp, "_exchange", None) if self.dp else None
        ft_has = getattr(exchange, "_ft_has", None)
        if isinstance(ft_has, dict) and "floor_leverage" in ft_has:
            return ft_has.get("floor_leverage") is True
        ex_name = str(self.config.get("exchange", {}).get("name", "")).lower()
        trading_mode = str(self.config.get("trading_mode", "")).lower()
        return ex_name == "binance" and trading_mode == "futures"

    def _get_pair_base_leverage_cap(self, pair: str, max_leverage: float | None = None) -> float:
        cap = float(self.max_leverage_cap)
        if max_leverage is not None and _is_num(max_leverage) and float(max_leverage) >= 1.0:
            cap = min(cap, float(max_leverage))
        else:
            exchange = getattr(self.dp, "_exchange", None) if self.dp else None
            get_max_lev = getattr(exchange, "get_max_leverage", None)
            if callable(get_max_lev):
                try:
                    ex_cap = get_max_lev(pair, None)
                    if not isinstance(ex_cap, bool) and _is_num(ex_cap) and float(ex_cap) >= 1.0:
                        cap = min(cap, float(ex_cap))
                except Exception:
                    logger.debug("Could not query max leverage for %s", pair, exc_info=True)
        return max(1.0, cap)

    def _resolve_effective_leverage(
        self,
        *,
        pair: str,
        base_cap: float,
        dec: Any | None,
        candle_ts: int | None = None,
    ) -> float:
        """Compute exchange-aligned leverage (single source of truth for orders and briefs)."""
        if dec is not None and dec.is_actionable and dec.risk_scale > 0:
            scale = min(1.0, max(0.0, float(dec.risk_scale)))
            raw = max(1.0, float(base_cap) * scale)
        else:
            raw = 1.0
        if self._exchange_floors_leverage():
            eff = max(1.0, float(math.floor(round(raw, 6))))
            if not math.isclose(eff, raw, rel_tol=0.0, abs_tol=1e-6):
                self._log_once(
                    ("lev_floor", pair, candle_ts, round(raw, 4), eff),
                    logging.INFO,
                    "Leverage floored for integer-only exchange: pair=%s candle_ts=%s "
                    "base_cap=%.1fx risk_scale=%s raw=%.4fx -> effective=%.1fx",
                    pair,
                    candle_ts,
                    base_cap,
                    getattr(dec, "risk_scale", None),
                    raw,
                    eff,
                )
            return eff
        return max(1.0, round(raw, 1))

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

    def _get_brief_available_margin(self, safety_ratio: float) -> float:
        """Align brief available_margin with live tradable margin used at approval execution."""
        wallets = getattr(self, "wallets", None)
        tradable = resolve_tradable_margin(
            wallets,
            self.config,
            safety_ratio=safety_ratio,
            fallback=self._get_free_margin(),
        )
        if tradable <= 0:
            return self._get_free_margin()
        eff_ratio = min(0.95, max(0.1, float(safety_ratio)))
        return round(tradable / eff_ratio, 4)

    def _get_pair_min_notional(
        self, pair: str, *, rate: float = 0.0, leverage: float = 1.0
    ) -> float:
        exchange = getattr(self.dp, "_exchange", None) if self.dp else None
        return resolve_pair_min_notional(
            exchange,
            pair,
            ref_price=rate,
            leverage=leverage,
            stoploss=self.stoploss,
        )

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
                fr = row.get("funding_rate")
                if _is_num(fr):
                    metrics.append(
                        BriefMetric("资金费率", f"{float(fr) * 100:+.4f}%", group="market")
                    )
                oi_chg = row.get("open_interest_change_pct")
                if _is_num(oi_chg):
                    metrics.append(
                        BriefMetric("持仓量变化", f"{float(oi_chg):+.2f}%", group="market")
                    )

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
                logger.info(
                    "Approved manual entry token consumed: pair=%s side=%s token=%s rate=%s",
                    pair,
                    side,
                    tag_str,
                    rate,
                )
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
            logger.info(
                "RPC force-entry permit consumed: pair=%s side=%s rate=%s", pair, side, rate
            )
            return True

        if not self.dp:
            return False

        dec: Any | None = None
        council_dec: CouncilDecision | None = None
        candle_ts = self._latest_candle_ts(pair)
        if self.config.get("llm", {}).get("enabled", False):
            dec, council_dec, candle_ts = self._get_tick_council_decision(pair)
            if not dec.is_actionable:
                if self._is_llm_in_flight(pair, candle_ts):
                    # First-tick silent defer while inference is still running
                    return False
                self._log_once(
                    ("entry_degraded", pair, side, candle_ts, dec.candle_ts, dec.error_class.value),
                    logging.INFO,
                    "Entry gate deferred/degraded: pair=%s side=%s candle_ts=%s "
                    "dec_candle_ts=%s error=%s reason=%s",
                    pair,
                    side,
                    candle_ts,
                    dec.candle_ts,
                    dec.error_class.value,
                    dec.reason,
                )
                self._record_gate_once(
                    dec.trace_id,
                    gate_outcome="degraded",
                    was_entry_candidate=True,
                    candidate_side=side,
                    ref_price=rate,
                )
                return False
            expected_action = "long" if side == "long" else "short"
            if dec.action != expected_action or dec.confidence < self.min_llm_confidence:
                self._log_once(
                    ("entry_blocked", pair, side, candle_ts, dec.trace_id),
                    logging.INFO,
                    "Entry gate blocked by LLM: pair=%s side=%s candle_ts=%s trace_id=%s "
                    "dec_action=%s conf=%.2f min_conf=%.2f",
                    pair,
                    side,
                    candle_ts,
                    dec.trace_id,
                    dec.action,
                    dec.confidence,
                    self.min_llm_confidence,
                )
                self._record_gate_once(
                    dec.trace_id,
                    gate_outcome="blocked",
                    was_entry_candidate=True,
                    candidate_side=side,
                    ref_price=rate,
                )
                return False
            if council_dec is not None and council_dec.ref_price is not None:
                max_drift = self._max_entry_drift_bps()
                drift_ok, drift_bps = check_entry_drift_bps(
                    rate, council_dec.ref_price, max_drift
                )
                if not drift_ok:
                    self._log_once(
                        ("entry_drift_blocked", pair, side, candle_ts, dec.trace_id),
                        logging.INFO,
                        "Entry gate blocked by price drift: pair=%s side=%s rate=%s ref_price=%s "
                        "drift_bps=%s max_drift_bps=%.1f",
                        pair,
                        side,
                        rate,
                        council_dec.ref_price,
                        drift_bps,
                        max_drift,
                    )
                    self._record_gate_once(
                        dec.trace_id,
                        gate_outcome="blocked",
                        was_entry_candidate=True,
                        candidate_side=side,
                        ref_price=rate,
                    )
                    return False

        sig, created = self._submit_manual_entry_brief(
            pair=pair,
            amount=amount,
            rate=rate,
            tag_str=tag_str,
            side=side,
            dec=dec,
            council_dec=council_dec,
            candle_ts=candle_ts,
        )
        if created and dec is not None and dec.trace_id:
            self._record_gate_once(
                dec.trace_id,
                gate_outcome="pending_approval",
                was_entry_candidate=True,
                candidate_side=side,
                ref_price=rate,
            )
            logger.info(
                "Entry gate queued for manual approval: pair=%s side=%s candle_ts=%s "
                "signal_id=%s trace_id=%s lev=%.1fx",
                pair,
                side,
                candle_ts,
                getattr(sig, "id", "-"),
                dec.trace_id,
                getattr(sig, "leverage", 1.0),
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
        council_dec: CouncilDecision | None = None,
        candle_ts: int | None = None,
    ) -> tuple[Any | None, bool]:
        mgr = self.dp.get_approval_manager() if self.dp else None
        if mgr is None:
            return None, False
        notional = round(float(amount) * float(rate), 4) if amount > 0 and rate > 0 else 0.0
        base_cap = self._get_pair_base_leverage_cap(pair)
        est_lev = self._resolve_effective_leverage(
            pair=pair, base_cap=base_cap, dec=dec, candle_ts=candle_ts
        )
        est_stake = round(notional / est_lev, 4) if est_lev > 0 else notional
        safety_ratio = getattr(mgr, "tradable_safety_ratio", 0.95)
        brief_avail = self._get_brief_available_margin(safety_ratio)
        min_notional = self._get_pair_min_notional(pair, rate=rate, leverage=est_lev)
        tradable_margin = round(brief_avail * safety_ratio, 4) if brief_avail > 0 else 0.0
        if (
            min_notional > 0
            and tradable_margin > 0
            and (tradable_margin * est_lev) + 1e-9 < min_notional
        ):
            min_stake_req = ceil_usdt(min_notional / est_lev)
            self._log_once(
                ("entry_below_min_notional", pair, side, candle_ts, round(min_notional, 2)),
                logging.INFO,
                "Entry brief skipped (unexecutable min notional): pair=%s side=%s candle_ts=%s "
                "tradable_margin=%.2f lev=%.1fx max_notional=%.2f < min_notional=%.2f "
                "(min_stake=%.2f)",
                pair,
                side,
                candle_ts,
                tradable_margin,
                est_lev,
                tradable_margin * est_lev,
                min_notional,
                min_stake_req,
            )
            return None, False
        if min_notional > 0 and est_stake * est_lev + 1e-9 < min_notional:
            min_stake_req = ceil_usdt(min_notional / est_lev)
            if tradable_margin <= 0 or min_stake_req <= tradable_margin + 1e-9:
                est_stake = min_stake_req
                notional = round(est_stake * est_lev, 4)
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
            f"最大杠杆上限 {base_cap:.1f}x",
            f"硬止损 {self.stoploss:.1%} (交易所 STOP_MARKET)",
        ]
        try:
            submit_kwargs: dict[str, Any] = {
                "kind": "entry",
                "pair": pair,
                "side": side,
                "ref_price": rate,
                "stake_amount": est_stake,
                "leverage": est_lev,
                "notional": notional,
                "stoploss_price": sl_price,
                "take_profit_price": tp_price,
                "timeframe": self.timeframe,
                "entry_tag": tag_str,
                "confidence": dec.confidence if dec is not None else None,
                "risk_scale": dec.risk_scale if dec is not None else None,
                "trace_id": dec.trace_id if dec is not None else "",
                "available_margin": brief_avail,
                "min_notional": min_notional,
                "strategy_name": type(self).__name__,
                "situation_metrics": self._build_situation_metrics(pair),
                "assessment_points": assess_points,
                "risk_warnings": risk_warnings,
                "retreat_plan": retreat_plan,
            }
            if council_dec is not None:
                submit_kwargs["run_id"] = council_dec.run_id
                submit_kwargs["binding_epoch"] = council_dec.binding_epoch
            return mgr.submit_signal(**submit_kwargs)
        except Exception:
            logger.exception("Failed to submit entry signal for manual approval")
            return None, False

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

        # Fast early-exit optimization when persistent LLM entry halt latch is active
        if self._is_llm_entry_halted():
            self._log_once(
                ("entry_halted", pair, side),
                logging.WARNING,
                "Entry gate fast-rejected by persistent LLM halt latch: pair=%s side=%s",
                pair,
                side,
            )
            return False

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

        dec, council_dec, candle_ts = self._get_tick_council_decision(pair)
        if not dec.is_actionable:
            if self._is_llm_in_flight(pair, candle_ts):
                # First-tick silent defer while inference is still in-flight
                return False
            self._log_once(
                ("auto_degraded", pair, side, candle_ts, dec.candle_ts, dec.error_class.value),
                logging.INFO,
                "Auto entry gate degraded: pair=%s side=%s candle_ts=%s dec_candle_ts=%s "
                "error=%s reason=%s",
                pair,
                side,
                candle_ts,
                dec.candle_ts,
                dec.error_class.value,
                dec.reason,
            )
            self._record_gate_once(
                dec.trace_id,
                gate_outcome="degraded",
                was_entry_candidate=True,
                candidate_side=side,
                ref_price=rate,
            )
            return False

        expected_action = "long" if side == "long" else "short"
        approved = dec.action == expected_action and dec.confidence >= self.min_llm_confidence
        if approved and council_dec is not None and council_dec.ref_price is not None:
            max_drift = self._max_entry_drift_bps()
            drift_ok, drift_bps = check_entry_drift_bps(rate, council_dec.ref_price, max_drift)
            if not drift_ok:
                self._log_once(
                    ("auto_drift_blocked", pair, side, candle_ts, dec.trace_id),
                    logging.INFO,
                    "Auto entry gate blocked by price drift: pair=%s side=%s rate=%s "
                    "ref_price=%s drift_bps=%s max_drift_bps=%.1f",
                    pair,
                    side,
                    rate,
                    council_dec.ref_price,
                    drift_bps,
                    max_drift,
                )
                approved = False
        self._log_once(
            ("auto_gate", pair, side, candle_ts, dec.trace_id, approved),
            logging.INFO,
            "Auto entry gate %s: pair=%s side=%s candle_ts=%s trace_id=%s "
            "dec_action=%s conf=%.2f min_conf=%.2f",
            "approved" if approved else "blocked",
            pair,
            side,
            candle_ts,
            dec.trace_id,
            dec.action,
            dec.confidence,
            self.min_llm_confidence,
        )
        self._record_gate_once(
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
            dec, exit_council_dec, _ = (
                self._get_tick_council_decision(pair) if llm_on else (None, None, None)
            )
            is_llm_exit = reason_str == "llm_risk_exit"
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
                exit_submit_kwargs: dict[str, Any] = {
                    "kind": "exit",
                    "pair": pair,
                    "side": side,
                    "trade_id": int(trade_id) if trade_id is not None else None,
                    "ref_price": rate,
                    "stake_amount": stake_amount,
                    "leverage": lev,
                    "notional": notional,
                    "stoploss_price": getattr(trade, "stop_loss", None),
                    "timeframe": self.timeframe,
                    "entry_tag": reason_str or "auto_exit",
                    "confidence": dec.confidence if dec is not None and dec.is_actionable else None,
                    "risk_scale": dec.risk_scale if dec is not None and dec.is_actionable else None,
                    "trace_id": (dec.trace_id if is_llm_exit and dec is not None else ""),
                    "available_margin": self._get_free_margin(),
                    "strategy_name": type(self).__name__,
                    "situation_metrics": self._build_situation_metrics(pair),
                    "assessment_points": assess_points,
                    "risk_warnings": risk_warnings,
                    "retreat_plan": exit_retreat,
                }
                if is_llm_exit and exit_council_dec is not None:
                    exit_submit_kwargs["run_id"] = exit_council_dec.run_id
                    exit_submit_kwargs["binding_epoch"] = exit_council_dec.binding_epoch
                sig, created = mgr.submit_signal(**exit_submit_kwargs)
                if created:
                    logger.info(
                        "Auto exit intercepted for manual approval: pair=%s trade_id=%s "
                        "side=%s reason=%s rate=%s signal_id=%s",
                        pair,
                        trade_id,
                        side,
                        reason_str or "auto_exit",
                        rate,
                        getattr(sig, "id", "-"),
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
        dec, _ = self._get_llm_decision(pair)
        if dec.is_actionable and dec.risk_scale > 0:
            # Apply risk_scale linearly to total notional exposure (stake * leverage) rather
            # than squaring it across both leverage() and custom_stake_amount().
            target_scale = min(1.0, max(0.25, float(dec.risk_scale)))
            base_cap = self._get_pair_base_leverage_cap(pair)
            eff_lev = max(1.0, float(leverage or 1.0))
            stake_factor = min(1.0, max(0.25, (target_scale * base_cap) / eff_lev))
            scaled = proposed_stake * stake_factor
            floor_stake = min_stake or 0.0
            final_stake = max(floor_stake, min(max_stake, scaled))
            logger.debug(
                "Stake sizing: pair=%s proposed=%.4f target_scale=%.2f base_cap=%.1f "
                "eff_lev=%.1f stake_factor=%.3f final=%.4f min=%s max=%.4f",
                pair,
                proposed_stake,
                target_scale,
                base_cap,
                eff_lev,
                stake_factor,
                final_stake,
                min_stake,
                max_stake,
            )
            return final_stake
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
        base_cap = self._get_pair_base_leverage_cap(pair, max_leverage=max_leverage)
        if not self.dp or self.dp.runmode.value not in ("live", "dry_run"):
            return (
                max(1.0, float(math.floor(round(base_cap, 6))))
                if self._exchange_floors_leverage()
                else base_cap
            )
        dec, candle_ts = self._get_llm_decision(pair)
        return self._resolve_effective_leverage(
            pair=pair, base_cap=base_cap, dec=dec, candle_ts=candle_ts
        )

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
        dec, _ = self._get_llm_decision(pair)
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


def _df_last_candle_ts(df: DataFrame | None) -> int | None:
    if df is None or df.empty or "date" not in df.columns:
        return None
    raw_date = df.iloc[-1].get("date")
    if raw_date is not None and hasattr(raw_date, "timestamp"):
        try:
            if type(raw_date) is datetime and raw_date.tzinfo is None:
                return int(raw_date.replace(tzinfo=UTC).timestamp())
            return int(raw_date.timestamp())
        except (TypeError, ValueError, OSError):
            return None
    return None


def _is_num(value: Any) -> bool:
    try:
        return value is not None and math.isfinite(float(value))
    except (TypeError, ValueError):
        return False
