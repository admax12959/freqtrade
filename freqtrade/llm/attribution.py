# ruff: noqa: RUF001
"""Explicit-state forward-return materializer, reconciler, and zero-tradesv3 two-ledger engine."""

from __future__ import annotations

import logging
import math
import sqlite3
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pandas as pd
from sqlalchemy import create_engine, text

from freqtrade.constants import Config
from freqtrade.data.history import get_datahandler
from freqtrade.enums import CandleType
from freqtrade.llm.store import LLMStore
from freqtrade.llm.types import (
    AttributionEventType,
    ErrorClass,
    ExecutionStatus,
    ForwardStatus,
    HumanDecision,
    LiveAttributionGroup,
    LiveAttributionOut,
    LiveAttributionSummary,
    LiveLedgerRow,
    LLMRole,
    MachineLedgerRow,
    OrderAttributionOut,
    ReconciliationBatchDTO,
    TradeOutcomeRecord,
    TriggerSource,
)


logger = logging.getLogger(__name__)

COUNTERFACTUAL_NOTE_ZH = "无杠杆收盘前向收益，不含盘中止损与资金费率"
DEFAULT_TAKER_FEE = 0.0005  # Binance USD-M Futures standard taker fee (5 bps)
DEFAULT_FEE_STRESS_MULTIPLIER = 1.5
FORWARD_UNAVAILABLE_GRACE_SECS = 86_400


@dataclass(frozen=True, slots=True)
class TradeMetricsRow:
    trade_id: int
    is_short: bool
    is_open: bool
    open_rate: float
    close_profit: float | None
    close_profit_abs: float | None
    min_rate: float | None
    max_rate: float | None


def _compute_mfe_mae_pct(trade: TradeMetricsRow) -> tuple[float | None, float | None]:
    """Compute MFE and MAE percentages from Trade.min_rate / max_rate."""
    if not trade.open_rate or trade.open_rate <= 0:
        return None, None
    max_r = trade.max_rate if trade.max_rate is not None else trade.open_rate
    min_r = trade.min_rate if trade.min_rate is not None else trade.open_rate
    if trade.is_short:
        mfe = ((trade.open_rate - min_r) / trade.open_rate) * 100.0
        mae = ((trade.open_rate - max_r) / trade.open_rate) * 100.0
    else:
        mfe = ((max_r - trade.open_rate) / trade.open_rate) * 100.0
        mae = ((min_r - trade.open_rate) / trade.open_rate) * 100.0
    return mfe, mae


def _sqlite_path_from_db_url(db_url: str) -> Path | None:
    if not db_url.startswith("sqlite:///"):
        return None
    raw_path = db_url.removeprefix("sqlite:///")
    if not raw_path or raw_path == ":memory:":
        return None
    return Path(raw_path)


def fetch_trades_readonly(config: Config, trade_ids: set[int]) -> dict[int, TradeMetricsRow]:
    """Read closed/open Trade metrics from config['db_url'] (legacy compat only)."""
    if not trade_ids:
        return {}
    db_url = str(config.get("db_url") or "")
    if not db_url:
        return {}

    sqlite_path = _sqlite_path_from_db_url(db_url)
    if sqlite_path is not None:
        return _fetch_trades_sqlite_ro(sqlite_path, trade_ids)
    return _fetch_trades_sqlalchemy_ro(db_url, trade_ids)


def _fetch_trades_sqlite_ro(db_path: Path, trade_ids: set[int]) -> dict[int, TradeMetricsRow]:
    if not db_path.is_file():
        return {}
    placeholders = ",".join("?" for _ in trade_ids)
    query = (
        "SELECT id, is_short, is_open, open_rate, close_profit, close_profit_abs, "
        f"min_rate, max_rate FROM trades WHERE id IN ({placeholders})"
    )
    conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(query, list(trade_ids)).fetchall()
        return {
            int(r["id"]): TradeMetricsRow(
                trade_id=int(r["id"]),
                is_short=bool(r["is_short"]),
                is_open=bool(r["is_open"]),
                open_rate=float(r["open_rate"] or 0.0),
                close_profit=float(r["close_profit"]) if r["close_profit"] is not None else None,
                close_profit_abs=(
                    float(r["close_profit_abs"]) if r["close_profit_abs"] is not None else None
                ),
                min_rate=float(r["min_rate"]) if r["min_rate"] is not None else None,
                max_rate=float(r["max_rate"]) if r["max_rate"] is not None else None,
            )
            for r in rows
        }
    except sqlite3.Error as exc:
        logger.warning(f"只读查询交易数据库失败（{db_path.name}）：{exc}")
        return {}
    finally:
        conn.close()


def _fetch_trades_sqlalchemy_ro(db_url: str, trade_ids: set[int]) -> dict[int, TradeMetricsRow]:
    parsed = urlparse(db_url)
    if not parsed.scheme or db_url == "sqlite://":
        return {}
    engine = create_engine(db_url, future=True)
    try:
        id_list = sorted(trade_ids)
        binds = {f"id_{i}": tid for i, tid in enumerate(id_list)}
        placeholders = ",".join(f":id_{i}" for i in range(len(id_list)))
        stmt = text(
            "SELECT id, is_short, is_open, open_rate, close_profit, close_profit_abs, "
            f"min_rate, max_rate FROM trades WHERE id IN ({placeholders})"
        )
        with engine.connect() as conn:
            rows = conn.execute(stmt, binds).mappings().all()
        return {
            int(r["id"]): TradeMetricsRow(
                trade_id=int(r["id"]),
                is_short=bool(r["is_short"]),
                is_open=bool(r["is_open"]),
                open_rate=float(r["open_rate"] or 0.0),
                close_profit=float(r["close_profit"]) if r["close_profit"] is not None else None,
                close_profit_abs=(
                    float(r["close_profit_abs"]) if r["close_profit_abs"] is not None else None
                ),
                min_rate=float(r["min_rate"]) if r["min_rate"] is not None else None,
                max_rate=float(r["max_rate"]) if r["max_rate"] is not None else None,
            )
            for r in rows
        }
    except Exception as exc:
        logger.warning(f"通过 db_url 只读查询交易记录失败：{exc}")
        return {}
    finally:
        engine.dispose()


