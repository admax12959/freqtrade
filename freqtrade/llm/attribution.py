# ruff: noqa: RUF001
"""Read-only live trade attribution and honest counterfactual blocked-entry scoring."""

from __future__ import annotations

import logging
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import create_engine, text

from freqtrade.constants import Config
from freqtrade.data.history import get_datahandler
from freqtrade.enums import CandleType
from freqtrade.llm.store import LLMStore
from freqtrade.llm.types import LiveAttributionGroup, LiveAttributionOut, LiveAttributionSummary


logger = logging.getLogger(__name__)

COUNTERFACTUAL_NOTE_ZH = "无杠杆收盘前向收益，不含盘中止损与资金费率"
DEFAULT_TAKER_FEE = 0.0005  # Binance USD-M Futures standard taker fee (5 bps)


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
    """Read closed/open Trade metrics from config['db_url'] without write locks."""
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


def compute_raw_forward_returns_for_rows(
    rows: list[dict[str, Any]],
    config: Config,
) -> dict[str, tuple[float | None, float | None, float | None]]:
    """Compute unsigned, pre-fee raw forward returns (close_{t+k} - ref) / ref strictly > candle_ts.

    Used by EvalRunner so each replay arm applies its own direction and fee stress cleanly.
    """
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
        if df.empty or "date" not in df.columns or "close" not in df.columns:
            continue
        ts_sec = df["date"].dt.as_unit("s").astype("int64").to_list()
        closes = df["close"].astype(float).to_list()
        ts_to_idx = {ts: idx for idx, ts in enumerate(ts_sec)}

        for item in items:
            c_ts = int(item["candle_ts"])
            idx = ts_to_idx.get(c_ts)
            if idx is None:
                continue
            ref_price = float(item["ref_price"])
            rets: list[float | None] = []
            for horizon in (1, 4, 12):
                target_idx = idx + horizon
                if target_idx < len(closes):
                    rets.append(round((closes[target_idx] - ref_price) / ref_price, 6))
                else:
                    rets.append(None)
            results[str(item["trace_id"])] = (rets[0], rets[1], rets[2])

    return results


def compute_forward_returns_for_rows(
    rows: list[dict[str, Any]],
    config: Config,
    *,
    fee_rate: float = DEFAULT_TAKER_FEE,
) -> dict[str, tuple[float | None, float | None, float | None]]:
    """Compute signed unleveraged mark-to-close forward returns (+1/+4/+12 bars) > candle_ts.

    Returns {trace_id: (ret_1, ret_4, ret_12)}.
    """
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


def compute_live_attribution(
    store: LLMStore,
    config: Config,
    *,
    since: str | None = None,
    until: str | None = None,
    prompt_hash: str | None = None,
    provider_id: str | None = None,
) -> LiveAttributionOut:
    """Join llm_audit_logs read-only with Trade records and counterfactual OHLCV returns."""
    rows = store.fetch_raw_audit_rows(
        since=since,
        until=until,
        prompt_hash=prompt_hash,
        provider_id=provider_id,
        limit=5000,
    )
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

    return LiveAttributionOut(summary=summary, by_group=by_group)
