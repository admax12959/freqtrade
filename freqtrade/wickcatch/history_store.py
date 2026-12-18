"""Persistent multi-week dual-venue (Binance + OKX) 1m OHLCV store and idempotent backfiller.

Uses a single SQLite WAL table ``ohlcv_1m`` (``WITHOUT ROWID``, clustered by
``(venue, symbol, ts_ms)``) for fast range reads, incremental live bar appending,
and bounded public-REST pagination without API keys.
"""

from __future__ import annotations

import logging
import math
import sqlite3
import threading
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

import httpx

from freqtrade.wickcatch.history_analyst import Bar1m, coerce_bars


logger = logging.getLogger(__name__)

HISTORY_DB_FILENAME = "wick_history_1m.sqlite"
VENUE_BINANCE = "binance"
VENUE_OKX = "okx"
VALID_VENUES = frozenset({VENUE_BINANCE, VENUE_OKX})
MIN_BACKFILL_DAYS = 1
MAX_BACKFILL_DAYS = 30
MS_PER_MINUTE = 60_000
MS_PER_DAY = 86_400_000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ohlcv_1m (
    venue TEXT NOT NULL CHECK (venue IN ('binance', 'okx')),
    symbol TEXT NOT NULL,
    ts_ms INTEGER NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL NOT NULL,
    PRIMARY KEY (venue, symbol, ts_ms)
) WITHOUT ROWID;
"""


class BackfillState(StrEnum):
    """Explicit closed lifecycle of the background multi-week backfill worker."""

    IDLE = "idle"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class BackfillStatus:
    state: BackfillState = BackfillState.IDLE
    days: int = 0
    symbols: tuple[str, ...] = ()
    fetched_binance: int = 0
    fetched_okx: int = 0
    started_ms: int | None = None
    finished_ms: int | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "days": self.days,
            "symbols": list(self.symbols),
            "fetched_binance": self.fetched_binance,
            "fetched_okx": self.fetched_okx,
            "started_ms": self.started_ms,
            "finished_ms": self.finished_ms,
            "error": self.error,
        }


def history_db_path(user_data_dir: Path | str) -> Path:
    return Path(user_data_dir) / HISTORY_DB_FILENAME


class DualVenueHistoryStore:
    """Thread-safe SQLite WAL store for persistent Binance + OKX 1m OHLCV bars."""

    def __init__(self, db_path: Path) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._generation = 0
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def upsert_bars(
        self,
        venue: str,
        symbol: str,
        bars: Iterable[Bar1m | Sequence[Any] | dict[str, Any]],
    ) -> int:
        """Idempotently persist 1m bars; returns number of sanitized bars written."""
        v = venue.strip().lower()
        if v not in VALID_VENUES:
            raise ValueError(f"unsupported venue {venue!r}")
        coerced: list[Bar1m] = []
        raw_batch: list[Any] = []
        for item in bars:
            if isinstance(item, Bar1m):
                coerced.append(item)
            else:
                raw_batch.append(item)
        if raw_batch:
            coerced.extend(coerce_bars(raw_batch))
        if not coerced:
            return 0
        rows = [
            (
                v,
                symbol,
                int(b.ts_ms),
                float(b.open),
                float(b.high),
                float(b.low),
                float(b.close),
                float(b.volume),
            )
            for b in coerced
            if math.isfinite(b.open) and b.open > 0.0 and math.isfinite(b.low) and b.low > 0.0
        ]
        if not rows:
            return 0
        with self._lock:
            self._conn.executemany(
                "INSERT OR REPLACE INTO ohlcv_1m "
                "(venue, symbol, ts_ms, open, high, low, close, volume) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            self._conn.commit()
            self._generation += 1
        return len(rows)

    def load_bars(
        self,
        venue: str,
        symbol: str,
        *,
        since_ms: int = 0,
        until_ms: int | None = None,
    ) -> list[Bar1m]:
        v = venue.strip().lower()
        if v not in VALID_VENUES:
            raise ValueError(f"unsupported venue {venue!r}")
        with self._lock:
            if until_ms is not None:
                cur = self._conn.execute(
                    "SELECT ts_ms, open, high, low, close, volume FROM ohlcv_1m "
                    "WHERE venue = ? AND symbol = ? AND ts_ms >= ? AND ts_ms <= ? "
                    "ORDER BY ts_ms ASC",
                    (v, symbol, int(since_ms), int(until_ms)),
                )
            else:
                cur = self._conn.execute(
                    "SELECT ts_ms, open, high, low, close, volume FROM ohlcv_1m "
                    "WHERE venue = ? AND symbol = ? AND ts_ms >= ? ORDER BY ts_ms ASC",
                    (v, symbol, int(since_ms)),
                )
            rows = cur.fetchall()
        return [
            Bar1m(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]))
            for r in rows
        ]

    def range_bounds(self, venue: str, symbol: str) -> tuple[int | None, int | None, int]:
        v = venue.strip().lower()
        with self._lock:
            row = self._conn.execute(
                "SELECT MIN(ts_ms), MAX(ts_ms), COUNT(*) FROM ohlcv_1m "
                "WHERE venue = ? AND symbol = ?",
                (v, symbol),
            ).fetchone()
        if not row or not row[2]:
            return None, None, 0
        return int(row[0]), int(row[1]), int(row[2])

    def coverage_summary(self, symbols: Sequence[str]) -> dict[str, Any]:
        """Return per-symbol coverage metrics across Binance and OKX."""
        per_symbol: dict[str, dict[str, Any]] = {}
        total_binance = 0
        total_okx = 0
        min_coverage_h: float | None = None
        for sym in symbols:
            b_min, b_max, b_cnt = self.range_bounds(VENUE_BINANCE, sym)
            o_min, o_max, o_cnt = self.range_bounds(VENUE_OKX, sym)
            total_binance += b_cnt
            total_okx += o_cnt
            cov_h = round(b_cnt / 60.0, 2)
            okx_h = round(o_cnt / 60.0, 2)
            aligned_ratio = round(min(b_cnt, o_cnt) / b_cnt, 4) if b_cnt > 0 else 0.0
            if min_coverage_h is None or cov_h < min_coverage_h:
                min_coverage_h = cov_h
            per_symbol[sym] = {
                "binance_bars": b_cnt,
                "okx_bars": o_cnt,
                "binance_hours": cov_h,
                "okx_hours": okx_h,
                "binance_first_ms": b_min,
                "binance_last_ms": b_max,
                "okx_first_ms": o_min,
                "okx_last_ms": o_max,
                "aligned_ratio": aligned_ratio,
            }
        return {
            "db_path": str(self.path),
            "generation": self.generation,
            "total_binance_bars": total_binance,
            "total_okx_bars": total_okx,
            "min_coverage_hours": min_coverage_h or 0.0,
            "symbols": per_symbol,
        }


def _binance_symbol_id(symbol: str) -> str:
    return symbol.split(":")[0].replace("/", "").upper()


def _okx_inst_id(symbol: str) -> str:
    return symbol.split(":")[0].replace("/", "-").upper()


def fetch_binance_1m_range(
    client: httpx.Client,
    symbol: str,
    *,
    start_ms: int,
    end_ms: int,
    sleep_s: float = 0.05,
    max_pages: int = 60,
) -> list[Bar1m]:
    """Paginate Binance public ``/api/v3/klines`` 1m bars in [start_ms, end_ms]."""
    pair_id = _binance_symbol_id(symbol)
    cursor = int(start_ms)
    out: list[Bar1m] = []
    for _ in range(max_pages):
        if cursor >= end_ms:
            break
        resp = client.get(
            "https://api.binance.com/api/v3/klines",
            params={
                "symbol": pair_id,
                "interval": "1m",
                "startTime": str(cursor),
                "endTime": str(end_ms),
                "limit": "1000",
            },
        )
        resp.raise_for_status()
        rows = resp.json()
        if not isinstance(rows, list) or not rows:
            break
        parsed = [
            [int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])]
            for r in rows
            if isinstance(r, list) and len(r) >= 6
        ]
        bars = coerce_bars(parsed)
        if not bars:
            break
        out.extend(bars)
        next_cursor = bars[-1].ts_ms + MS_PER_MINUTE
        if next_cursor <= cursor or len(rows) < 1000:
            break
        cursor = next_cursor
        if sleep_s > 0.0:
            time.sleep(sleep_s)
    return coerce_bars(out)


def fetch_okx_1m_range(
    client: httpx.Client,
    symbol: str,
    *,
    start_ms: int,
    end_ms: int,
    sleep_s: float = 0.06,
    max_pages: int = 240,
) -> list[Bar1m]:
    """Paginate OKX public 1m candles backwards from ``end_ms`` down to ``start_ms``."""
    inst_id = _okx_inst_id(symbol)
    out: list[Bar1m] = []
    # First pull recent candles (/candles supports up to 300 recent bars)
    after_cursor: int | None = int(end_ms) + MS_PER_MINUTE
    for page in range(max_pages):
        endpoint = (
            "https://www.okx.com/api/v5/market/candles"
            if page == 0
            else "https://www.okx.com/api/v5/market/history-candles"
        )
        limit = "300" if page == 0 else "100"
        params: dict[str, str] = {"instId": inst_id, "bar": "1m", "limit": limit}
        if after_cursor is not None and page > 0:
            params["after"] = str(after_cursor)
        resp = client.get(endpoint, params=params)
        resp.raise_for_status()
        payload = resp.json()
        raw_rows = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(raw_rows, list) or not raw_rows:
            break
        parsed = [
            [int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])]
            for r in raw_rows
            if isinstance(r, list) and len(r) >= 6
        ]
        bars = coerce_bars(parsed)
        if not bars:
            break
        filtered = [b for b in bars if start_ms <= b.ts_ms <= end_ms]
        out.extend(filtered)
        oldest_ts = bars[0].ts_ms
        if oldest_ts <= start_ms:
            break
        if after_cursor is not None and oldest_ts >= after_cursor:
            break
        after_cursor = oldest_ts
        if sleep_s > 0.0:
            time.sleep(sleep_s)
    return coerce_bars(out)


class DualVenueBackfillManager:
    """Single-flight background backfiller for persistent multi-week Binance + OKX 1m bars."""

    def __init__(self, store: DualVenueHistoryStore) -> None:
        self._store = store
        self._lock = threading.Lock()
        self._status = BackfillStatus()

    def status(self) -> BackfillStatus:
        with self._lock:
            return self._status

    def start(self, symbols: Sequence[str], *, days: int = 7) -> tuple[bool, BackfillStatus]:
        """Trigger a single-flight backfill thread; returns (started, status)."""
        clamped_days = max(MIN_BACKFILL_DAYS, min(MAX_BACKFILL_DAYS, int(days)))
        clean_syms = tuple(dict.fromkeys(s.strip() for s in symbols if s and s.strip()))
        if not clean_syms:
            return False, self.status()
        with self._lock:
            if self._status.state is BackfillState.RUNNING:
                return False, self._status
            self._status = BackfillStatus(
                state=BackfillState.RUNNING,
                days=clamped_days,
                symbols=clean_syms,
                started_ms=int(time.time() * 1000),
            )
        th = threading.Thread(
            target=self._run_worker,
            args=(clean_syms, clamped_days),
            name="wick_history_backfill",
            daemon=True,
        )
        th.start()
        return True, self.status()

    def _run_worker(self, symbols: tuple[str, ...], days: int) -> None:
        now_ms = (int(time.time() * 1000) // MS_PER_MINUTE) * MS_PER_MINUTE
        target_start = now_ms - days * MS_PER_DAY
        total_b = 0
        total_o = 0
        try:
            with httpx.Client(timeout=httpx.Timeout(8.0, connect=3.0)) as client:
                for sym in symbols:
                    # Idempotent gap fill for Binance
                    b_min, b_max, _ = self._store.range_bounds(VENUE_BINANCE, sym)
                    if b_min is None or b_min > target_start + MS_PER_MINUTE:
                        end_cap = b_min if (b_min is not None and b_min < now_ms) else now_ms
                        bars_b = fetch_binance_1m_range(
                            client, sym, start_ms=target_start, end_ms=end_cap
                        )
                        total_b += self._store.upsert_bars(VENUE_BINANCE, sym, bars_b)
                    if b_max is not None and b_max < now_ms - 2 * MS_PER_MINUTE:
                        bars_b_tail = fetch_binance_1m_range(
                            client, sym, start_ms=b_max, end_ms=now_ms
                        )
                        total_b += self._store.upsert_bars(VENUE_BINANCE, sym, bars_b_tail)

                    # Idempotent gap fill for OKX
                    o_min, o_max, _ = self._store.range_bounds(VENUE_OKX, sym)
                    if o_min is None or o_min > target_start + MS_PER_MINUTE:
                        end_cap_o = o_min if (o_min is not None and o_min < now_ms) else now_ms
                        bars_o = fetch_okx_1m_range(
                            client, sym, start_ms=target_start, end_ms=end_cap_o
                        )
                        total_o += self._store.upsert_bars(VENUE_OKX, sym, bars_o)
                    if o_max is not None and o_max < now_ms - 2 * MS_PER_MINUTE:
                        bars_o_tail = fetch_okx_1m_range(
                            client, sym, start_ms=o_max, end_ms=now_ms
                        )
                        total_o += self._store.upsert_bars(VENUE_OKX, sym, bars_o_tail)

                    with self._lock:
                        self._status = BackfillStatus(
                            state=BackfillState.RUNNING,
                            days=days,
                            symbols=symbols,
                            fetched_binance=total_b,
                            fetched_okx=total_o,
                            started_ms=self._status.started_ms,
                        )
            with self._lock:
                self._status = BackfillStatus(
                    state=BackfillState.COMPLETED,
                    days=days,
                    symbols=symbols,
                    fetched_binance=total_b,
                    fetched_okx=total_o,
                    started_ms=self._status.started_ms,
                    finished_ms=int(time.time() * 1000),
                )
        except Exception as exc:
            logger.warning("Dual-venue history backfill failed: %s", exc, exc_info=True)
            with self._lock:
                self._status = BackfillStatus(
                    state=BackfillState.FAILED,
                    days=days,
                    symbols=symbols,
                    fetched_binance=total_b,
                    fetched_okx=total_o,
                    started_ms=self._status.started_ms,
                    finished_ms=int(time.time() * 1000),
                    error=f"{type(exc).__name__}: {exc}"[:240],
                )