def _extract_ohlcv_index(df: pd.DataFrame) -> tuple[dict[int, int], list[float]]:
    if df is None or df.empty or "date" not in df.columns or "close" not in df.columns:
        return {}, []
    dates = pd.to_datetime(df["date"], utc=True, errors="coerce")
    valid_mask = dates.notna()
    if not valid_mask.any():
        return {}, []
    clean_df = df.loc[valid_mask]
    clean_dates = dates.loc[valid_mask]
    ts_sec = clean_dates.dt.as_unit("s").astype("int64").to_list()
    closes = clean_df["close"].astype(float).to_list()
    return {ts: idx for idx, ts in enumerate(ts_sec)}, closes


def _compute_horizons_for_idx(
    idx: int,
    ref_price: float,
    closes: list[float],
) -> tuple[float | None, float | None, float | None]:
    rets: list[float | None] = []
    for horizon in (1, 4, 12):
        target_idx = idx + horizon
        if target_idx < len(closes) and math.isfinite(closes[target_idx]):
            rets.append(round((closes[target_idx] - ref_price) / ref_price, 6))
        else:
            rets.append(None)
    return rets[0], rets[1], rets[2]


class ForwardReturnMaterializer:
    """Explicit-state forward-return materializer for decision_runs (+1/+4/+12 bars)."""

    def __init__(
        self,
        store: LLMStore,
        config: Config,
        dataprovider: Any | None = None,
    ) -> None:
        self._store = store
        self._config = config
        self._dp = dataprovider

    def _candle_type(self) -> CandleType:
        raw = self._config.get("candle_type_def") or self._config.get("trading_mode") or "futures"
        return CandleType.from_string(str(raw))

    def _candle_type_for_pair(self, pair: str) -> CandleType:
        """Resolve canonical candle type from pair symbol shape (':' => futures, else spot)."""
        base = self._candle_type()
        if ":" in pair:
            return CandleType.FUTURES if base is CandleType.SPOT else base
        return CandleType.SPOT

    def _load_ohlcv(self, pair: str, timeframe: str) -> pd.DataFrame:
        candle_type = self._candle_type_for_pair(pair)
        runtime_type = self._candle_type()
        if self._dp is not None and candle_type is runtime_type:
            if hasattr(self._dp, "ohlcv"):
                try:
                    df = self._dp.ohlcv(
                        pair, timeframe, copy=False, candle_type=candle_type.value
                    )
                    if df is not None and not df.empty:
                        return df
                except Exception as exc:
                    logger.debug(
                        "DataProvider.ohlcv(%s, %s) 回退 analyzed/Feather：%s", pair, timeframe, exc
                    )
            if hasattr(self._dp, "get_analyzed_dataframe"):
                try:
                    df, _ = self._dp.get_analyzed_dataframe(pair, timeframe)
                    if df is not None and not df.empty:
                        return df
                except Exception as exc:
                    logger.debug(
                        "DataProvider.get_analyzed_dataframe(%s, %s) 回退 Feather：%s",
                        pair,
                        timeframe,
                        exc,
                    )

        datadir = self._config.get("datadir")
        if not datadir:
            return pd.DataFrame()
        data_format = self._config.get("dataformat_ohlcv", "feather")
        try:
            dh = get_datahandler(Path(datadir), data_format)
            return dh.ohlcv_load(
                pair,
                timeframe=timeframe,
                candle_type=candle_type,
                warn_no_data=False,
            )
        except Exception as exc:
            logger.debug("Feather 读取 %s %s 历史 K 线失败：%s", pair, timeframe, exc)
            return pd.DataFrame()

    def materialize_pending(
        self,
        *,
        now_ts: int | None = None,
        limit: int = 100,
    ) -> dict[str, int]:
        """Materialize mature pending decision_runs in bounded batches (<= 100)."""
        now_sec = int(time.time()) if now_ts is None else int(now_ts)
        batch_limit = min(max(1, int(limit)), 100)
        pending_rows = self._store.get_pending_forward_runs(now_ts=now_sec, limit=batch_limit)
        counts = {"scanned": len(pending_rows), "materialized": 0, "unavailable": 0, "deferred": 0}
        if not pending_rows:
            return counts

        grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for row in pending_rows:
            grouped[(str(row["pair"]), str(row["timeframe"]))].append(row)

        for (pair, tf), items in grouped.items():
            df = self._load_ohlcv(pair, tf)
            ts_to_idx, closes = _extract_ohlcv_index(df)
            for item in items:
                status = self._materialize_one(item, ts_to_idx, closes, now_sec)
                counts[status] += 1

        return counts

    def _materialize_one(
        self,
        item: dict[str, Any],
        ts_to_idx: dict[int, int],
        closes: list[float],
        now_sec: int,
    ) -> str:
        run_id = str(item["run_id"])
        raw_ref = item.get("ref_price")
        ref_price = (
            float(raw_ref)
            if raw_ref is not None and math.isfinite(float(raw_ref)) and float(raw_ref) > 0.0
            else None
        )
        mature_at_ts = int(item.get("mature_at_ts") or 0)
        past_grace = (now_sec - mature_at_ts) >= FORWARD_UNAVAILABLE_GRACE_SECS

        if ref_price is None:
            self._store.update_decision_run_forward(
                run_id, forward_status=ForwardStatus.UNAVAILABLE.value
            )
            return "unavailable"

        candle_ts = int(item["candle_ts"])
        idx = ts_to_idx.get(candle_ts)
        if idx is not None:
            ret_1, ret_4, ret_12 = _compute_horizons_for_idx(idx, ref_price, closes)
            if ret_12 is not None:
                self._store.update_decision_run_forward(
                    run_id,
                    forward_status=ForwardStatus.MATERIALIZED.value,
                    forward_ret_1=ret_1,
                    forward_ret_4=ret_4,
                    forward_ret_12=ret_12,
                )
                return "materialized"
            if past_grace and ret_4 is not None:
                self._store.update_decision_run_forward(
                    run_id,
                    forward_status=ForwardStatus.MATERIALIZED.value,
                    forward_ret_1=ret_1,
                    forward_ret_4=ret_4,
                    forward_ret_12=ret_12,
                )
                return "materialized"

        if past_grace:
            self._store.update_decision_run_forward(
                run_id, forward_status=ForwardStatus.UNAVAILABLE.value
            )
            return "unavailable"

        return "deferred"


