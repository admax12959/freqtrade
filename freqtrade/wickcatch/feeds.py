"""T2 read-only market-feed thread (reference venue, breadth basket, own-venue observer).

Follows Freqtrade's ``ExchangeWS`` ``Thread + asyncio`` pattern using public
channels only (zero API keys). Never subscribes to ``watch_trades``; uses 1m
OHLCV/ticker so message rates stay bounded during crash storms. Publishes an
immutable ``FeedSnapshot`` by single reference replacement (single writer,
lock-free readers on T1 and T4). Monotonic timestamps feed staleness checks so
wall-clock NTP jumps cannot forge freshness or spurious halts.
"""

from __future__ import annotations

import asyncio
import logging
import math
import threading
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any


logger = logging.getLogger(__name__)

DEFAULT_BASKET: tuple[str, ...] = (
    "BTC/USDT",
    "ETH/USDT",
    "BNB/USDT",
    "SOL/USDT",
    "XRP/USDT",
    "ADA/USDT",
    "DOGE/USDT",
    "AVAX/USDT",
    "DOT/USDT",
    "LINK/USDT",
    "LTC/USDT",
    "BCH/USDT",
    "ATOM/USDT",
    "UNI/USDT",
    "NEAR/USDT",
)


@dataclass(frozen=True, slots=True)
class VenueTick:
    price: float
    window_high: float
    window_low: float
    mono_s: float
    ts_ms: int
    candle_open: float | None = None
    candle_high: float | None = None
    candle_low: float | None = None
    candle_ts_ms: int | None = None

    @property
    def intrabar_drawdown(self) -> float:
        """Current 1m intrabar downward wick depth ``max(0, (open - low) / open)``."""
        op = (
            self.candle_open
            if self.candle_open is not None and self.candle_open > 0.0
            else self.window_high
        )
        lo = (
            self.candle_low
            if self.candle_low is not None and self.candle_low > 0.0
            else self.window_low
        )
        if op <= 0.0 or lo <= 0.0:
            return 0.0
        return max(0.0, (op - lo) / op)

    @property
    def intrabar_rebound_ratio(self) -> float:
        """Fraction of current 1m lower wick already recovered, in ``[0, 1]``."""
        op = (
            self.candle_open
            if self.candle_open is not None and self.candle_open > 0.0
            else self.window_high
        )
        lo = (
            self.candle_low
            if self.candle_low is not None and self.candle_low > 0.0
            else self.window_low
        )
        if op <= lo or op <= 0.0:
            return 0.0
        return max(0.0, min(1.0, (self.price - lo) / (op - lo)))


@dataclass(frozen=True, slots=True)
class FeedSnapshot:
    own: Mapping[str, VenueTick]
    ref: Mapping[str, VenueTick]
    own_last_mono: float | None
    ref_last_mono: float | None

    def own_age_ms(self, now_mono: float | None = None) -> float | None:
        if self.own_last_mono is None:
            return None
        ref = time.monotonic() if now_mono is None else now_mono
        return max(0.0, (ref - self.own_last_mono) * 1000.0)

    def ref_age_ms(self, now_mono: float | None = None) -> float | None:
        if self.ref_last_mono is None:
            return None
        ref = time.monotonic() if now_mono is None else now_mono
        return max(0.0, (ref - self.ref_last_mono) * 1000.0)

    def effective_own_age_ms(
        self, dp_candle_age_ms: float | None, now_mono: float | None = None
    ) -> float | None:
        """Double-guarded own-venue staleness: max(t2_own_age_ms, dp_candle_age_ms)."""
        t2 = self.own_age_ms(now_mono)
        if t2 is None:
            return dp_candle_age_ms
        if dp_candle_age_ms is None:
            return t2
        return max(t2, dp_candle_age_ms)


