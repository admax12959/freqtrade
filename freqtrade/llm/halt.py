# ruff: noqa: RUF001
"""Persistent deterministic halt latch, conservative MtM risk epochs, and burst detectors."""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from freqtrade.constants import Config
from freqtrade.enums import RPCMessageType
from freqtrade.llm.store import LLMStore
from freqtrade.llm.types import (
    AccountPnLSnapshot,
    ErrorClass,
    ExecutionStatus,
    HaltStateOut,
    RiskEpochOut,
)


logger = logging.getLogger(__name__)

DAILY_LOSS_THRESHOLD = -0.02
PEAK_DRAWDOWN_THRESHOLD = -0.10
PEAK_PERSIST_DELTA_RATIO = 0.001
CONSECUTIVE_LOSS_LIMIT = 3
BREAKEVEN_EPSILON = 1e-9
PARSE_BURST_LIMIT = 3
BUCKET_BURST_LIMIT = 3
CAPITAL_CONFIRM_TOLERANCE = 0.01
_MAX_TRACKED_BUCKETS = 32

_PARSE_ERROR_CLASSES = frozenset(
    {
        ErrorClass.INVALID_JSON,
        ErrorClass.SCHEMA_VALIDATION_ERROR,
        ErrorClass.THINKING_TRUNCATED,
    }
)
_OK_CLASSES = frozenset({ErrorClass.NONE, ErrorClass.LOW_CONFIDENCE})
_LOCAL_FAST_FAIL_CLASSES = frozenset(
    {
        ErrorClass.CIRCUIT_OPEN,
        ErrorClass.RATE_LIMITED,
        ErrorClass.STALE_TTL,
        ErrorClass.UNAVAILABLE,
        ErrorClass.SSRF_BLOCKED,
    }
)


class HaltCode(StrEnum):
    HALT_DAILY_LOSS = "HALT_DAILY_LOSS"
    HALT_PEAK_DRAWDOWN = "HALT_PEAK_DRAWDOWN"
    HALT_CONSECUTIVE_LOSS = "HALT_CONSECUTIVE_LOSS"
    HALT_LLM_PARSE_BURST = "HALT_LLM_PARSE_BURST"
    HALT_LLM_TIMEOUT_BURST = "HALT_LLM_TIMEOUT_BURST"
    HALT_LLM_PROVIDER_BURST = "HALT_LLM_PROVIDER_BURST"


class HaltResumeError(ValueError):
    """Fail-closed error raised when manual halt resume preconditions fail."""

    def __init__(self, code: str, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _parse_utc_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    text = str(value).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text)
        return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    except ValueError:
        return None