class OrderAttributionReconciler:
    """Idempotent reconciler consuming main-thread ReconciliationBatchDTO into LLMStore."""

    def __init__(self, store: LLMStore) -> None:
        self._store = store

    @staticmethod
    def _resolve_order_trigger(
        *,
        order: dict[str, Any],
        event_type: str,
        run_id: str | None,
        agent_mode: str,
    ) -> str:
        explicit = str(order.get("trigger_source") or "").strip()
        if explicit:
            try:
                return TriggerSource(explicit).value
            except ValueError:
                pass
        if event_type == AttributionEventType.STOPLOSS.value:
            return TriggerSource.EXCHANGE_STOPLOSS.value
        if event_type == AttributionEventType.FORCE_EXIT.value:
            return TriggerSource.HUMAN_FORCE.value
        if run_id:
            return (
                TriggerSource.LLM_COUNCIL.value
                if agent_mode == "multi"
                else TriggerSource.LLM_SINGLE.value
            )
        return TriggerSource.STRATEGY_TA.value

    def _reconcile_trade_record(self, rec: TradeOutcomeRecord) -> tuple[int, int]:
        self._store.upsert_trade_outcome(rec)
        custom = rec.custom_attribution if isinstance(rec.custom_attribution, dict) else {}
        entry_run_id = str(custom.get("entry_run_id") or "") or None
        agent_mode = str(custom.get("agent_mode") or "single")
        raw_order_runs = custom.get("llm_order_runs")
        order_runs: dict[str, str] = (
            {str(k): str(v) for k, v in raw_order_runs.items() if v}
            if isinstance(raw_order_runs, dict)
            else {}
        )
        has_llm_pointer = bool(entry_run_id or order_runs)
        attr_count = 0
        orphan_count = 0

        if not rec.orders:
            if not has_llm_pointer:
                self._store.upsert_order_attribution(
                    {
                        "trade_id": rec.trade_id,
                        "order_id": f"orphan-{rec.trade_id}",
                        "event_type": AttributionEventType.ENTRY.value,
                        "trigger_source": TriggerSource.STRATEGY_TA.value,
                        "run_id": None,
                        "trace_id": None,
                        "quant_enter_tag": "reconciled_unlinked",
                        "exit_reason": "",
                        "ts_utc": rec.closed_at_utc or datetime.now(UTC).isoformat(),
                    }
                )
                attr_count += 1
                orphan_count += 1
            return attr_count, orphan_count

        existing_events_by_order: dict[str, set[str]] = defaultdict(set)
        for existing in self._store.list_trade_attributions(rec.trade_id):
            existing_events_by_order[existing.order_id].add(existing.event_type.value)

        for idx, order in enumerate(rec.orders):
            order_id = str(order.get("order_id") or f"trade-{rec.trade_id}-ord-{idx}")
            raw_ev = str(order.get("event_type") or AttributionEventType.ENTRY.value)
            try:
                event_type = AttributionEventType(raw_ev).value
            except ValueError:
                event_type = AttributionEventType.ENTRY.value

            existing_evs = existing_events_by_order.get(order_id, set())
            if event_type in (
                AttributionEventType.PARTIAL_EXIT.value,
                AttributionEventType.EXIT.value,
            ) and bool(
                existing_evs
                & {
                    AttributionEventType.EXIT.value,
                    AttributionEventType.FORCE_EXIT.value,
                    AttributionEventType.STOPLOSS.value,
                }
            ):
                continue

            run_id = str(order.get("run_id") or "") or order_runs.get(order_id)
            if not run_id and event_type == AttributionEventType.ENTRY.value:
                run_id = entry_run_id

            trigger_source = self._resolve_order_trigger(
                order=order,
                event_type=event_type,
                run_id=run_id,
                agent_mode=agent_mode,
            )
            enter_tag = str(order.get("quant_enter_tag") or "")
            if (
                event_type == AttributionEventType.ENTRY.value
                and not has_llm_pointer
                and not run_id
            ):
                if not enter_tag:
                    enter_tag = "reconciled_unlinked"
                orphan_count += 1

            self._store.upsert_order_attribution(
                {
                    "trade_id": rec.trade_id,
                    "order_id": order_id,
                    "event_type": event_type,
                    "trigger_source": trigger_source,
                    "run_id": run_id,
                    "trace_id": order.get("trace_id"),
                    "quant_enter_tag": enter_tag,
                    "exit_reason": str(order.get("exit_reason") or ""),
                    "ts_utc": str(
                        order.get("ts_utc") or rec.closed_at_utc or datetime.now(UTC).isoformat()
                    ),
                }
            )
            attr_count += 1

        return attr_count, orphan_count

    def reconcile_batch(self, batch: ReconciliationBatchDTO) -> dict[str, int]:
        """Reconcile open and recently closed trades idempotently and advance watermark."""
        outcomes_upserted = 0
        attributions_upserted = 0
        unlinked_orphans = 0
        max_closed_ts = batch.max_closed_ts_utc or ""

        for rec in (*batch.open_trades, *batch.closed_trades):
            a_cnt, o_cnt = self._reconcile_trade_record(rec)
            outcomes_upserted += 1
            attributions_upserted += a_cnt
            unlinked_orphans += o_cnt
            if not rec.is_open and rec.closed_at_utc and rec.closed_at_utc > max_closed_ts:
                max_closed_ts = rec.closed_at_utc

        if max_closed_ts:
            self._store.advance_reconciled_close_ts(max_closed_ts)

        return {
            "outcomes_upserted": outcomes_upserted,
            "attributions_upserted": attributions_upserted,
            "unlinked_orphans": unlinked_orphans,
        }


