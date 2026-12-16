# ruff: noqa: RUF001
"""3-state circuit breaker and sliding-window RPM / daily token budget guards."""

from __future__ import annotations

import threading
import time
from collections import deque
from datetime import UTC, datetime
from typing import Any

from freqtrade.llm.types import CircuitState


class CircuitBreaker:
    """Thread-safe 3-state circuit breaker (CLOSED -> OPEN -> HALF_OPEN -> CLOSED)."""

    def __init__(
        self,
        failure_threshold: int = 3,
        cooldown_secs: float = 60.0,
    ) -> None:
        self._failure_threshold = max(1, failure_threshold)
        self._cooldown_secs = max(1.0, cooldown_secs)
        self._lock = threading.Lock()
        self._state = CircuitState.CLOSED
        self._consecutive_failures = 0
        self._opened_at: float | None = None
        self._half_open_probe_in_flight = False

    @property
    def state(self) -> CircuitState:
        with self._lock:
            return self._current_state_locked(time.monotonic())

    @property
    def consecutive_failures(self) -> int:
        with self._lock:
            return self._consecutive_failures

    def _current_state_locked(self, now: float) -> CircuitState:
        if (
            self._state == CircuitState.OPEN
            and self._opened_at is not None
            and (now - self._opened_at) >= self._cooldown_secs
        ):
            return CircuitState.HALF_OPEN
        return self._state

    def can_allow(self) -> bool:
        """Side-effect-free precheck: True if CLOSED or HALF_OPEN with no probe in flight."""
        now = time.monotonic()
        with self._lock:
            cur = self._current_state_locked(now)
            if cur == CircuitState.CLOSED:
                return True
            if cur == CircuitState.OPEN:
                return False
            return not self._half_open_probe_in_flight

    def allow_request(self) -> tuple[bool, CircuitState]:
        """Return (allowed, state). In HALF_OPEN only a single probe is allowed."""
        now = time.monotonic()
        with self._lock:
            cur = self._current_state_locked(now)
            if cur == CircuitState.CLOSED:
                return True, cur
            if cur == CircuitState.OPEN:
                return False, cur
            # HALF_OPEN
            if self._half_open_probe_in_flight:
                return False, CircuitState.OPEN
            self._state = CircuitState.HALF_OPEN
            self._half_open_probe_in_flight = True
            return True, CircuitState.HALF_OPEN

    def record_success(self) -> bool:
        """Record a valid response. Returns True if transitioning from OPEN/HALF_OPEN to CLOSED."""
        with self._lock:
            recovered = self._state != CircuitState.CLOSED
            self._state = CircuitState.CLOSED
            self._consecutive_failures = 0
            self._opened_at = None
            self._half_open_probe_in_flight = False
            return recovered

    def record_failure(self) -> bool:
        """Record a failure. Returns True if this failure just tripped the circuit OPEN."""
        now = time.monotonic()
        with self._lock:
            prev_state = self._state
            self._consecutive_failures += 1
            self._half_open_probe_in_flight = False
            if (
                prev_state == CircuitState.HALF_OPEN
                or self._consecutive_failures >= self._failure_threshold
            ):
                self._state = CircuitState.OPEN
                self._opened_at = now
                return prev_state != CircuitState.OPEN
            return False

    def reset(self) -> None:
        with self._lock:
            self._state = CircuitState.CLOSED
            self._consecutive_failures = 0
            self._opened_at = None
            self._half_open_probe_in_flight = False


class UsageBudgetGuard:
    """Sliding-window RPM limiter and UTC-day token budget tracker."""

    def __init__(self, rpm_limit: int = 60, daily_token_limit: int = 2_000_000) -> None:
        self._rpm_limit = max(1, rpm_limit)
        self._daily_token_limit = max(1000, daily_token_limit)
        self._lock = threading.Lock()
        self._req_times: deque[float] = deque()
        self._day_key = self._utc_day()
        self._daily_tokens = 0
        self._daily_requests = 0

    @staticmethod
    def _utc_day() -> str:
        return datetime.now(UTC).strftime("%Y-%m-%d")

    def _roll_day_locked(self, day: str) -> None:
        if day != self._day_key:
            self._day_key = day
            self._daily_tokens = 0
            self._daily_requests = 0

    def configure(self, *, rpm_limit: int, daily_token_limit: int) -> None:
        with self._lock:
            self._rpm_limit = max(1, rpm_limit)
            self._daily_token_limit = max(1000, daily_token_limit)

    def hydrate_today(self, requests_used: int, tokens_used: int, utc_day: str) -> None:
        """Hydrate UTC-day telemetry counters from persistent logs without polluting 60s RPM."""
        today = self._utc_day()
        with self._lock:
            if utc_day == today:
                self._day_key = utc_day
                self._daily_requests = max(0, int(requests_used))
                self._daily_tokens = max(0, int(tokens_used))
            else:
                self._day_key = today
                self._daily_requests = 0
                self._daily_tokens = 0

    def can_consume_request(self) -> bool:
        """Side-effect-free precheck against 60s RPM window and UTC-day token budget."""
        now = time.monotonic()
        day = self._utc_day()
        with self._lock:
            self._roll_day_locked(day)
            cutoff = now - 60.0
            while self._req_times and self._req_times[0] < cutoff:
                self._req_times.popleft()
            if len(self._req_times) >= self._rpm_limit:
                return False
            return self._daily_tokens < self._daily_token_limit

    def check_and_consume_request(self) -> tuple[bool, str]:
        now = time.monotonic()
        day = self._utc_day()
        with self._lock:
            self._roll_day_locked(day)
            cutoff = now - 60.0
            while self._req_times and self._req_times[0] < cutoff:
                self._req_times.popleft()
            if len(self._req_times) >= self._rpm_limit:
                return False, f"已触发每分钟请求上限（{self._rpm_limit} RPM），本次推理已限流。"
            if self._daily_tokens >= self._daily_token_limit:
                return (
                    False,
                    f"已达到每日 Token 预算上限（{self._daily_token_limit}），本次推理已限流。",
                )
            self._req_times.append(now)
            self._daily_requests += 1
            return True, ""

    def record_tokens(self, total_tokens: int) -> None:
        if total_tokens <= 0:
            return
        day = self._utc_day()
        with self._lock:
            self._roll_day_locked(day)
            self._daily_tokens += total_tokens

    def get_usage_snapshot(self) -> dict[str, Any]:
        """Return current UTC-day request/token usage and 60s RPM window telemetry."""
        now = time.monotonic()
        day = self._utc_day()
        with self._lock:
            self._roll_day_locked(day)
            cutoff = now - 60.0
            while self._req_times and self._req_times[0] < cutoff:
                self._req_times.popleft()
            ratio = (
                round(self._daily_tokens / self._daily_token_limit, 4)
                if self._daily_token_limit > 0
                else 0.0
            )
            return {
                "utc_day": self._day_key,
                "today_requests": self._daily_requests,
                "today_tokens": self._daily_tokens,
                "daily_token_limit": self._daily_token_limit,
                "daily_token_ratio": ratio,
                "rpm_window_requests": len(self._req_times),
                "rpm_limit": self._rpm_limit,
            }