class ReadOnlyFeedHub:
    """Thread-safe holder for the latest immutable ``FeedSnapshot`` plus optional WS thread."""

    def __init__(
        self,
        *,
        symbols: Iterable[str],
        basket: Iterable[str] = DEFAULT_BASKET,
        on_price: Callable[[str, float, int], None] | None = None,
        own_exchange_id: str | None = None,
        ref_exchange_id: str | None = None,
        enabled: bool = False,
    ) -> None:
        self.symbols = tuple(dict.fromkeys(symbols))
        self.basket = tuple(dict.fromkeys((*self.symbols, *basket)))
        self._on_price = on_price
        self._own_exchange_id = own_exchange_id
        self._ref_exchange_id = ref_exchange_id
        self._enabled = enabled
        self._own: dict[str, VenueTick] = {}
        self._ref: dict[str, VenueTick] = {}
        self._own_proxy: Mapping[str, VenueTick] = MappingProxyType({})
        self._ref_proxy: Mapping[str, VenueTick] = MappingProxyType({})
        self._own_last: float | None = None
        self._ref_last: float | None = None
        self._last_price_emit: dict[str, tuple[float, float]] = {}
        self._snapshot = FeedSnapshot(self._own_proxy, self._ref_proxy, None, None)
        self._stop = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    @property
    def snapshot(self) -> FeedSnapshot:
        return self._snapshot

    def update(
        self,
        *,
        venue: str,
        symbol: str,
        price: float,
        high: float | None = None,
        low: float | None = None,
        mono_s: float | None = None,
        ts_ms: int | None = None,
        candle_open: float | None = None,
        candle_ts_ms: int | None = None,
    ) -> FeedSnapshot:
        """O(1) update of symbol window + 1m candle OHLC and publish immutable snapshot."""
        if not math.isfinite(price) or price <= 0.0:
            raise ValueError(f"price must be finite and > 0, got {price!r}")
        now_m = time.monotonic() if mono_s is None else float(mono_s)
        now_ms = int(time.time() * 1000) if ts_ms is None else int(ts_ms)
        table = self._own if venue == "own" else self._ref
        prev = table.get(symbol)
        hi = max(price, high if high is not None else price, prev.window_high if prev else price)
        lo = min(price, low if low is not None else price, prev.window_low if prev else price)
        c_open: float | None = None
        c_high: float | None = None
        c_low: float | None = None
        c_ts: int | None = candle_ts_ms
        if candle_open is not None and math.isfinite(candle_open) and candle_open > 0.0:
            same_bar = prev is not None and c_ts is not None and prev.candle_ts_ms == c_ts
            valid_hi = high if (high is not None and math.isfinite(high) and high > 0.0) else price
            valid_lo = low if (low is not None and math.isfinite(low) and low > 0.0) else price
            raw_hi = max(price, candle_open, valid_hi)
            raw_lo = min(price, candle_open, valid_lo)
            c_open = (
                prev.candle_open
                if (same_bar and prev.candle_open is not None)
                else float(candle_open)
            )
            c_high = (
                max(raw_hi, prev.candle_high)
                if (same_bar and prev.candle_high is not None)
                else raw_hi
            )
            c_low = (
                min(raw_lo, prev.candle_low)
                if (same_bar and prev.candle_low is not None)
                else raw_lo
            )
        elif prev is not None and prev.candle_open is not None and c_ts is None:
            c_open = prev.candle_open
            c_high = max(price, prev.candle_high if prev.candle_high is not None else price)
            c_low = min(price, prev.candle_low if prev.candle_low is not None else price)
            c_ts = prev.candle_ts_ms
        table[symbol] = VenueTick(
            price, hi, lo, now_m, now_ms, c_open, c_high, c_low, c_ts
        )
        if venue == "own":
            self._own_last = now_m
            self._own_proxy = MappingProxyType(dict(self._own))
            if self._on_price is not None:
                prev_emit = self._last_price_emit.get(symbol)
                should_emit = (
                    prev_emit is None
                    or (now_m - prev_emit[0]) >= 0.20
                    or abs(price - prev_emit[1]) / max(prev_emit[1], 1e-12) >= 0.0002
                )
                if should_emit:
                    self._last_price_emit[symbol] = (now_m, price)
                    self._on_price(symbol, price, now_ms)
        else:
            self._ref_last = now_m
            self._ref_proxy = MappingProxyType(dict(self._ref))
        self._snapshot = FeedSnapshot(
            self._own_proxy,
            self._ref_proxy,
            self._own_last,
            self._ref_last,
        )
        return self._snapshot

    def reset_window(self, symbol: str) -> None:
        for table in (self._own, self._ref):
            tick = table.get(symbol)
            if tick is not None:
                table[symbol] = VenueTick(
                    tick.price, tick.price, tick.price, tick.mono_s, tick.ts_ms
                )
        self._own_proxy = MappingProxyType(dict(self._own))
        self._ref_proxy = MappingProxyType(dict(self._ref))
        self._snapshot = FeedSnapshot(
            self._own_proxy,
            self._ref_proxy,
            self._own_last,
            self._ref_last,
        )

    def start(self) -> None:
        """Start the public ccxt.pro watcher thread (no-op unless ``enabled=True``)."""
        if not self._enabled or self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(name="wick_ro_feed", target=self._run_thread, daemon=True)
        self._thread.start()

    def stop(self, timeout_s: float = 5.0) -> None:
        self._stop.set()
        loop = self._loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._cancel_all, loop)
        if self._thread is not None:
            self._thread.join(timeout=timeout_s)
            self._thread = None

    @staticmethod
    def _cancel_all(loop: asyncio.AbstractEventLoop) -> None:
        for task in asyncio.all_tasks(loop):
            task.cancel()

    def _run_thread(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._watch_all())
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("Wick read-only feed thread crashed; staleness gate will halt quoting")
        finally:
            loop.close()
            self._loop = None

    async def _watch_all(self) -> None:
        import ccxt.pro as ccxtpro  # local import keeps module usable without network/ws

        clients: list[Any] = []
        tasks: list[Awaitable[Any]] = []
        if self._own_exchange_id and hasattr(ccxtpro, self._own_exchange_id):
            own_ex = getattr(ccxtpro, self._own_exchange_id)({"enableRateLimit": True})
            clients.append(own_ex)
            tasks.extend(self._watch_symbol(own_ex, "own", sym) for sym in self.symbols)
        if self._ref_exchange_id and hasattr(ccxtpro, self._ref_exchange_id):
            ref_ex = getattr(ccxtpro, self._ref_exchange_id)({"enableRateLimit": True})
            clients.append(ref_ex)
            tasks.extend(self._watch_symbol(ref_ex, "ref", sym) for sym in self.basket)
        try:
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            for client in clients:
                try:
                    await client.close()
                except Exception:
                    logger.debug("Ignoring feed client close error", exc_info=True)

    async def _watch_symbol(self, exchange: Any, venue: str, symbol: str) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                candles = await exchange.watch_ohlcv(symbol, "1m")
                backoff = 1.0
                if candles:
                    last = candles[-1]
                    open_px = float(last[1])
                    high = float(last[2])
                    low = float(last[3])
                    close = float(last[4])
                    candle_ts_ms = int(last[0])
                    if close > 0.0:
                        self.update(
                            venue=venue,
                            symbol=symbol,
                            price=close,
                            high=high,
                            low=low,
                            ts_ms=int(time.time() * 1000),
                            candle_open=open_px if open_px > 0.0 else None,
                            candle_ts_ms=candle_ts_ms,
                        )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("Wick feed %s %s disconnected: %s", venue, symbol, exc)
                await asyncio.sleep(backoff)
                backoff = min(30.0, backoff * 2.0)


def is_feed_stale(age_ms: float | None, threshold_ms: float) -> bool:
    """Fail-closed: missing or negative-sanitized age exceeding threshold is stale."""
    if age_ms is None or not math.isfinite(age_ms):
        return True
    return age_ms > threshold_ms