def compute_raw_forward_returns_for_rows(
    rows: list[dict[str, Any]],
    config: Config,
) -> dict[str, tuple[float | None, float | None, float | None]]:
    """Compute unsigned, pre-fee raw forward returns (close_{t+k} - ref) / ref > candle_ts."""
    results: dict[str, tuple[float | None, float | None, float | None]] = {}
    datadir = config.get("datadir")
    if not datadir:
        return results

    data_format = config.get("dataformat_ohlcv", "feather")
    candle_type = CandleType.from_string(
        str(config.get("candle_type_def") or config.get("trading_mode") or "futures")
    )
    try:
        dh = get_datahandler(Path(datadir), data_format)
    except Exception:
        return results

    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if row.get("candle_ts") and row.get("ref_price") and float(row["ref_price"]) > 0:
            grouped[(str(row["pair"]), str(row["timeframe"]))].append(row)

    for (pair, tf), items in grouped.items():
        try:
            df = dh.ohlcv_load(pair, timeframe=tf, candle_type=candle_type)
        except Exception as exc:
            logger.debug(f"跳过读取 {pair} {tf} 历史 K 线：{exc}")
            continue
        ts_to_idx, closes = _extract_ohlcv_index(df)
        if not ts_to_idx:
            continue

        for item in items:
            c_ts = int(item["candle_ts"])
            idx = ts_to_idx.get(c_ts)
            if idx is None:
                continue
            ref_price = float(item["ref_price"])
            results[str(item["trace_id"])] = _compute_horizons_for_idx(idx, ref_price, closes)

    return results


def compute_forward_returns_for_rows(
    rows: list[dict[str, Any]],
    config: Config,
    *,
    fee_rate: float = DEFAULT_TAKER_FEE,
) -> dict[str, tuple[float | None, float | None, float | None]]:
    """Compute signed unleveraged mark-to-close forward returns (+1/+4/+12 bars) > candle_ts."""
    raw_map = compute_raw_forward_returns_for_rows(rows, config)
    results: dict[str, tuple[float | None, float | None, float | None]] = {}
    for row in rows:
        tid = str(row["trace_id"])
        raw_rets = raw_map.get(tid)
        if raw_rets is None:
            continue
        side_str = str(row.get("candidate_side") or row.get("action") or "long").lower()
        side = -1.0 if side_str == "short" else 1.0
        signed = tuple(
            round(side * r - 2.0 * fee_rate, 6) if r is not None else None for r in raw_rets
        )
        results[tid] = (signed[0], signed[1], signed[2])
    return results


def _mean_or_none(vals: list[float]) -> float | None:
    return round(sum(vals) / len(vals), 6) if vals else None


def _signed_net_ret_bps(
    raw_ret: float | None,
    candidate_side: str,
    *,
    taker_fee: float = DEFAULT_TAKER_FEE,
    fee_stress: float = DEFAULT_FEE_STRESS_MULTIPLIER,
) -> float | None:
    if raw_ret is None or candidate_side not in ("long", "short"):
        return None
    val = float(raw_ret)
    if not math.isfinite(val):
        return None
    dir_sign = 1.0 if candidate_side == "long" else -1.0
    return round((dir_sign * val - fee_stress * 2.0 * taker_fee) * 10_000.0, 4)


def _compute_counterfactual_metrics(
    rows: list[dict[str, Any]],
    fwd_map: dict[str, tuple[float | None, float | None, float | None]],
) -> tuple[float | None, float | None, float | None, float | None]:
    approved_h: dict[int, list[float]] = {0: [], 1: [], 2: []}
    blocked_h: dict[int, list[float]] = {0: [], 1: [], 2: []}
    for r in rows:
        if not r.get("was_entry_candidate"):
            continue
        rets = fwd_map.get(str(r["trace_id"]))
        if not rets:
            continue
        outcome = str(r.get("gate_outcome") or "")
        for h_idx in (0, 1, 2):
            val = rets[h_idx]
            if val is None:
                continue
            if outcome == "approved":
                approved_h[h_idx].append(val)
            elif outcome == "blocked":
                blocked_h[h_idx].append(val)

    alphas: list[float | None] = []
    for h_idx in (0, 1, 2):
        ma = _mean_or_none(approved_h[h_idx])
        mb = _mean_or_none(blocked_h[h_idx])
        alphas.append(round(ma - mb, 6) if ma is not None and mb is not None else None)

    dodged_4 = None
    if blocked_h[1]:
        dodged_4 = round(sum(1 for v in blocked_h[1] if v < 0) / len(blocked_h[1]), 4)
    return alphas[0], alphas[1], alphas[2], dodged_4