def _extract_utc_day(ts_utc: str | None) -> str:
    dt = _parse_utc_dt(ts_utc)
    if dt is not None:
        return dt.strftime("%Y-%m-%d")
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _positive_finite(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or f <= 0.0:
        return None
    return f


def resolve_baseline_capital(
    config: Config,
    *,
    wallets_total: float | None = None,
    dry_run: bool | None = None,
) -> float | None:
    """Resolve baseline_capital strictly per priority (live never falls back to dry_run_wallet)."""
    is_dry_run = bool(config.get("dry_run", True)) if dry_run is None else bool(dry_run)

    avail = _positive_finite(config.get("available_capital"))
    if avail is not None:
        return avail

    wt = _positive_finite(wallets_total)
    if wt is not None:
        return wt

    if is_dry_run:
        return _positive_finite(config.get("dry_run_wallet"))

    # Live mode: fail-closed, NEVER fallback to dry_run_wallet
    return None


class HaltEvaluator:
    """Persistent deterministic halt latch owning halt_lock with strict zero-I/O lock discipline.

    Global lock ordering:
        _exit_lock -> halt_lock -> approval_manager._lock -> LLMStore._write_lock
    """

    def __init__(
        self,
        store: LLMStore,
        config: Config,
        *,
        rpc: Any | None = None,
        on_halt_void_entries: Callable[[], Any] | None = None,
    ) -> None:
        self._store = store
        self._config = config
        self._rpc = rpc
        self._on_halt_void_entries = on_halt_void_entries
        self.halt_lock = threading.RLock()

        # Persisted runtime state mirrors
        self._is_halted: bool = False
        self._halt_code: str = ""
        self._actual_value: float | None = None
        self._threshold_value: float | None = None
        self._trigger_detail: dict[str, Any] = {}
        self._halted_at: str | None = None
        self._active_epoch_id: int | None = None
        self._active_epoch: RiskEpochOut | None = None
        self._utc_day_key: str = ""
        self._utc_day_baseline_total_pnl_abs: float = 0.0
        self._binding_epoch: int = 1

        # High-water mark tracking (in-memory exact vs persisted 0.1% throttled)
        self._in_mem_peak_pnl_abs: float = 0.0
        self._persisted_peak_pnl_abs: float = 0.0
        self._last_snapshot: AccountPnLSnapshot | None = None

        # Per-(role, provider_id, prompt_version_id) error streak trackers
        self._parse_streaks: dict[tuple[str, str, str], int] = {}
        # key -> {candle_ts: [has_ok, has_timeout, has_provider_err]}
        self._candle_buckets: dict[tuple[str, str, str], dict[int, list[bool]]] = {}
        # Hydrated streak floors from previous process lifetime (before new buckets arrive)
        self._hydrated_timeout_streaks: dict[tuple[str, str, str], int] = {}
        self._hydrated_provider_streaks: dict[tuple[str, str, str], int] = {}

        self.hydrate_from_store()

    def set_on_halt_void_entries(self, callback: Callable[[], Any] | None) -> None:
        with self.halt_lock:
            self._on_halt_void_entries = callback

    def set_rpc(self, rpc: Any | None) -> None:
        with self.halt_lock:
            self._rpc = rpc

    def hydrate_from_store(self) -> None:
        """Load persisted halt latch, active risk epoch, and epoch-scoped error streaks."""
        state = self._store.get_runtime_state()
        epoch_id = state.get("active_epoch_id")
        epoch = self._store.get_risk_epoch(int(epoch_id)) if epoch_id is not None else None
        streaks = self._store.get_epoch_error_streaks(
            int(epoch_id) if epoch_id is not None else None
        )

        with self.halt_lock:
            self._is_halted = bool(state.get("is_halted", False))
            self._halt_code = str(state.get("halt_code") or "")
            self._actual_value = state.get("actual_value")
            self._threshold_value = state.get("threshold_value")
            detail = state.get("trigger_detail")
            self._trigger_detail = dict(detail) if isinstance(detail, dict) else {}
            self._halted_at = state.get("halted_at")
            self._active_epoch_id = int(epoch_id) if epoch_id is not None else None
            self._active_epoch = epoch
            self._utc_day_key = str(state.get("utc_day_key") or "")
            self._utc_day_baseline_total_pnl_abs = float(
                state.get("utc_day_baseline_total_pnl_abs") or 0.0
            )
            self._binding_epoch = int(state.get("binding_epoch") or 1)
            self._in_mem_peak_pnl_abs = float(epoch.peak_pnl_abs) if epoch is not None else 0.0
            self._persisted_peak_pnl_abs = self._in_mem_peak_pnl_abs

            self._parse_streaks = dict(streaks.get("parse_streaks") or {})
            self._candle_buckets.clear()
            self._hydrated_timeout_streaks = dict(streaks.get("timeout_buckets") or {})
            self._hydrated_provider_streaks = dict(streaks.get("provider_buckets") or {})

    def sync_binding_epoch(self, binding_epoch: int) -> None:
        """Advance binding_epoch fence and reset in-memory burst streaks on epoch change."""
        with self.halt_lock:
            if int(binding_epoch) != self._binding_epoch:
                self._binding_epoch = int(binding_epoch)
                self._parse_streaks.clear()
                self._candle_buckets.clear()
                self._hydrated_timeout_streaks.clear()
                self._hydrated_provider_streaks.clear()

    def is_halted(self) -> bool:
        with self.halt_lock:
            return self._is_halted

    @property
    def active_epoch_id(self) -> int | None:
        with self.halt_lock:
            return self._active_epoch_id

    @property
    def epoch_initialized(self) -> bool:
        with self.halt_lock:
            return self._active_epoch is not None

    @property
    def last_snapshot(self) -> AccountPnLSnapshot | None:
        with self.halt_lock:
            return self._last_snapshot

    def get_halt_state(self) -> HaltStateOut:
        with self.halt_lock:
            snap = self._last_snapshot
            cur_cap = (
                snap.computed_baseline_capital
                if snap is not None and snap.computed_baseline_capital is not None
                else (self._active_epoch.baseline_capital if self._active_epoch else None)
            )
            return HaltStateOut(
                is_halted=self._is_halted,
                halt_code=self._halt_code,
                actual_value=self._actual_value,
                threshold_value=self._threshold_value,
                trigger_detail=dict(self._trigger_detail),
                halted_at=self._halted_at,
                active_epoch_id=self._active_epoch_id,
                current_baseline_capital=cur_cap,
                snapshot_is_degraded=bool(snap.is_degraded) if snap is not None else False,
            )

    def _latch_halt_locked(
        self,
        *,
        halt_code: HaltCode,
        actual_value: float | None,
        threshold_value: float | None,
        trigger_detail: dict[str, Any],
    ) -> tuple[bool, dict[str, Any] | None]:
        """Must be called with self.halt_lock held. Returns (transitioned, alert_info)."""
        if self._is_halted:
            return False, None

        now_iso = datetime.now(UTC).isoformat()
        persisted = self._store.set_halt_state(
            halt_code=halt_code.value,
            actual_value=actual_value,
            threshold_value=threshold_value,
            trigger_detail=trigger_detail,
            halted_at=now_iso,
        )
        if not persisted:
            # Already halted in DB (first-cause latch preserved)
            self._is_halted = True
            return False, None

        self._is_halted = True
        self._halt_code = halt_code.value
        self._actual_value = actual_value
        self._threshold_value = threshold_value
        self._trigger_detail = dict(trigger_detail)
        self._halted_at = now_iso
        return True, {
            "halt_code": halt_code.value,
            "actual_value": actual_value,
            "threshold_value": threshold_value,
            "trigger_detail": dict(trigger_detail),
            "halted_at": now_iso,
        }

    def _after_halt_transition(self, alert_info: dict[str, Any]) -> None:
        """Execute post-halt side effects strictly outside halt_lock (zero network I/O locked)."""
        cb = self._on_halt_void_entries
        if cb is not None:
            try:
                cb()
            except Exception:
                logger.exception("停机跃迁作废待审批入场单回调执行失败")

        rpc = self._rpc
        if rpc is not None:
            code = alert_info["halt_code"]
            actual = alert_info.get("actual_value")
            thresh = alert_info.get("threshold_value")
            msg = (
                f"[LLM][HALT] 触发持久化停机锁存：{code} "
                f"(actual={actual}, threshold={thresh})。"
                "已阻断全部新开仓与加仓，已有持仓退出与交易所止损不受影响，需人工审查后手动恢复。"
            )
            try:
                rpc.send_msg({"type": RPCMessageType.WARNING, "status": msg})
            except Exception:
                logger.warning("发送 LLM 持久化停机告警失败，已忽略。", exc_info=True)

    @staticmethod
    def _collect_boundary_trade_ids(closed_trades: list[dict[str, Any]]) -> list[int]:
        ids: list[int] = []
        for item in closed_trades:
            tid = item.get("trade_id", item.get("id"))
            if tid is not None:
                try:
                    ids.append(int(tid))
                except (TypeError, ValueError):
                    continue
        return sorted(set(ids))

    @staticmethod
    def _parse_closed_trade_item(
        item: dict[str, Any],
        *,
        epoch_start_dt: datetime | None,
        boundary_ids: set[int],
    ) -> tuple[datetime, int, float] | None:
        if item.get("is_open") is True or item.get("is_partial_exit") is True:
            return None
        raw_tid = item.get("trade_id", item.get("id"))
        raw_profit = item.get("close_profit_abs")
        if raw_tid is None or raw_profit is None:
            return None
        try:
            tid = int(raw_tid)
            profit = float(raw_profit)
        except (TypeError, ValueError):
            return None
        if tid in boundary_ids or not math.isfinite(profit) or abs(profit) < BREAKEVEN_EPSILON:
            return None
        close_dt = _parse_utc_dt(
            item.get("close_date_utc") or item.get("closed_at_utc") or item.get("close_date")
        )
        if close_dt is None or (epoch_start_dt is not None and close_dt < epoch_start_dt):
            return None
        return close_dt, tid, profit

    @classmethod
    def _check_consecutive_losses(
        cls,
        epoch: RiskEpochOut,
        closed_trades: list[dict[str, Any]],
    ) -> tuple[bool, list[dict[str, Any]]]:
        epoch_start_dt = _parse_utc_dt(epoch.created_at)
        boundary_ids = set(epoch.boundary_closed_trade_ids)
        eligible: list[tuple[datetime, int, float]] = []

        for item in closed_trades:
            parsed = cls._parse_closed_trade_item(
                item,
                epoch_start_dt=epoch_start_dt,
                boundary_ids=boundary_ids,
            )
            if parsed is not None:
                eligible.append(parsed)

        eligible.sort(key=lambda x: (x[0], x[1]), reverse=True)
        latest_3 = eligible[:CONSECUTIVE_LOSS_LIMIT]
        if len(latest_3) < CONSECUTIVE_LOSS_LIMIT or not all(x[2] < 0.0 for x in latest_3):
            return False, []
        summary = [
            {
                "trade_id": x[1],
                "close_date_utc": x[0].isoformat(),
                "close_profit_abs": round(x[2], 6),
            }
            for x in latest_3
        ]
        return True, summary

    def _lazy_init_epoch_locked(self, snapshot: AccountPnLSnapshot) -> None:
        if snapshot.is_degraded:
            logger.warning(
                "跳过 Epoch 1 初始化：账户快照标记价降级（%s）。",
                snapshot.degraded_reason,
            )
            return
        base_cap = _positive_finite(snapshot.computed_baseline_capital)
        if base_cap is None:
            logger.error(
                "拒绝初始化 Epoch 1：baseline_capital 无效（%s），保持 fail-closed。",
                snapshot.computed_baseline_capital,
            )
            return
        day_key = _extract_utc_day(snapshot.ts_utc)
        boundary_ids = self._collect_boundary_trade_ids(snapshot.closed_trades_since_epoch)
        epoch = self._store.create_risk_epoch(
            baseline_total_pnl_abs=float(snapshot.total_mtm_pnl),
            peak_pnl_abs=0.0,
            baseline_capital=base_cap,
            boundary_closed_trade_ids=boundary_ids,
            audit_reason="epoch_1_lazy_init",
            utc_day_key=day_key,
            set_active=True,
        )
        self._active_epoch = epoch
        self._active_epoch_id = epoch.epoch_id
        self._utc_day_key = day_key
        self._utc_day_baseline_total_pnl_abs = float(snapshot.total_mtm_pnl)
        self._in_mem_peak_pnl_abs = 0.0
        self._persisted_peak_pnl_abs = 0.0

    def _evaluate_mtm_triggers_locked(
        self,
        epoch: RiskEpochOut,
        snapshot: AccountPnLSnapshot,
        *,
        on_trade_close: bool,
    ) -> tuple[bool, dict[str, Any] | None]:
        snap_day = _extract_utc_day(snapshot.ts_utc)
        if (
            snap_day
            and snap_day != self._utc_day_key
            and self._store.roll_utc_day_baseline(snap_day, float(snapshot.total_mtm_pnl))
        ):
            self._utc_day_key = snap_day
            self._utc_day_baseline_total_pnl_abs = float(snapshot.total_mtm_pnl)

        # Trigger 1: UTC daily loss <= -2%
        daily_pnl = float(snapshot.total_mtm_pnl) - self._utc_day_baseline_total_pnl_abs
        daily_ret = daily_pnl / epoch.baseline_capital
        if daily_ret <= DAILY_LOSS_THRESHOLD:
            return self._latch_halt_locked(
                halt_code=HaltCode.HALT_DAILY_LOSS,
                actual_value=round(daily_ret, 6),
                threshold_value=DAILY_LOSS_THRESHOLD,
                trigger_detail={
                    "utc_day_key": self._utc_day_key,
                    "daily_pnl_abs": round(daily_pnl, 6),
                    "baseline_capital": epoch.baseline_capital,
                    "total_mtm_pnl": round(float(snapshot.total_mtm_pnl), 6),
                    "epoch_id": epoch.epoch_id,
                },
            )

        # Trigger 2: Epoch peak drawdown <= -10%
        epoch_trading_pnl = float(snapshot.total_mtm_pnl) - epoch.baseline_total_pnl_abs
        self._in_mem_peak_pnl_abs = max(self._in_mem_peak_pnl_abs, epoch_trading_pnl)

        delta_since_persist = self._in_mem_peak_pnl_abs - self._persisted_peak_pnl_abs
        persist_thresh = PEAK_PERSIST_DELTA_RATIO * epoch.baseline_capital
        if delta_since_persist > 0.0 and (on_trade_close or delta_since_persist >= persist_thresh):
            self._store.update_risk_epoch_peak(epoch.epoch_id, self._in_mem_peak_pnl_abs)
            self._persisted_peak_pnl_abs = self._in_mem_peak_pnl_abs

        denom = epoch.baseline_capital + max(0.0, self._in_mem_peak_pnl_abs)
        drawdown = (epoch_trading_pnl - self._in_mem_peak_pnl_abs) / denom
        if drawdown <= PEAK_DRAWDOWN_THRESHOLD:
            return self._latch_halt_locked(
                halt_code=HaltCode.HALT_PEAK_DRAWDOWN,
                actual_value=round(drawdown, 6),
                threshold_value=PEAK_DRAWDOWN_THRESHOLD,
                trigger_detail={
                    "epoch_id": epoch.epoch_id,
                    "epoch_trading_pnl": round(epoch_trading_pnl, 6),
                    "peak_pnl_abs": round(self._in_mem_peak_pnl_abs, 6),
                    "denominator": round(denom, 6),
                },
            )
        return False, None

    def evaluate_snapshot(
        self,
        snapshot: AccountPnLSnapshot,
        *,
        on_trade_close: bool = False,
    ) -> bool:
        """Consume immutable main-thread AccountPnLSnapshot and evaluate Triggers 1-3.

        Returns True iff this call triggered a 0 -> 1 halt transition.
        """
        alert_info: dict[str, Any] | None = None
        transitioned = False

        with self.halt_lock:
            self._last_snapshot = snapshot

            if self._active_epoch is None:
                self._lazy_init_epoch_locked(snapshot)
                return False

            if self._is_halted:
                return False

            epoch = self._active_epoch
            if not snapshot.is_degraded:
                transitioned, alert_info = self._evaluate_mtm_triggers_locked(
                    epoch, snapshot, on_trade_close=on_trade_close
                )

            if not transitioned and not self._is_halted:
                hit_consec, losing_trades = self._check_consecutive_losses(
                    epoch, snapshot.closed_trades_since_epoch
                )
                if hit_consec:
                    transitioned, alert_info = self._latch_halt_locked(
                        halt_code=HaltCode.HALT_CONSECUTIVE_LOSS,
                        actual_value=float(len(losing_trades)),
                        threshold_value=float(CONSECUTIVE_LOSS_LIMIT),
                        trigger_detail={
                            "epoch_id": epoch.epoch_id,
                            "trades": losing_trades,
                        },
                    )

        if transitioned and alert_info is not None:
            self._after_halt_transition(alert_info)
        return transitioned

    def _compute_bucket_streaks_locked(
        self, key: tuple[str, str, str]
    ) -> tuple[int, int]:
        candle_map = self._candle_buckets.get(key)
        if not candle_map:
            return (
                self._hydrated_timeout_streaks.get(key, 0),
                self._hydrated_provider_streaks.get(key, 0),
            )
        timeout_streak = self._hydrated_timeout_streaks.get(key, 0)
        provider_streak = self._hydrated_provider_streaks.get(key, 0)
        for c_ts in sorted(candle_map):
            has_ok, has_timeout, has_provider = candle_map[c_ts]
            if has_ok:
                timeout_streak = 0
                provider_streak = 0
            else:
                if has_timeout:
                    timeout_streak += 1
                if has_provider:
                    provider_streak += 1
        return timeout_streak, provider_streak

    def _trim_buckets_locked(self, bmap: dict[int, list[bool]]) -> None:
        if len(bmap) > _MAX_TRACKED_BUCKETS:
            for old_ts in sorted(bmap)[:-_MAX_TRACKED_BUCKETS]:
                bmap.pop(old_ts, None)

    def _record_bucket_error_locked(
        self,
        *,
        key: tuple[str, str, str],
        candle_ts: int,
        error_class: ErrorClass,
        http_status: int | None,
        risk_epoch_id: int | None,
        binding_epoch: int,
    ) -> tuple[bool, dict[str, Any] | None]:
        is_timeout = error_class == ErrorClass.TIMEOUT
        is_provider_err = error_class in (
            ErrorClass.HTTP_5XX,
            ErrorClass.CONNECTION_ERROR,
        ) or (error_class == ErrorClass.HTTP_4XX and http_status in (401, 403))
        if not (is_timeout or is_provider_err):
            return False, None

        bmap = self._candle_buckets.setdefault(key, {})
        flags = bmap.setdefault(int(candle_ts), [False, False, False])
        if is_timeout:
            flags[1] = True
        if is_provider_err:
            flags[2] = True
        self._trim_buckets_locked(bmap)

        t_streak, p_streak = self._compute_bucket_streaks_locked(key)
        if is_timeout and t_streak >= BUCKET_BURST_LIMIT:
            return self._latch_halt_locked(
                halt_code=HaltCode.HALT_LLM_TIMEOUT_BURST,
                actual_value=float(t_streak),
                threshold_value=float(BUCKET_BURST_LIMIT),
                trigger_detail={
                    "role": key[0],
                    "provider_id": key[1],
                    "prompt_version_id": key[2],
                    "candle_ts": int(candle_ts),
                    "error_class": error_class.value,
                    "risk_epoch_id": risk_epoch_id,
                    "binding_epoch": binding_epoch,
                },
            )
        if is_provider_err and p_streak >= BUCKET_BURST_LIMIT:
            return self._latch_halt_locked(
                halt_code=HaltCode.HALT_LLM_PROVIDER_BURST,
                actual_value=float(p_streak),
                threshold_value=float(BUCKET_BURST_LIMIT),
                trigger_detail={
                    "role": key[0],
                    "provider_id": key[1],
                    "prompt_version_id": key[2],
                    "candle_ts": int(candle_ts),
                    "error_class": error_class.value,
                    "http_status": http_status,
                    "risk_epoch_id": risk_epoch_id,
                    "binding_epoch": binding_epoch,
                },
            )
        return False, None

    def record_llm_outcome(
        self,
        *,
        role: str,
        provider_id: str,
        prompt_version_id: str,
        candle_ts: int | None,
        error_class: ErrorClass,
        http_status: int | None,
        risk_epoch_id: int | None,
        binding_epoch: int,
        execution_status: ExecutionStatus = ExecutionStatus.COMPLETED,
    ) -> bool:
        """Record an LLM role outcome for Trigger 4 (parse & timeout/provider burst).

        Strictly scoped by (role, provider_id, prompt_version_id) and fenced by
        (risk_epoch_id, binding_epoch). Ignores local fast-fails and cancelled_early tasks.
        Returns True iff this call triggered a 0 -> 1 halt transition.
        """
        alert_info: dict[str, Any] | None = None
        transitioned = False

        with self.halt_lock:
            if (
                self._is_halted
                or execution_status != ExecutionStatus.COMPLETED
                or risk_epoch_id != self._active_epoch_id
                or int(binding_epoch) != self._binding_epoch
                or error_class in _LOCAL_FAST_FAIL_CLASSES
            ):
                return False

            key = (str(role), str(provider_id), str(prompt_version_id))

            if error_class in _OK_CLASSES:
                self._parse_streaks[key] = 0
                if candle_ts is not None:
                    bmap = self._candle_buckets.setdefault(key, {})
                    bmap.setdefault(int(candle_ts), [False, False, False])[0] = True
                    self._trim_buckets_locked(bmap)
                    self._hydrated_timeout_streaks.pop(key, None)
                    self._hydrated_provider_streaks.pop(key, None)
                return False

            if error_class in _PARSE_ERROR_CLASSES:
                streak = self._parse_streaks.get(key, 0) + 1
                self._parse_streaks[key] = streak
                if streak >= PARSE_BURST_LIMIT:
                    transitioned, alert_info = self._latch_halt_locked(
                        halt_code=HaltCode.HALT_LLM_PARSE_BURST,
                        actual_value=float(streak),
                        threshold_value=float(PARSE_BURST_LIMIT),
                        trigger_detail={
                            "role": key[0],
                            "provider_id": key[1],
                            "prompt_version_id": key[2],
                            "error_class": error_class.value,
                            "risk_epoch_id": risk_epoch_id,
                            "binding_epoch": binding_epoch,
                        },
                    )
            elif candle_ts is not None:
                transitioned, alert_info = self._record_bucket_error_locked(
                    key=key,
                    candle_ts=int(candle_ts),
                    error_class=error_class,
                    http_status=http_status,
                    risk_epoch_id=risk_epoch_id,
                    binding_epoch=binding_epoch,
                )

        if transitioned and alert_info is not None:
            self._after_halt_transition(alert_info)
        return transitioned

    def resume_with_epoch(
        self,
        audit_reason: str,
        snapshot: AccountPnLSnapshot,
        confirmed_capital: float,
    ) -> RiskEpochOut:
        """Validate manual resume preconditions and atomically start a new risk epoch."""
        reason = str(audit_reason or "").strip()
        if not reason:
            raise HaltResumeError(
                "AUDIT_REASON_REQUIRED",
                "人工恢复必须填写非空的审计原因（audit_reason）。",
                status_code=400,
            )

        if snapshot.is_degraded:
            raise HaltResumeError(
                "MARK_PRICE_DEGRADED",
                f"当前账户快照标记价降级（{snapshot.degraded_reason or 'missing mark price'}），"
                "无法构造守恒 MtM 基线，已 fail-closed 拒绝恢复。",
                status_code=409,
            )

        baseline_capital = _positive_finite(snapshot.computed_baseline_capital)
        if baseline_capital is None:
            raise HaltResumeError(
                "BASELINE_CAPITAL_INVALID",
                "服务端无法计算有效的基准资金（baseline_capital <= 0 或缺失），禁止恢复。",
                status_code=409,
            )

        confirmed = _positive_finite(confirmed_capital)
        if confirmed is None:
            raise HaltResumeError(
                "CAPITAL_STALE",
                "confirmed_capital 必须为有限正数。",
                status_code=409,
            )

        rel_diff = abs(confirmed - baseline_capital) / baseline_capital
        if rel_diff > CAPITAL_CONFIRM_TOLERANCE:
            raise HaltResumeError(
                "CAPITAL_STALE",
                f"确认资金 {confirmed:.2f} 与服务端最新计算基准资金 {baseline_capital:.2f} "
                f"偏差 {rel_diff * 100:.2f}% 超过 1% 容忍阈值，请刷新状态后重试。",
                status_code=409,
            )

        day_key = _extract_utc_day(snapshot.ts_utc)
        boundary_ids = self._collect_boundary_trade_ids(snapshot.closed_trades_since_epoch)

        with self.halt_lock:
            new_epoch = self._store.clear_halt_and_create_epoch(
                baseline_total_pnl_abs=float(snapshot.total_mtm_pnl),
                peak_pnl_abs=0.0,
                baseline_capital=baseline_capital,
                boundary_closed_trade_ids=boundary_ids,
                audit_reason=reason,
                utc_day_key=day_key,
            )
            self._is_halted = False
            self._halt_code = ""
            self._actual_value = None
            self._threshold_value = None
            self._trigger_detail = {}
            self._halted_at = None
            self._active_epoch = new_epoch
            self._active_epoch_id = new_epoch.epoch_id
            self._utc_day_key = day_key
            self._utc_day_baseline_total_pnl_abs = float(snapshot.total_mtm_pnl)
            self._in_mem_peak_pnl_abs = 0.0
            self._persisted_peak_pnl_abs = 0.0
            self._last_snapshot = snapshot
            self._parse_streaks.clear()
            self._candle_buckets.clear()
            self._hydrated_timeout_streaks.clear()
            self._hydrated_provider_streaks.clear()
            return new_epoch
