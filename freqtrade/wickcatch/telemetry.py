"""T4 telemetry hub: lock-free-friendly latest-wins state slots, event ring, bounded WS queues.

Never writes into Freqtrade's unbounded ``MessageStream``. Each connected WS
client gets a bounded ``asyncio.Queue`` (256 frames). When full, lossy ``state``
frames are dropped/coalesced first; if lossless ``event`` frames overflow, the
client is disconnected with close code ``4001`` so it reconnects and resyncs via
snapshot. Heartbeats run on T4's own ``asyncio`` timer using monotonic timestamps
published by T1 and T2, so a stalled T1 (e.g. blocked on ``fetch_order``) still
produces live lag/staleness alerts.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


WS_CLOSE_RESYNC = 4001
DEFAULT_RING_SIZE = 5000
DEFAULT_CLIENT_QUEUE_SIZE = 256
STATE_FLUSH_INTERVAL_S = 0.5  # <= 2 Hz per symbol
HEARTBEAT_INTERVAL_S = 1.0


@dataclass(slots=True, eq=False)
class _Client:
    queue: asyncio.Queue[dict[str, Any]] = field(
        default_factory=lambda: asyncio.Queue(maxsize=DEFAULT_CLIENT_QUEUE_SIZE)
    )
    visible: bool = True
    pending_states: dict[str, dict[str, Any]] = field(default_factory=dict)
    overflowed: bool = False


class TelemetryHub:
    """Thread-safe producer API (T1/T2) bridged to an asyncio subscriber set (T4)."""

    def __init__(
        self,
        *,
        run_id: str,
        mode: str,
        execution_policy: str = "approval_required",
        ring_size: int = DEFAULT_RING_SIZE,
        state_interval_s: float = STATE_FLUSH_INTERVAL_S,
        heartbeat_interval_s: float = HEARTBEAT_INTERVAL_S,
        initial_head_seq: int = 0,
    ) -> None:
        self.run_id = run_id
        self.mode = mode
        self.execution_policy = execution_policy
        self._state_interval_s = state_interval_s
        self._heartbeat_interval_s = heartbeat_interval_s
        self._lock = threading.Lock()
        self._states: dict[str, dict[str, Any]] = {}
        self._ring: deque[dict[str, Any]] = deque(maxlen=ring_size)
        self._head_seq = int(initial_head_seq)
        self._heartbeat_provider: Callable[[], dict[str, Any]] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._clients: set[_Client] = set()
        self._tasks: list[asyncio.Task[Any]] = []

    def set_heartbeat_provider(self, provider: Callable[[], dict[str, Any]]) -> None:
        with self._lock:
            self._heartbeat_provider = provider

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        if self._loop is loop and self._tasks:
            return
        self._loop = loop
        self._tasks = [
            loop.create_task(self._state_flush_loop(), name="wick_telemetry_state"),
            loop.create_task(self._heartbeat_loop(), name="wick_telemetry_hb"),
        ]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    def publish_state(self, symbol: str, frame: dict[str, Any]) -> None:
        """Non-blocking publish of a per-symbol latest-wins state snapshot."""
        with self._lock:
            self._states[symbol] = frame
            loop = self._loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._stage_state, symbol, frame)

    def publish_price(self, symbol: str, price: float, ts_ms: int) -> None:
        """Non-blocking T2 price update on top of the latest T1 decision frame."""
        with self._lock:
            cur = self._states.get(symbol)
            if cur is None:
                return
            updated = {**cur, "price": price, "ts_ms": ts_ms}
            self._states[symbol] = updated
            loop = self._loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._stage_state, symbol, updated)

    def publish_event(
        self,
        *,
        seq: int,
        ts_ms: int,
        symbol: str | None,
        event_kind: str,
        payload: dict[str, Any],
    ) -> None:
        """Non-blocking publish of a lossless ledger-ordered event."""
        frame = {
            "kind": "event",
            "seq": seq,
            "run_id": self.run_id,
            "ts_ms": ts_ms,
            "symbol": symbol,
            "event_kind": event_kind,
            "payload": payload,
        }
        with self._lock:
            self._ring.append(frame)
            self._head_seq = max(self._head_seq, seq)
            loop = self._loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._fanout_event, frame)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "kind": "snapshot",
                "reset": True,
                "run_id": self.run_id,
                "mode": self.mode,
                "execution_policy": self.execution_policy,
                "head_seq": self._head_seq,
                "symbols": list(self._states.values()),
                "events": list(self._ring),
            }

    def replay_since(
        self, after_seq: int, client_run_id: str | None
    ) -> tuple[bool, list[dict[str, Any]]]:
        """Return ``(needs_snapshot, frames)`` for a reconnecting client."""
        with self._lock:
            if client_run_id is not None and client_run_id != self.run_id:
                return True, []
            if not self._ring:
                return after_seq != self._head_seq, []
            oldest = int(self._ring[0]["seq"])
            if after_seq < oldest - 1 or after_seq > self._head_seq:
                return True, []
            missed = [f for f in self._ring if int(f["seq"]) > after_seq]
            return False, missed

    def build_heartbeat(self) -> dict[str, Any]:
        with self._lock:
            provider = self._heartbeat_provider
            head = self._head_seq
            mode = self.mode
        if provider is not None:
            return provider()
        return {
            "kind": "hb",
            "ts_ms": int(time.time() * 1000),
            "head_seq": head,
            "mode": mode,
            "execution_policy": self.execution_policy,
            "boot_state": "AWAITING_STARTUP_RECONCILE",
            "halted_reason": None,
            "feed": {
                "own_age_ms": None,
                "ref_age_ms": None,
                "loop_lag_ms": None,
                "own_stale": True,
                "ref_stale": True,
            },
            "portfolio_budget": {
                "limit": 0.0,
                "pending_approval": 0.0,
                "resting": 0.0,
                "position": 0.0,
            },
        }

    def register(self) -> _Client:
        client = _Client()
        self._clients.add(client)
        return client

    def unregister(self, client: _Client) -> None:
        self._clients.discard(client)

    def set_visibility(self, client: _Client, visible: bool) -> None:
        client.visible = bool(visible)
        if visible:
            with self._lock:
                states = dict(self._states)
            client.pending_states.update(states)

    def enqueue_frame(self, client: _Client, frame: dict[str, Any]) -> bool:
        """Enqueue one frame; returns False when the client must be closed with 4001."""
        if client.overflowed:
            return False
        if frame.get("kind") == "state":
            if not client.visible:
                return True
            if client.queue.full():
                return True
            client.queue.put_nowait(frame)
            return True
        if client.queue.full():
            self._evict_lossy(client)
        if client.queue.full():
            client.overflowed = True
            return False
        client.queue.put_nowait(frame)
        return True

    @staticmethod
    def _evict_lossy(client: _Client) -> None:
        kept: list[dict[str, Any]] = []
        while not client.queue.empty():
            item = client.queue.get_nowait()
            if item.get("kind") != "state":
                kept.append(item)
        for item in kept:
            client.queue.put_nowait(item)

    def _stage_state(self, symbol: str, frame: dict[str, Any]) -> None:
        for client in self._clients:
            if client.visible:
                client.pending_states[symbol] = frame

    def _fanout_event(self, frame: dict[str, Any]) -> None:
        for client in list(self._clients):
            self.enqueue_frame(client, frame)

    async def _state_flush_loop(self) -> None:
        while True:
            await asyncio.sleep(self._state_interval_s)
            for client in list(self._clients):
                if not client.pending_states:
                    continue
                frames = list(client.pending_states.values())
                client.pending_states.clear()
                for frame in frames:
                    self.enqueue_frame(client, frame)

    async def _heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(self._heartbeat_interval_s)
            hb = self.build_heartbeat()
            for client in list(self._clients):
                self.enqueue_frame(client, hb)