def _aggregate_trade_stats(trades: list[TradeMetricsRow]) -> dict[str, Any]:
    closed = [t for t in trades if not t.is_open and t.close_profit_abs is not None]
    realized = sum(float(t.close_profit_abs or 0.0) for t in closed)
    wins = [t for t in closed if (t.close_profit_abs or 0.0) > 0]
    losses = [t for t in closed if (t.close_profit_abs or 0.0) < 0]
    gross_win = sum(float(t.close_profit_abs or 0.0) for t in wins)
    gross_loss = abs(sum(float(t.close_profit_abs or 0.0) for t in losses))
    pf = round(gross_win / gross_loss, 4) if gross_loss > 0 else None
    win_rate = round(len(wins) / len(closed), 4) if closed else 0.0
    avg_profit_pct = (
        round(sum(float(t.close_profit or 0.0) * 100.0 for t in closed) / len(closed), 4)
        if closed
        else 0.0
    )
    mfes: list[float] = []
    maes: list[float] = []
    for t in trades:
        mfe, mae = _compute_mfe_mae_pct(t)
        if mfe is not None:
            mfes.append(mfe)
        if mae is not None:
            maes.append(mae)
    return {
        "realized_pnl_abs": round(realized, 6),
        "win_rate": win_rate,
        "profit_factor": pf,
        "avg_profit_pct": avg_profit_pct,
        "avg_mfe_pct": round(sum(mfes) / len(mfes), 4) if mfes else 0.0,
        "avg_mae_pct": round(sum(maes) / len(maes), 4) if maes else 0.0,
    }


def _aggregate_trade_outcomes(outcomes: list[dict[str, Any]]) -> dict[str, Any]:
    closed = [
        o for o in outcomes if not bool(o.get("is_open")) and o.get("close_profit_abs") is not None
    ]
    realized = sum(float(o["close_profit_abs"]) for o in closed)
    wins = [o for o in closed if float(o["close_profit_abs"]) > 0.0]
    losses = [o for o in closed if float(o["close_profit_abs"]) < 0.0]
    gross_win = sum(float(o["close_profit_abs"]) for o in wins)
    gross_loss = abs(sum(float(o["close_profit_abs"]) for o in losses))
    pf = round(gross_win / gross_loss, 4) if gross_loss > 0.0 else None
    win_rate = round(len(wins) / len(closed), 4) if closed else 0.0
    avg_profit_pct = (
        round(sum(float(o.get("close_profit") or 0.0) * 100.0 for o in closed) / len(closed), 4)
        if closed
        else 0.0
    )
    mfes = [float(o["mfe_pct"]) for o in outcomes if o.get("mfe_pct") is not None]
    maes = [float(o["mae_pct"]) for o in outcomes if o.get("mae_pct") is not None]
    return {
        "realized_pnl_abs": round(realized, 6),
        "win_rate": win_rate,
        "profit_factor": pf,
        "avg_profit_pct": avg_profit_pct,
        "avg_mfe_pct": round(sum(mfes) / len(mfes), 4) if mfes else 0.0,
        "avg_mae_pct": round(sum(maes) / len(maes), 4) if maes else 0.0,
    }


def _compute_legacy_live_attribution(
    rows: list[dict[str, Any]],
    config: Config,
) -> LiveAttributionOut:
    """Legacy fallback for v1 audit-only test fixtures (removed in Phase 3)."""
    trade_ids = {int(r["linked_trade_id"]) for r in rows if r.get("linked_trade_id") is not None}
    trades_map = fetch_trades_readonly(config, trade_ids)
    fwd_map = compute_forward_returns_for_rows(rows, config)

    unique_trades = [trades_map[tid] for tid in trade_ids if tid in trades_map]
    t_stats = _aggregate_trade_stats(unique_trades)
    fa1, fa4, fa12, dodged_4 = _compute_counterfactual_metrics(rows, fwd_map)

    approved = sum(1 for r in rows if r.get("gate_outcome") == "approved")
    blocked = sum(1 for r in rows if r.get("gate_outcome") == "blocked")
    degraded = sum(1 for r in rows if r.get("gate_outcome") == "degraded")

    summary = LiveAttributionSummary(
        total_decisions=len(rows),
        linked_trades=len(unique_trades),
        realized_pnl_abs=t_stats["realized_pnl_abs"],
        win_rate=t_stats["win_rate"],
        profit_factor=t_stats["profit_factor"],
        avg_profit_pct=t_stats["avg_profit_pct"],
        avg_mfe_pct=t_stats["avg_mfe_pct"],
        avg_mae_pct=t_stats["avg_mae_pct"],
        approved_count=approved,
        blocked_count=blocked,
        degraded_count=degraded,
        filter_alpha_1=fa1,
        filter_alpha_4=fa4,
        filter_alpha_12=fa12,
        dodged_loss_rate_4=dodged_4,
        counterfactual_note=COUNTERFACTUAL_NOTE_ZH,
    )

    grouped_rows: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        grouped_rows[(str(r["prompt_hash"]), str(r["provider_id"]))].append(r)

    by_group: list[LiveAttributionGroup] = []
    for (p_hash, prov_id), g_rows in grouped_rows.items():
        g_tids = {int(r["linked_trade_id"]) for r in g_rows if r.get("linked_trade_id") is not None}
        g_trades = [trades_map[tid] for tid in g_tids if tid in trades_map]
        g_stats = _aggregate_trade_stats(g_trades)
        _, g_fa4, _, g_dodged4 = _compute_counterfactual_metrics(g_rows, fwd_map)
        by_group.append(
            LiveAttributionGroup(
                prompt_hash=p_hash,
                provider_id=prov_id,
                trades=len(g_trades),
                realized_pnl_abs=g_stats["realized_pnl_abs"],
                win_rate=g_stats["win_rate"],
                avg_mfe_pct=g_stats["avg_mfe_pct"],
                avg_mae_pct=g_stats["avg_mae_pct"],
                filter_alpha_4=g_fa4,
                dodged_loss_rate_4=g_dodged4,
            )
        )

    return LiveAttributionOut(summary=summary, by_group=by_group, machine_ledger=[], live_ledger=[])


def _classify_audit_execution(audit: dict[str, Any] | None) -> tuple[bool, bool]:
    """Return (is_completed, is_error) for an audit record."""
    raw_status = (audit or {}).get("execution_status") or ExecutionStatus.COMPLETED.value
    raw_err = str((audit or {}).get("error_class") or ErrorClass.NONE.value)
    is_error = raw_err != ErrorClass.NONE.value
    is_completed = str(raw_status) == ExecutionStatus.COMPLETED.value and not is_error
    return is_completed, is_error


def _compute_machine_filter_alpha(
    role: str,
    approved_bps: list[float],
    completed_bps: list[float],
    non_vetoed_bps: list[float],
    vetoed_bps: list[float],
) -> float | None:
    if role == LLMRole.REVIEWER.value:
        if not approved_bps or not completed_bps:
            return None
        return round(
            (sum(approved_bps) / len(approved_bps)) - (sum(completed_bps) / len(completed_bps)),
            2,
        )
    if not non_vetoed_bps or not vetoed_bps:
        return None
    return round(
        (sum(non_vetoed_bps) / len(non_vetoed_bps)) - (sum(vetoed_bps) / len(vetoed_bps)),
        2,
    )


def _summarize_machine_group(
    strat: str,
    role: str,
    prompt_vid: str,
    model_snap: str,
    items: list[tuple[dict[str, Any], dict[str, Any] | None]],
) -> MachineLedgerRow:
    n_signals = len(items)
    missing_fwd_n = 0
    completed_n = 0
    degraded_n = 0
    all_bps: list[float] = []
    completed_bps: list[float] = []
    approved_bps: list[float] = []
    vetoed_bps: list[float] = []
    non_vetoed_bps: list[float] = []
    approved_count = 0
    vetoed_count = 0

    for run, audit in items:
        c_side = str(run["candidate_side"])
        is_completed, is_error = _classify_audit_execution(audit)
        degraded_n += int(is_error)
        completed_n += int(is_completed)

        is_mat = (
            str(run.get("forward_status") or "") == ForwardStatus.MATERIALIZED.value
            and run.get("forward_ret_4") is not None
        )
        net_bps = _signed_net_ret_bps(run.get("forward_ret_4"), c_side) if is_mat else None
        if net_bps is None:
            missing_fwd_n += 1
        else:
            all_bps.append(net_bps)
            if is_completed:
                completed_bps.append(net_bps)

        if role == LLMRole.REVIEWER.value:
            if is_completed and str(run.get("machine_verdict") or "hold") == c_side:
                approved_count += 1
                if net_bps is not None:
                    approved_bps.append(net_bps)
        else:
            raw_veto = (audit or {}).get("veto")
            if is_completed and raw_veto is not None:
                if bool(raw_veto):
                    vetoed_count += 1
                    if net_bps is not None:
                        vetoed_bps.append(net_bps)
                elif net_bps is not None:
                    non_vetoed_bps.append(net_bps)

    action_rate = round(approved_count / completed_n, 4) if completed_n > 0 else 0.0
    veto_rate = (
        round(vetoed_count / completed_n, 4)
        if role == LLMRole.CRITIC.value and completed_n > 0
        else None
    )
    avg_fwd = round(sum(all_bps) / len(all_bps), 2) if all_bps else None
    coverage_pct = round((completed_n / n_signals) * 100.0, 2) if n_signals > 0 else 0.0
    filter_alpha = _compute_machine_filter_alpha(
        role, approved_bps, completed_bps, non_vetoed_bps, vetoed_bps
    )

    return MachineLedgerRow(
        group_key=f"{strat}|{role}|{prompt_vid}|{model_snap}",
        quant_strategy=strat,
        role=role,
        prompt_version_id=prompt_vid,
        provider_model_snapshot=model_snap,
        n_signals=n_signals,
        action_rate=action_rate,
        veto_rate=veto_rate,
        avg_fwd_ret_4_bps=avg_fwd,
        filter_alpha_bps=filter_alpha,
        missing_fwd_n=missing_fwd_n,
        degraded_n=degraded_n,
        coverage_pct=coverage_pct,
    )


def _build_machine_ledger(
    runs: list[dict[str, Any]],
    audit_by_trace: dict[str, dict[str, Any]],
) -> list[MachineLedgerRow]:
    groups: dict[tuple[str, str, str, str], list[tuple[dict[str, Any], dict[str, Any] | None]]] = (
        defaultdict(list)
    )
    for run in runs:
        if str(run.get("candidate_side") or "") not in ("long", "short"):
            continue
        strat = str(run.get("quant_strategy") or "")
        rev_tid = run.get("reviewer_trace_id")
        rev_audit = audit_by_trace.get(str(rev_tid)) if rev_tid else None
        rev_key = (
            strat,
            LLMRole.REVIEWER.value,
            str((rev_audit or {}).get("prompt_version_id") or "unknown"),
            str((rev_audit or {}).get("provider_model_snapshot") or ""),
        )
        groups[rev_key].append((run, rev_audit))

        cri_tid = run.get("critic_trace_id")
        if cri_tid:
            cri_audit = audit_by_trace.get(str(cri_tid))
            cri_key = (
                strat,
                LLMRole.CRITIC.value,
                str((cri_audit or {}).get("prompt_version_id") or "unknown"),
                str((cri_audit or {}).get("provider_model_snapshot") or ""),
            )
            groups[cri_key].append((run, cri_audit))

    return [
        _summarize_machine_group(strat, role, prompt_vid, model_snap, items)
        for (strat, role, prompt_vid, model_snap), items in sorted(groups.items())
    ]


def _build_live_ledger(
    runs: list[dict[str, Any]],
    attributions: list[OrderAttributionOut],
    outcomes_by_trade: dict[int, dict[str, Any]],
    audit_by_trace: dict[str, dict[str, Any]],
) -> list[LiveLedgerRow]:
    run_by_id = {str(r["run_id"]): r for r in runs}
    trade_ids_by_group: dict[tuple[str, str], set[int]] = defaultdict(set)
    human_counts: dict[tuple[str, str], dict[str, int]] = defaultdict(
        lambda: {"approved": 0, "rejected": 0, "expired": 0}
    )

    for run in runs:
        strat = str(run.get("quant_strategy") or "")
        rev_tid = run.get("reviewer_trace_id")
        rev_audit = audit_by_trace.get(str(rev_tid)) if rev_tid else None
        p_vid = str((rev_audit or {}).get("prompt_version_id") or "unknown")
        gkey = (strat, p_vid)
        hd = str(run.get("human_decision") or HumanDecision.NONE.value)
        if hd == HumanDecision.APPROVED.value:
            human_counts[gkey]["approved"] += 1
        elif hd == HumanDecision.REJECTED.value:
            human_counts[gkey]["rejected"] += 1
        elif hd in (HumanDecision.EXPIRED.value, HumanDecision.VOIDED_BY_HALT.value):
            human_counts[gkey]["expired"] += 1

    for attr in attributions:
        if attr.event_type != AttributionEventType.ENTRY:
            continue
        if not attr.run_id and not attr.trace_id:
            continue
        outcome = outcomes_by_trade.get(attr.trade_id)
        if outcome is None or bool(outcome.get("is_open")):
            continue
        run = run_by_id.get(attr.run_id) if attr.run_id else None
        strat = str((run or {}).get("quant_strategy") or outcome.get("quant_strategy") or "")
        rev_tid = (run or {}).get("reviewer_trace_id") or attr.trace_id
        rev_audit = audit_by_trace.get(str(rev_tid)) if rev_tid else None
        p_vid = str((rev_audit or {}).get("prompt_version_id") or "unknown")
        trade_ids_by_group[(strat, p_vid)].add(attr.trade_id)

    all_keys = sorted(set(trade_ids_by_group.keys()) | set(human_counts.keys()))
    rows: list[LiveLedgerRow] = []
    for strat, p_vid in all_keys:
        tids = trade_ids_by_group.get((strat, p_vid), set())
        t_outcomes = [
            outcomes_by_trade[tid]
            for tid in tids
            if tid in outcomes_by_trade and not bool(outcomes_by_trade[tid].get("is_open"))
        ]
        stats = _aggregate_trade_outcomes(t_outcomes)
        hc = human_counts[(strat, p_vid)]
        rows.append(
            LiveLedgerRow(
                group_key=f"{strat}|{p_vid}",
                quant_strategy=strat,
                prompt_version_id=p_vid,
                n_trades=len(t_outcomes),
                win_rate=stats["win_rate"],
                profit_factor=stats["profit_factor"],
                realized_pnl_abs=stats["realized_pnl_abs"],
                avg_mfe_pct=stats["avg_mfe_pct"],
                avg_mae_pct=stats["avg_mae_pct"],
                human_approved_n=hc["approved"],
                human_rejected_n=hc["rejected"],
                human_expired_n=hc["expired"],
            )
        )
    return rows


def _compute_run_counterfactual(
    runs: list[dict[str, Any]],
) -> tuple[float | None, float | None, float | None, float | None]:
    approved_h: dict[int, list[float]] = {0: [], 1: [], 2: []}
    blocked_h: dict[int, list[float]] = {0: [], 1: [], 2: []}
    fields = ("forward_ret_1", "forward_ret_4", "forward_ret_12")

    for run in runs:
        c_side = str(run.get("candidate_side") or "")
        if c_side not in ("long", "short"):
            continue
        if str(run.get("forward_status") or "") != ForwardStatus.MATERIALIZED.value:
            continue
        dir_sign = 1.0 if c_side == "long" else -1.0
        is_approved = str(run.get("machine_verdict") or "hold") == c_side
        bucket = approved_h if is_approved else blocked_h
        for idx, col in enumerate(fields):
            raw = run.get(col)
            if raw is None or not math.isfinite(float(raw)):
                continue
            signed = round(dir_sign * float(raw) - 2.0 * DEFAULT_TAKER_FEE, 6)
            bucket[idx].append(signed)

    alphas: list[float | None] = []
    for idx in (0, 1, 2):
        ma = _mean_or_none(approved_h[idx])
        mb = _mean_or_none(blocked_h[idx])
        alphas.append(round(ma - mb, 6) if ma is not None and mb is not None else None)
    dodged_4 = (
        round(sum(1 for v in blocked_h[1] if v < 0.0) / len(blocked_h[1]), 4)
        if blocked_h[1]
        else None
    )
    return alphas[0], alphas[1], alphas[2], dodged_4


def _build_v2_summary_and_groups(
    runs: list[dict[str, Any]],
    attributions: list[OrderAttributionOut],
    outcomes_by_trade: dict[int, dict[str, Any]],
    audit_by_trace: dict[str, dict[str, Any]],
) -> tuple[LiveAttributionSummary, list[LiveAttributionGroup]]:
    linked_tids = {
        a.trade_id
        for a in attributions
        if a.event_type == AttributionEventType.ENTRY
        and (a.run_id or a.trace_id)
        and a.trade_id in outcomes_by_trade
        and not bool(outcomes_by_trade[a.trade_id].get("is_open"))
    }
    linked_outcomes = [outcomes_by_trade[tid] for tid in linked_tids]
    t_stats = _aggregate_trade_outcomes(linked_outcomes)
    fa1, fa4, fa12, dodged_4 = _compute_run_counterfactual(runs)

    approved = 0
    blocked = 0
    degraded = 0
    grouped_runs: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    run_to_gkey: dict[str, tuple[str, str]] = {}

    for run in runs:
        c_side = str(run.get("candidate_side") or "")
        verdict = str(run.get("machine_verdict") or "hold")
        reason_code = str(run.get("reason_code") or "")
        if c_side in ("long", "short"):
            if verdict == c_side:
                approved += 1
            elif (
                ("ERROR" in reason_code or "PRECHECK" in reason_code)
                and "LOW_CONFIDENCE" not in reason_code
            ):
                degraded += 1
            else:
                blocked += 1

        rev_tid = run.get("reviewer_trace_id")
        rev_audit = audit_by_trace.get(str(rev_tid)) if rev_tid else None
        gkey = (
            str((rev_audit or {}).get("prompt_hash") or ""),
            str((rev_audit or {}).get("provider_id") or ""),
        )
        grouped_runs[gkey].append(run)
        run_to_gkey[str(run["run_id"])] = gkey

    summary = LiveAttributionSummary(
        total_decisions=len(runs),
        linked_trades=len(linked_outcomes),
        realized_pnl_abs=t_stats["realized_pnl_abs"],
        win_rate=t_stats["win_rate"],
        profit_factor=t_stats["profit_factor"],
        avg_profit_pct=t_stats["avg_profit_pct"],
        avg_mfe_pct=t_stats["avg_mfe_pct"],
        avg_mae_pct=t_stats["avg_mae_pct"],
        approved_count=approved,
        blocked_count=blocked,
        degraded_count=degraded,
        filter_alpha_1=fa1,
        filter_alpha_4=fa4,
        filter_alpha_12=fa12,
        dodged_loss_rate_4=dodged_4,
        counterfactual_note=COUNTERFACTUAL_NOTE_ZH,
    )

    trades_by_gkey: dict[tuple[str, str], set[int]] = defaultdict(set)
    for attr in attributions:
        if attr.event_type == AttributionEventType.ENTRY and attr.run_id in run_to_gkey:
            trades_by_gkey[run_to_gkey[attr.run_id]].add(attr.trade_id)

    by_group: list[LiveAttributionGroup] = []
    for (p_hash, prov_id), g_runs in grouped_runs.items():
        g_tids = trades_by_gkey.get((p_hash, prov_id), set())
        g_outcomes = [outcomes_by_trade[tid] for tid in g_tids if tid in outcomes_by_trade]
        g_stats = _aggregate_trade_outcomes(g_outcomes)
        _, g_fa4, _, g_dodged4 = _compute_run_counterfactual(g_runs)
        by_group.append(
            LiveAttributionGroup(
                prompt_hash=p_hash,
                provider_id=prov_id,
                trades=len(g_outcomes),
                realized_pnl_abs=g_stats["realized_pnl_abs"],
                win_rate=g_stats["win_rate"],
                avg_mfe_pct=g_stats["avg_mfe_pct"],
                avg_mae_pct=g_stats["avg_mae_pct"],
                filter_alpha_4=g_fa4,
                dodged_loss_rate_4=g_dodged4,
            )
        )
    return summary, by_group


def compute_live_attribution(
    store: LLMStore,
    config: Config,
    *,
    since: str | None = None,
    until: str | None = None,
    prompt_hash: str | None = None,
    provider_id: str | None = None,
    quant_strategy: str | None = None,
) -> LiveAttributionOut:
    """Compute isolated Machine Ledger and Live Ledger using ONLY LLMStore (zero tradesv3)."""
    runs = store.list_decision_runs(
        quant_strategy=quant_strategy,
        since=since,
        until=until,
        limit=5000,
    )
    attributions = store.list_order_attributions()
    outcomes = store.list_trade_outcomes(quant_strategy=quant_strategy)
    audit_rows = store.fetch_raw_audit_rows(
        since=since,
        until=until,
        prompt_hash=prompt_hash,
        provider_id=provider_id,
        limit=5000,
        include_snapshot=False,
    )

    # Phase 2 backward-compat fallback ONLY when v2 tables are completely empty
    if not runs and not attributions and not outcomes and audit_rows and quant_strategy is None:
        return _compute_legacy_live_attribution(audit_rows, config)

    audit_by_trace = {str(r["trace_id"]): r for r in audit_rows}
    if prompt_hash or provider_id:
        allowed_traces = set(audit_by_trace.keys())
        runs = [
            r
            for r in runs
            if (r.get("reviewer_trace_id") in allowed_traces)
            or (r.get("critic_trace_id") in allowed_traces)
        ]

    outcomes_by_trade = {int(o["trade_id"]): o for o in outcomes}
    machine_ledger = _build_machine_ledger(runs, audit_by_trace)
    live_ledger = _build_live_ledger(runs, attributions, outcomes_by_trade, audit_by_trace)
    summary, by_group = _build_v2_summary_and_groups(
        runs, attributions, outcomes_by_trade, audit_by_trace
    )

    return LiveAttributionOut(
        summary=summary,
        by_group=by_group,
        machine_ledger=machine_ledger,
        live_ledger=live_ledger,
    )
