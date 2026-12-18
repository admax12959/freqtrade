"""Freqtrade ``IStrategy`` adapter for the pure-stdlib ``wick_catch`` engine (T1 main loop).

Key safety contracts (aligned with ``docs/designs/freqtrade-wick-catch-ui-plan.md``):
1. ``EngineBootState`` starts in ``AWAITING_STARTUP_RECONCILE``. ``bot_start()``
   never performs exchange reconciliation (``startup_update_open_orders`` runs
   later at ``freqtradebot.py:1011``). First authoritative reconciliation runs
   in the first ``bot_loop_start()``.
2. ``bot_start()`` asserts ``cancel_open_orders_on_exit is False``; otherwise
   all slots halt immediately.
3. ``bot_loop_start()`` is wrapped by Freqtrade with ``supress_error=True``; we
   catch all exceptions at the top level and fail closed to ``HALTED``.
4. Mandatory manual approval for ALL entry placements (both ``dry_run`` and
   ``live``): ``populate_entry_trend`` never sets blind entry signals; instead,
   when ``Decide`` returns an ``ELIGIBLE`` quote for an unreserved slot, the
   adapter submits it to ``SignalApprovalManager`` (Web / Discord / Telegram).
   ``confirm_trade_entry`` returns ``True`` ONLY after atomically consuming a
   valid single-use ``approved:<SIG-ID>`` token AND re-verifying the global
   comonotone crash budget (``admits_entry``).
5. ``confirm_trade_exit`` explicitly returns ``True`` for strategy protective
   exits (time-stop, trailing, target, hard-stop) so ``manual_approval_required``
   never deadlocks crash exits (``freqtradebot.py:3123``).
6. ``adjust_entry_price`` never returns a new price (``mode="replace"`` skips
   ``confirm_trade_entry`` and reuses stale stake).
7. D2 conservative: ``check_entry_timeout`` and ``check_exit_timeout`` return
   ``False`` by default; existing open orders are NEVER silently cancelled.
   On ``INPUT_STALE`` / ``DRAINING`` / ``HALTED``, the adapter stops new quotes
   and dispatches a ``kind="cancel"`` confirmation request via
   ``SignalApprovalManager`` (Web / Discord / Telegram).
"""

from __future__ import annotations

import json
import logging
import math
import subprocess
import threading
import time
from collections import deque
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from pandas import DataFrame

from freqtrade.enums import RPCMessageType
from freqtrade.exchange import timeframe_to_msecs
from freqtrade.persistence import Trade
from freqtrade.strategy import IStrategy
from freqtrade.wickcatch import mode_code
from freqtrade.wickcatch.approval_bridge import ApprovalBridge
from freqtrade.wickcatch.core.engine import (
    Admission,
    BudgetReservation,
    Decide,
    Decision,
    EngineBootState,
    EngineConfig,
    EngineState,
    ExecutionPolicy,
    GateReason,
    QuotePlan,
    SlotObservation,
    SlotSnapshot,
    WickActivityLevel,
    WindowClosed,
    admits_entry,
    classify_live_wick_activity,
    initial_state,
    next_boot_state,
    parse_execution_policy,
    reconcile_slot,
    step,
    theoretical_ladder,
)
from freqtrade.wickcatch.core.fsm import StrategyEvent, StrategyFSM, StrategyState
from freqtrade.wickcatch.core.prob_model import HARD_STOP_LOSS, trailing_stop_pnl
from freqtrade.wickcatch.core.replay import encode_event, to_jsonable
from freqtrade.wickcatch.feeds import ReadOnlyFeedHub, is_feed_stale
from freqtrade.wickcatch.history_analyst import Bar1m
from freqtrade.wickcatch.history_store import (
    VENUE_BINANCE,
    DualVenueHistoryStore,
    history_db_path,
)
from freqtrade.wickcatch.ledger import LedgerOverflowError, WickLedger, ledger_path_for_mode
from freqtrade.wickcatch.opportunity_notifier import (
    OpportunityCandidate,
    WickOpportunityNotifier,
)
from freqtrade.wickcatch.shadow_settler import (
    DEFAULT_SHADOW_HORIZON_BARS,
    ObserveShadowSettler,
)
from freqtrade.wickcatch.telemetry import TelemetryHub


logger = logging.getLogger(__name__)

DEFAULT_DT_STALE_MS = 10_000.0
DEFAULT_DT_REF_STALE_MS = 30_000.0
CHECKPOINT_EVERY_EVENTS = 500
COOLDOWN_SECS = 60.0
PROTECTIVE_EXIT_REASONS = frozenset(
    {"wick_time_stop", "wick_trailing", "wick_target", "wick_hard_stop"}
)


def _engine_git_sha() -> str:
    try:
        root = Path(__file__).resolve().parent.parent.parent
        out = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
        return out.decode().strip() or "unknown"
    except Exception:
        return "unknown"


class _SlotRuntime:
    """Mutable per-symbol runtime state (plain class avoids Python 3.13 @dataclass/sys.modules
    lookup crash when ``IResolver`` loads this module without registering ``sys.modules``).
    """

    def __init__(self, fsm_since_ms: int = 0) -> None:
        self.fsm: StrategyFSM = StrategyFSM()
        self.fsm_since_ms: int = fsm_since_ms
        self.fsm_reason: str | None = None
        self.episode_id: str | None = None
        self.intended_quote: bool = False
        self.active_tier: int | None = None
        self.active_limit_price: float | None = None
        self.active_ref_price: float | None = None
        self.entry_ts_ms: int | None = None
        self.u_peak: float = 0.0
        self.cooldown_until_ms: int = 0
        self.last_bar_ts_ms: int = 0
        self.last_spike_candle_ts_ms: int = 0
        self.last_episode_ts_ms: int | None = None
        self.last_attribution: dict[str, Any] = {
            "status": "NONE",
            "remaining_s": None,
            "r_local": None,
            "r_ref": None,
            "rho_venue": None,
            "breadth": None,
            "major_z": None,
            "regime": None,
            "reason_code": None,
        }


class WickCatchRuntime:
    """Self-contained coordinator owned by ``WickCatchStrategy`` (also testable standalone)."""

    def __init__(
        self,
        *,
        config: dict[str, Any],
        engine_cfg: EngineConfig | None = None,
        approval_manager: Any | None = None,
        rpc_manager: Any | None = None,
        ledger_path: Path | None = None,
        start_feeds: bool = False,
        run_id: str | None = None,
    ) -> None:
        self.config = config
        self.cfg = engine_cfg or EngineConfig()
        self.mode = mode_code(config)
        wick_cfg = config.get("wick_catch", {})
        self.execution_policy = parse_execution_policy(wick_cfg.get("execution_policy"))
        raw_obs_eq = float(wick_cfg.get("observe_equity", config.get("dry_run_wallet") or 10_000.0))
        if not math.isfinite(raw_obs_eq) or raw_obs_eq <= 0.0:
            raw_obs_eq = 10_000.0
        self.observe_equity = raw_obs_eq
        self.run_id = run_id or f"run-{uuid4().hex[:10]}"
        self.engine_sha = _engine_git_sha()
        self.boot_state = EngineBootState.AWAITING_STARTUP_RECONCILE
        self.halted_reason: str | None = None
        self._rpc_manager: Any | None = rpc_manager
        self._halt_alerted_reason: str | None = None
        self.opportunity_notifier = WickOpportunityNotifier(
            config=config,
            execution_policy=self.execution_policy,
            rpc_manager=rpc_manager,
        )
        self.dt_stale_ms = float(
            config.get("wick_catch", {}).get("dt_stale_ms", DEFAULT_DT_STALE_MS)
        )
        self.dt_ref_stale_ms = float(
            config.get("wick_catch", {}).get("dt_ref_stale_ms", DEFAULT_DT_REF_STALE_MS)
        )
        self.loop_interval_ms = (
            float(config.get("internals", {}).get("process_throttle_secs", 1)) * 1000.0
        )
        self.whitelist: tuple[str, ...] = tuple(
            config.get("exchange", {}).get("pair_whitelist") or ()
        )
        self._lock = threading.RLock()
        self._loop_id = 0
        self._events_since_checkpoint = 0
        self._t1_last_mono: float | None = None
        self._decision_lat_ns: deque[int] = deque(maxlen=1024)
        self._last_decision: Decision | None = None
        self._last_decision_ms: int = 0
        self._last_decision_fp: tuple[Any, ...] | None = None
        self._last_decision_event_ms: int = 0
        self._last_decision_seq: int = 0
        self._state_dirty_since_decision: bool = True
        self._last_equity: float = 0.0
        self._last_reservation = BudgetReservation()
        self._last_resting_by_sym: dict[str, float] = {}
        self._last_position_by_sym: dict[str, float] = {}
        self._last_pending_by_sym: dict[str, float] = {}
        self._recent_bars: dict[str, deque[dict[str, float | int]]] = {}

        user_data = Path(config.get("user_data_dir") or "user_data")
        db_path = ledger_path or ledger_path_for_mode(user_data, self.mode)
        self.ledger = WickLedger(db_path)
        self.history_store: DualVenueHistoryStore | None = None
        try:
            hist_path = (
                db_path.parent / "wick_history_1m.sqlite"
                if ledger_path is not None
                else history_db_path(user_data)
            )
            self.history_store = DualVenueHistoryStore(hist_path)
        except Exception:
            logger.warning("Failed to initialize DualVenueHistoryStore", exc_info=True)
        shadow_horizon = int(wick_cfg.get("shadow_horizon_bars", DEFAULT_SHADOW_HORIZON_BARS))
        self.shadow_settler = ObserveShadowSettler(
            execution_policy=self.execution_policy,
            horizon_bars=max(1, min(120, shadow_horizon)),
            start_seq=max(1, self.ledger.head_seq + 1),
        )
        self.telemetry = TelemetryHub(
            run_id=self.run_id,
            mode=self.mode,
            execution_policy=self.execution_policy.value,
            initial_head_seq=self.ledger.head_seq,
        )
        self.telemetry.set_heartbeat_provider(self.build_heartbeat)

        reader = self.ledger.reader()
        self._admissions: dict[str, Admission] = reader.load_admissions()
        ckpt = reader.load_latest_checkpoint()
        ckpt_seq = ckpt[0] if ckpt is not None else 0
        recovered: EngineState = (
            ckpt[1] if ckpt is not None else initial_state(self.run_id, self.cfg)
        )
        for _ev_seq, _kind, ev in reader.load_tail_state_events(ckpt_seq):
            recovered, _ = step(recovered, ev, self.cfg)
        self.state: EngineState = replace(recovered, run_id=self.run_id)
        now_ms = int(time.time() * 1000)
        self.slots: dict[str, _SlotRuntime] = {
            sym: _SlotRuntime(fsm_since_ms=now_ms) for sym in self.whitelist
        }
        self.ledger.record_run(
            run_id=self.run_id,
            engine_sha=self.engine_sha,
            cfg=self.cfg,
            mode=self.mode,
            started_ms=now_ms,
        )
        start_ckpt_seq = self._record_event(
            now_ms,
            None,
            "METRIC",
            {"event": "run_start", "run_id": self.run_id, "recovered_seq": ckpt_seq},
        )
        self.ledger.save_checkpoint(seq=start_ckpt_seq, run_id=self.run_id, state=self.state)

        self.feeds = ReadOnlyFeedHub(
            symbols=self.whitelist,
            on_price=self.telemetry.publish_price,
            own_exchange_id=config.get("exchange", {}).get("name"),
            ref_exchange_id=config.get("wick_catch", {}).get("ref_exchange"),
            enabled=start_feeds,
        )
        self.approval_bridge: ApprovalBridge | None = None
        if approval_manager is not None:
            self.approval_bridge = ApprovalBridge(
                approval_manager, on_event=self._on_approval_event
            )

        if config.get("cancel_open_orders_on_exit", False) is not False:
            self._halt_all("cancel_open_orders_on_exit must be false", now_ms)
        if config.get("manual_approval_required", False) is not True:
            self._halt_all("manual_approval_required must be true", now_ms)

        self.feeds.start()

    def close(self) -> None:
        with self._lock:
            if self.boot_state is not EngineBootState.SHUTTING_DOWN:
                self.boot_state = next_boot_state(self.boot_state, EngineBootState.SHUTTING_DOWN)
        if self.approval_bridge is not None:
            self.approval_bridge.detach()
        self.feeds.stop()
        try:
            self.ledger.save_checkpoint(
                seq=self.ledger.head_seq, run_id=self.run_id, state=self.state
            )
            self.ledger.flush(timeout_s=3.0)
        except Exception:
            logger.debug("Final ledger checkpoint skipped on shutdown", exc_info=True)
        if self.history_store is not None:
            try:
                self.history_store.close()
            except Exception:
                logger.debug("Error closing DualVenueHistoryStore", exc_info=True)
        self.ledger.close()

    def effective_admission(self, symbol: str) -> Admission:
        if symbol not in self.whitelist:
            return Admission.DRAINING
        return self._admissions.get(symbol, Admission.OPEN)

    def set_admission(self, symbol: str, state: Admission, *, changed_by: str) -> int:
        if symbol not in self.whitelist:
            raise ValueError(f"symbol {symbol} is not in exchange.pair_whitelist")
        now_ms = int(time.time() * 1000)
        seq = self.ledger.set_admission_sync(
            symbol=symbol, state=state, changed_by=changed_by, ts_ms=now_ms, run_id=self.run_id
        )
        with self._lock:
            self._admissions[symbol] = state
        self.telemetry.publish_event(
            seq=seq,
            ts_ms=now_ms,
            symbol=symbol,
            event_kind="ADMISSION",
            payload={"symbol": symbol, "state": state.value, "changed_by": changed_by},
        )
        return seq

    def halt_or_resume(
        self, action: str, *, note: str = "", open_positions: dict[str, float] | None = None
    ) -> int:
        now_ms = int(time.time() * 1000)
        if action == "halt":
            reason = note.strip() or "manual_halt"
            return self._halt_all(reason, now_ms)
        if action != "resume":
            raise ValueError(f"invalid halt action: {action}")
        positions = open_positions or {}
        with self._lock:
            nonzero = [sym for sym, qty in positions.items() if qty > 0.0]
            if nonzero:
                raise ValueError(f"cannot resume with open positions: {', '.join(sorted(nonzero))}")
            self.halted_reason = None
            for sym, slot in self.slots.items():
                if slot.fsm.state is StrategyState.HALTED:
                    self._apply_fsm(
                        sym, slot, StrategyEvent.MANUAL_RESET, note or "manual_reset", now_ms
                    )
        seq = self._record_event(now_ms, None, "HALT", {"action": "resume", "note": note})
        return seq

    def _halt_all(self, reason: str, now_ms: int) -> int:
        with self._lock:
            already_halted = self.halted_reason == reason and all(
                slot.fsm.state is StrategyState.HALTED for slot in self.slots.values()
            )
            if already_halted:
                return self.ledger.head_seq
            self.halted_reason = reason
            for sym, slot in self.slots.items():
                if slot.fsm.state is not StrategyState.HALTED:
                    self._apply_fsm(sym, slot, StrategyEvent.HALT_TRIGGERED, reason, now_ms)
        if self.approval_bridge is not None:
            try:
                self.approval_bridge._manager.void_pending_entries_on_halt(reason=reason)
            except Exception:
                logger.debug("void_pending_entries_on_halt skipped", exc_info=True)
        return self._record_event(now_ms, None, "HALT", {"action": "halt", "reason": reason})

    def _apply_fsm(
        self, symbol: str, slot: _SlotRuntime, event: StrategyEvent, reason: str, now_ms: int
    ) -> None:
        prev = slot.fsm.state
        nxt = slot.fsm.apply(event, reason=reason)
        slot.fsm_since_ms = now_ms
        slot.fsm_reason = reason
        if nxt is StrategyState.COOLDOWN:
            slot.cooldown_until_ms = now_ms + int(COOLDOWN_SECS * 1000)
            slot.intended_quote = False
            slot.u_peak = 0.0
        elif nxt is StrategyState.IDLE:
            slot.intended_quote = False
            slot.active_tier = None
            slot.active_limit_price = None
            slot.active_ref_price = None
            slot.entry_ts_ms = None
            slot.u_peak = 0.0
        elif nxt is StrategyState.IN_POSITION:
            slot.intended_quote = False
            slot.entry_ts_ms = slot.entry_ts_ms or now_ms
        seq = self._record_event(
            now_ms,
            symbol,
            "TRANSITION",
            {
                "episode_id": slot.episode_id,
                "prev_state": prev.value,
                "event": event.value,
                "next_state": nxt.value,
                "reason": reason,
                "prev": prev.value,
                "next": nxt.value,
            },
        )
        if event is StrategyEvent.QUOTE_PLACED:
            slot.episode_id = f"{self.run_id}:{symbol}:{seq}"
            slot.last_episode_ts_ms = now_ms

    def _record_event(self, ts_ms: int, symbol: str | None, kind: str, payload: Any) -> int:
        try:
            seq, _ = self.ledger.append_event(
                run_id=self.run_id, ts_ms=ts_ms, symbol=symbol, kind=kind, payload=payload
            )
        except LedgerOverflowError:
            logger.error("Ledger overflow; failing closed to HALTED")
            self.halted_reason = "ledger_queue_overflow"
            with self._lock:
                for slot in self.slots.values():
                    if slot.fsm.state is not StrategyState.HALTED:
                        slot.fsm.apply(StrategyEvent.HALT_TRIGGERED, reason="ledger_queue_overflow")
            return self.ledger.head_seq
        wire_payload = (
            payload
            if isinstance(payload, dict)
            else (json.loads(payload) if isinstance(payload, str) else to_jsonable(payload))
        )
        self.telemetry.publish_event(
            seq=seq,
            ts_ms=ts_ms,
            symbol=symbol,
            event_kind=kind,
            payload=wire_payload,
        )
        self._events_since_checkpoint += 1
        if self._events_since_checkpoint >= CHECKPOINT_EVERY_EVENTS:
            self._events_since_checkpoint = 0
            try:
                self.ledger.save_checkpoint(seq=seq, run_id=self.run_id, state=self.state)
            except LedgerOverflowError:
                pass
        return seq

    def _on_approval_event(self, payload: dict[str, Any]) -> None:
        self._record_event(int(payload["ts_ms"]), payload.get("symbol"), "APPROVAL", payload)

    def ingest_closed_bar(
        self,
        symbol: str,
        drawdown: float,
        window_return: float,
        bar_ts_ms: int,
        *,
        bar: Bar1m | None = None,
    ) -> None:
        settlements = []
        with self._lock:
            slot = self.slots.setdefault(symbol, _SlotRuntime(fsm_since_ms=bar_ts_ms))
            if bar_ts_ms <= slot.last_bar_ts_ms:
                return
            slot.last_bar_ts_ms = bar_ts_ms
            pre_state = self.state
            if bar is not None and self.shadow_settler.enabled:
                snap = self.feeds.snapshot
                ref_tick = snap.ref.get(symbol)
                ref_dd = ref_tick.intrabar_drawdown if ref_tick is not None else None
                _, _, breadth = self._compute_basket_breadth(snap.ref)
                sigma = pre_state.sigmas.get(symbol)
                major_z = (drawdown / sigma) if (sigma is not None and sigma > 0.0) else 0.0
                settlements = self.shadow_settler.on_closed_bar(
                    symbol=symbol,
                    bar=bar,
                    pre_state=pre_state,
                    cfg=self.cfg,
                    ref_drawdown=ref_dd,
                    basket_breadth=breadth,
                    major_drawdown_z=major_z,
                    n_symbols=max(1, len(self.whitelist)),
                )
            ev = WindowClosed(symbol, drawdown, window_return)
            self.state, _ = step(self.state, ev, self.cfg)
            self._state_dirty_since_decision = True
        self._record_event(bar_ts_ms, symbol, "BAR_CLOSED", to_jsonable(ev))
        for rec in settlements:
            with self._lock:
                next_seq = self.ledger.head_seq + 1
                batch_with_seq = replace(rec.batch, seq=next_seq)
                actual_seq = self._record_event(
                    bar_ts_ms, symbol, "LABEL", to_jsonable(batch_with_seq)
                )
                if actual_seq != batch_with_seq.seq:
                    batch_with_seq = replace(batch_with_seq, seq=actual_seq)
                self.state, _ = step(self.state, batch_with_seq, self.cfg)
                self._state_dirty_since_decision = True
            self._record_event(
                bar_ts_ms,
                symbol,
                "METRIC",
                {"kind": "shadow_settlement", **rec.to_public_dict()},
            )

    def tick(
        self,
        *,
        equity: float,
        observations: dict[str, SlotObservation],
        ref_prices: dict[str, float],
        resting_notional: dict[str, float] | None = None,
        position_notional: dict[str, float] | None = None,
        position_details: dict[str, tuple[float, float]] | None = None,
        open_order_refs: dict[str, dict[str, Any]] | None = None,
        dp_candle_age_ms: float | None = None,
        min_notional: dict[str, float] | None = None,
        now_ms: int | None = None,
        now_mono: float | None = None,
    ) -> Decision | None:
        """One T1 iteration: reconcile, decide, submit approvals, publish state."""
        t0_ns = time.perf_counter_ns()
        ts_ms = int(time.time() * 1000) if now_ms is None else now_ms
        mono = time.monotonic() if now_mono is None else now_mono
        resting = resting_notional or {}
        positions = position_notional or {}
        pos_details = position_details or {}
        orders = open_order_refs or {}
        mins = min_notional or {}
        try:
            return self._tick_inner(
                equity=equity,
                observations=observations,
                ref_prices=ref_prices,
                resting=resting,
                positions=positions,
                pos_details=pos_details,
                orders=orders,
                dp_candle_age_ms=dp_candle_age_ms,
                mins=mins,
                ts_ms=ts_ms,
                mono=mono,
                t0_ns=t0_ns,
            )
        except Exception as exc:
            logger.exception("Unhandled error in WickCatchRuntime.tick; failing closed to HALTED")
            self._halt_all(f"loop_exception:{type(exc).__name__}", ts_ms)
            return None

    def _tick_inner(  # noqa: C901
        self,
        *,
        equity: float,
        observations: dict[str, SlotObservation],
        ref_prices: dict[str, float],
        resting: dict[str, float],
        positions: dict[str, float],
        pos_details: dict[str, tuple[float, float]],
        orders: dict[str, dict[str, Any]],
        dp_candle_age_ms: float | None,
        mins: dict[str, float],
        ts_ms: int,
        mono: float,
        t0_ns: int,
    ) -> Decision | None:
        effective_equity = equity
        if (
            self.execution_policy is ExecutionPolicy.OBSERVE_ONLY
            and (not math.isfinite(effective_equity) or effective_equity <= 0.0)
        ):
            effective_equity = self.observe_equity
        if not math.isfinite(effective_equity) or effective_equity <= 0.0:
            self._halt_all("invalid_equity", ts_ms)
            return None
        equity = effective_equity

        pending_map = (
            self.approval_bridge.active_entry_reservations()
            if self.approval_bridge is not None
            else {}
        )
        snap = self.feeds.snapshot
        eff_own_age = snap.effective_own_age_ms(dp_candle_age_ms, now_mono=mono)
        own_stale = is_feed_stale(eff_own_age, self.dt_stale_ms)

        with self._lock:
            if self.boot_state is EngineBootState.SHUTTING_DOWN:
                return None
            self._t1_last_mono = mono
            self._loop_id += 1
            self._last_equity = equity
            all_symbols = tuple(dict.fromkeys((*self.whitelist, *observations.keys())))
            for sym in all_symbols:
                slot = self.slots.setdefault(sym, _SlotRuntime(fsm_since_ms=ts_ms))
                if slot.fsm.state is StrategyState.COOLDOWN and ts_ms >= slot.cooldown_until_ms:
                    self._apply_fsm(
                        sym, slot, StrategyEvent.COOLDOWN_EXPIRED, "cooldown_expired", ts_ms
                    )
                obs = observations.get(sym, SlotObservation(False, False, 0.0, False))
                for ev in reconcile_slot(slot.fsm.state, obs, slot.intended_quote):
                    self._apply_fsm(sym, slot, ev, "reconcile", ts_ms)

            if self.boot_state is EngineBootState.AWAITING_STARTUP_RECONCILE:
                self.boot_state = next_boot_state(self.boot_state, EngineBootState.READY)

            boot_for_decide = (
                EngineBootState.AWAITING_STARTUP_RECONCILE
                if self.halted_reason is not None
                else self.boot_state
            )

            slot_snaps: list[SlotSnapshot] = []
            tot_pending = tot_resting = tot_pos = 0.0
            for sym in all_symbols:
                slot = self.slots[sym]
                pend_n = pending_map.get(sym, (0.0, None))[0]
                rest_n = max(0.0, float(resting.get(sym, 0.0)))
                pos_n = max(0.0, float(positions.get(sym, 0.0)))
                tot_pending += pend_n
                tot_resting += rest_n
                tot_pos += pos_n
                ref_px = float(
                    ref_prices.get(sym) or (snap.own[sym].price if sym in snap.own else 0.0)
                )
                if ref_px <= 0.0:
                    continue
                comm_n = pend_n + rest_n + pos_n
                slot_snaps.append(
                    SlotSnapshot(
                        symbol=sym,
                        lifecycle=slot.fsm.state,
                        admission=self.effective_admission(sym),
                        input_fresh=not own_stale,
                        ref_price=ref_px,
                        committed_notional=comm_n,
                        committed_tail=comm_n * self.cfg.tail_loss,
                        min_notional=float(mins.get(sym, 0.0)),
                        pending_approval=pend_n > 0.0,
                    )
                )

            self._last_reservation = BudgetReservation(tot_pending, tot_resting, tot_pos)
            self._last_pending_by_sym = {s: pending_map[s][0] for s in pending_map}
            self._last_resting_by_sym = {s: max(0.0, float(v)) for s, v in resting.items()}
            self._last_position_by_sym = {s: max(0.0, float(v)) for s, v in positions.items()}
            decide_ev = Decide(equity=equity, boot=boot_for_decide, slots=tuple(slot_snaps))
            _, decision = step(self.state, decide_ev, self.cfg)
            if decision is None:
                raise RuntimeError("Decide event returned no Decision")
            self._last_decision = decision
            self._last_decision_ms = ts_ms
            decision_fp = (
                boot_for_decide,
                round(equity, 2),
                tuple(
                    (
                        s.symbol,
                        s.lifecycle,
                        s.admission,
                        s.input_fresh,
                        round(s.committed_notional, 2),
                        s.pending_approval,
                    )
                    for s in slot_snaps
                ),
                tuple(
                    (
                        q.symbol,
                        q.gate,
                        q.tier,
                        round(q.limit_price, 6) if q.limit_price is not None else None,
                        round(q.notional, 2),
                    )
                    for q in decision.quotes
                ),
            )
            has_eligible = any(q.gate is GateReason.ELIGIBLE for q in decision.quotes)
            should_record_decision = (
                self._last_decision_fp is None
                or self._state_dirty_since_decision
                or has_eligible
                or decision_fp != self._last_decision_fp
                or (ts_ms - self._last_decision_event_ms) >= 60_000
            )
            if should_record_decision:
                self._last_decision_fp = decision_fp
                self._last_decision_event_ms = ts_ms
                self._state_dirty_since_decision = False

        if should_record_decision:
            _, payload_json = encode_event(decide_ev, decision)
            dec_seq = self._record_event(ts_ms, None, "DECISION", payload_json)
            self._last_decision_seq = dec_seq
        else:
            dec_seq = self._last_decision_seq or self.ledger.head_seq

        quote_by_sym = {q.symbol: q for q in decision.quotes}
        tiers_by_idx = {tv.tier: tv for tv in decision.tiers}
        basket_total, basket_dropping, basket_breadth = self._compute_basket_breadth(snap.ref)
        opportunity_candidates: list[OpportunityCandidate] = []
        for sym in all_symbols:
            slot = self.slots[sym]
            q = quote_by_sym.get(sym)
            # D2 conservative: request cancel confirmation on stale/drain/halt.
            # Under OBSERVE_ONLY, zero order-mutating requests are ever dispatched.
            if (
                self.execution_policy is not ExecutionPolicy.OBSERVE_ONLY
                and sym in orders
                and (
                    own_stale
                    or self.effective_admission(sym) is Admission.DRAINING
                    or self.halted_reason
                )
                and self.approval_bridge is not None
            ):
                oref = orders[sym]
                reason = (
                    self.halted_reason
                    if self.halted_reason
                    else ("INPUT_STALE" if own_stale else "DRAINING")
                )
                self.approval_bridge.submit_cancel_confirmation(
                    symbol=sym,
                    trade_id=int(oref["trade_id"]),
                    order_id=str(oref["order_id"]),
                    price=float(oref["price"]),
                    qty=float(oref["qty"]),
                    reason=str(reason),
                    episode_id=slot.episode_id or f"{self.run_id}:{sym}:{dec_seq}",
                    run_id=self.run_id,
                )

            # Mandatory manual approval for ALL eligible entry placements.
            # Under OBSERVE_ONLY, never submit executable entry approval cards.
            if (
                self.execution_policy is not ExecutionPolicy.OBSERVE_ONLY
                and q is not None
                and q.gate is GateReason.ELIGIBLE
                and q.tier is not None
                and q.limit_price is not None
                and self.approval_bridge is not None
                and sym not in pending_map
            ):
                ep_id = f"{self.run_id}:{sym}:{dec_seq}"
                tv = tiers_by_idx.get(q.tier)
                sig, created = self.approval_bridge.submit_entry_approval(
                    symbol=sym,
                    tier=q.tier,
                    ref_price=ref_prices[sym],
                    limit_price=q.limit_price,
                    notional=q.notional,
                    hard_stop=self.cfg.hard_stop,
                    episode_id=ep_id,
                    run_id=self.run_id,
                    p_lcb=tv.p_lcb if tv else None,
                    ev_lcb=tv.ev_lcb if tv else None,
                    sigma_hat=q.sigma_hat,
                    min_notional=float(mins.get(sym, 0.0)),
                )
                if created and sig is not None:
                    slot.episode_id = ep_id
                    slot.active_tier = q.tier
                    slot.active_limit_price = q.limit_price
                    slot.active_ref_price = ref_prices[sym]
                    slot.last_episode_ts_ms = ts_ms

            wick_radar, opp_candidate = self._build_wick_radar(
                sym=sym,
                slot=slot,
                decision=decision,
                quote=q,
                own_tick=snap.own.get(sym),
                ref_tick=snap.ref.get(sym),
                fallback_price=ref_prices.get(sym),
                sigma=q.sigma_hat if q is not None else self.state.sigmas.get(sym),
                basket_total=basket_total,
                basket_dropping=basket_dropping,
                basket_breadth=basket_breadth,
                own_stale=own_stale,
                ts_ms=ts_ms,
            )
            if opp_candidate is not None:
                opportunity_candidates.append(opp_candidate)

            pos_info = pos_details.get(sym)
            if pos_info is None:
                obs_sym = observations.get(sym)
                pos_n_sym = float(positions.get(sym, 0.0))
                if obs_sym is not None and obs_sym.filled_amount > 0.0 and pos_n_sym > 0.0:
                    pos_info = (obs_sym.filled_amount, pos_n_sym / obs_sym.filled_amount)
                elif pos_n_sym > 0.0:
                    px_fallback = slot.active_limit_price or ref_prices.get(sym) or 0.0
                    if px_fallback > 0.0:
                        pos_info = (pos_n_sym / px_fallback, px_fallback)
            live_px = (
                snap.own[sym].price
                if (sym in snap.own and not own_stale)
                else ref_prices.get(sym)
            )
            self.telemetry.publish_state(
                sym,
                self._build_state_frame(
                    sym=sym,
                    slot=slot,
                    quote=q,
                    decision=decision,
                    as_of_seq=dec_seq,
                    ts_ms=ts_ms,
                    price=live_px,
                    pending_entry=pending_map.get(sym),
                    order_ref=orders.get(sym),
                    pos_info=pos_info,
                    own_stale=own_stale,
                    budget_used=(
                        pending_map.get(sym, (0.0, None))[0]
                        + float(resting.get(sym, 0.0))
                        + float(positions.get(sym, 0.0))
                    )
                    * self.cfg.tail_loss,
                    wick_radar=wick_radar,
                ),
            )

        # Non-blocking bypass dispatch: strictly off the decision critical path.
        if opportunity_candidates:
            self.opportunity_notifier.process_tick(opportunity_candidates, ts_ms=ts_ms)
        self._maybe_notify_halt()

        self._decision_lat_ns.append(time.perf_counter_ns() - t0_ns)
        return decision

    def _maybe_notify_halt(self) -> None:
        reason = self.halted_reason
        if reason is None:
            self._halt_alerted_reason = None
            return
        if reason == self._halt_alerted_reason or self._rpc_manager is None:
            return
        self._halt_alerted_reason = reason
        try:
            self._rpc_manager.send_msg(
                {
                    "type": RPCMessageType.WARNING,
                    "status": f"WickCatch 紧急熔断已激活 (原因: {reason}), 已暂停新接针挂单。",
                }
            )
        except Exception:
            logger.warning("Failed to dispatch WickCatch halt warning", exc_info=True)

    def authorize_entry_execution(
        self,
        *,
        pair: str,
        side: str,
        entry_tag: str | None,
        proposed_notional: float,
        committed_notional: float,
        committed_tail: float,
    ) -> tuple[bool, float]:
        """Fail-closed gate used by ``confirm_trade_entry`` and ``custom_stake_amount``."""
        with self._lock:
            if self.execution_policy is ExecutionPolicy.OBSERVE_ONLY:
                return False, 0.0
            if self.boot_state is not EngineBootState.READY or self.halted_reason is not None:
                return False, 0.0
            if self.approval_bridge is None:
                return False, 0.0
            sig = self.approval_bridge.signal_for_token(entry_tag)
            if sig is None or sig.kind != "entry":
                return False, 0.0
            # Exclude this signal's own reservation from committed sums before re-checking cap.
            other_n = max(0.0, committed_notional - sig.notional)
            other_t = max(0.0, committed_tail - sig.notional * self.cfg.tail_loss)
            if not admits_entry(self._last_equity, self.cfg, other_n, other_t, proposed_notional):
                return False, 0.0
            if not self.approval_bridge.verify_and_consume_entry_token(
                entry_tag, pair=pair, side=side
            ):
                return False, 0.0
            slot = self.slots.setdefault(pair, _SlotRuntime())
            slot.intended_quote = True
            slot.episode_id = sig.trace_id or slot.episode_id
            if sig.limit_price is not None:
                slot.active_limit_price = sig.limit_price
            slot.active_ref_price = sig.ref_price
            return True, proposed_notional

    def approved_limit_price(self, pair: str, entry_tag: str | None) -> float | None:
        if self.approval_bridge is not None and entry_tag and entry_tag.startswith("approved:"):
            sig = self.approval_bridge.signal_for_token(entry_tag)
            if sig is not None and sig.limit_price is not None:
                return sig.limit_price
        slot = self.slots.get(pair)
        return slot.active_limit_price if slot is not None else None

    def _protection_levels(
        self, slot: _SlotRuntime, entry_price: float, now_ms: int
    ) -> tuple[float, float | None, float | None, float, float]:
        """Single source for exit & telemetry: (hard_px, trail_px, target_px, p_adv, stop_th)."""
        hard_stop_px = entry_price * (1.0 - self.cfg.hard_stop)
        stop_pnl = trailing_stop_pnl(slot.u_peak, self.cfg.trail_tiers)
        trail_px = entry_price * (1.0 + stop_pnl) if stop_pnl is not None else None
        tier = slot.active_tier if slot.active_tier is not None else len(self.state.tiers) - 1
        model = self.state.tiers[tier].exit_model()
        elapsed_s = max(0.0, (now_ms - (slot.entry_ts_ms or now_ms)) / 1000.0)
        p_adv = model.p_adverse(elapsed_s)
        ref_px = slot.active_ref_price or entry_price
        target_px = (
            entry_price + model.target_ratio(elapsed_s) * (ref_px - entry_price)
            if ref_px > entry_price
            else None
        )
        return hard_stop_px, trail_px, target_px, p_adv, model.p_adverse_stop

    def evaluate_exit(
        self, *, pair: str, entry_price: float, current_price: float, now_ms: int
    ) -> str | None:
        """Return one of ``PROTECTIVE_EXIT_REASONS`` or None."""
        with self._lock:
            slot = self.slots.get(pair)
            if slot is None or slot.fsm.state is StrategyState.HALTED:
                return None
            if entry_price <= 0.0 or current_price <= 0.0:
                return None
            u_pnl = (current_price - entry_price) / entry_price
            if u_pnl <= -self.cfg.hard_stop:
                return "wick_hard_stop"
            slot.u_peak = max(slot.u_peak, u_pnl)
            stop_pnl = trailing_stop_pnl(slot.u_peak, self.cfg.trail_tiers)
            if stop_pnl is not None and slot.fsm.state is StrategyState.IN_POSITION:
                self._apply_fsm(pair, slot, StrategyEvent.TRAILING_ARMED, "trailing_armed", now_ms)
            if stop_pnl is not None and u_pnl <= stop_pnl:
                return "wick_trailing"
            tier = slot.active_tier if slot.active_tier is not None else len(self.state.tiers) - 1
            model = self.state.tiers[tier].exit_model()
            elapsed_s = max(0.0, (now_ms - (slot.entry_ts_ms or now_ms)) / 1000.0)
            if model.time_stop(elapsed_s):
                return "wick_time_stop"
            ref_px = slot.active_ref_price or entry_price
            if ref_px > entry_price:
                target_px = entry_price + model.target_ratio(elapsed_s) * (ref_px - entry_price)
                if current_price >= target_px:
                    return "wick_target"
            return None

    def update_recent_bars(self, symbol: str, bars: list[dict[str, float | int]]) -> None:
        """Store up to 1440 recent 1m OHLCV bars per symbol and persist to history store."""
        with self._lock:
            self._recent_bars[symbol] = deque(bars[-1440:], maxlen=1440)
        if self.history_store is not None and bars:
            try:
                self.history_store.upsert_bars(VENUE_BINANCE, symbol, bars)
            except Exception:
                logger.debug("Failed persisting initial Binance 1m bars for %s", symbol)

    def append_recent_bars(self, symbol: str, new_bars: list[dict[str, float | int]]) -> None:
        """O(k) incremental append of newly closed 1m bars into rolling buffer + history store."""
        if not new_bars:
            return
        with self._lock:
            buf = self._recent_bars.get(symbol)
            if buf is None:
                self._recent_bars[symbol] = deque(new_bars[-1440:], maxlen=1440)
            else:
                last_ts = int(buf[-1]["ts_ms"]) if buf else 0
                for bar in new_bars:
                    ts = int(bar["ts_ms"])
                    if ts > last_ts:
                        buf.append(bar)
                        last_ts = ts
        if self.history_store is not None:
            try:
                self.history_store.upsert_bars(VENUE_BINANCE, symbol, new_bars)
            except Exception:
                logger.debug("Failed appending Binance 1m bars for %s", symbol)

    def get_recent_bars(self) -> dict[str, list[dict[str, float | int]]]:
        with self._lock:
            return {sym: list(rows) for sym, rows in self._recent_bars.items()}

    def recent_bar_watermarks(self) -> tuple[tuple[str, int, int], ...]:
        """Lightweight (symbol, count, latest_ts_ms) tuple for O(1) history scan cache keys."""
        with self._lock:
            return tuple(
                (sym, len(rows), int(rows[-1]["ts_ms"]) if rows else 0)
                for sym, rows in sorted(self._recent_bars.items())
            )

    def record_llm_analysis(self, record: dict[str, Any]) -> int:
        """Persist a completed post-hoc LLM analysis record in the ledger."""
        return self._record_event(
            int(record.get("ts_ms") or time.time() * 1000),
            None,
            "METRIC",
            {"kind": "wick_llm_review", **record},
        )

    def build_heartbeat(self) -> dict[str, Any]:
        mono = time.monotonic()
        snap = self.feeds.snapshot
        own_age = snap.own_age_ms(mono)
        ref_age = snap.ref_age_ms(mono)
        basket_coins = [
            {
                "symbol": sym.split("/")[0],
                "pair": sym,
                "price": tick.price,
                "dd": tick.intrabar_drawdown,
                "change_1m": (
                    (tick.price - tick.candle_open) / tick.candle_open
                    if (tick.candle_open is not None and tick.candle_open > 0.0)
                    else 0.0
                ),
                "dropping": bool(
                    tick.intrabar_drawdown >= 0.002
                    or (
                        tick.candle_open is not None
                        and tick.candle_open > 0.0
                        and tick.price < tick.candle_open * 0.999
                    )
                ),
            }
            for sym, tick in sorted(snap.ref.items())
        ]
        with self._lock:
            lag = (
                None
                if self._t1_last_mono is None
                else max(0.0, (mono - self._t1_last_mono) * 1000.0)
            )
            boot = self.boot_state.value
            halted = self.halted_reason
            res = self._last_reservation
            limit = self._last_equity * self.cfg.budget.l_max_port
        return {
            "kind": "hb",
            "ts_ms": int(time.time() * 1000),
            "head_seq": self.ledger.head_seq,
            "mode": self.mode,
            "execution_policy": self.execution_policy.value,
            "boot_state": boot,
            "halted_reason": halted,
            "feed": {
                "own_age_ms": own_age,
                "ref_age_ms": ref_age,
                "loop_lag_ms": lag,
                "own_stale": is_feed_stale(own_age, self.dt_stale_ms),
                "ref_stale": is_feed_stale(ref_age, self.dt_ref_stale_ms),
            },
            "portfolio_budget": {
                "limit": limit,
                "pending_approval": res.pending_notional * self.cfg.tail_loss,
                "resting": res.resting_notional * self.cfg.tail_loss,
                "position": res.position_notional * self.cfg.tail_loss,
            },
            "basket_coins": basket_coins,
        }

    def build_status(
        self,
        *,
        position_qty: dict[str, float] | None = None,
        open_counts: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        pqty = position_qty or {}
        ocnt = open_counts or {}
        with self._lock:
            rows = []
            for sym, slot in self.slots.items():
                pos_n = self._last_position_by_sym.get(
                    sym, float(pqty.get(sym, 0.0) * (slot.active_limit_price or 0.0))
                )
                pend_n = self._last_pending_by_sym.get(sym, 0.0)
                rest_n = self._last_resting_by_sym.get(sym, 0.0)
                rows.append(
                    {
                        "symbol": sym,
                        "admission": self._admissions.get(sym, Admission.OPEN).value,
                        "effective_admission": self.effective_admission(sym).value,
                        "fsm_state": slot.fsm.state.value,
                        "position_qty": float(pqty.get(sym, 0.0)),
                        "open_order_count": int(ocnt.get(sym, 0)),
                        "budget_used": float((pend_n + rest_n + pos_n) * self.cfg.tail_loss),
                        "last_episode_ts_ms": slot.last_episode_ts_ms,
                    }
                )
            return {
                "mode": self.mode,
                "execution_policy": self.execution_policy.value,
                "run_id": self.run_id,
                "boot_state": self.boot_state.value,
                "head_seq": self.ledger.head_seq,
                "halted_reason": self.halted_reason,
                "manual_approval_required": True,
                "opportunity_notifier": self.opportunity_notifier.snapshot_stats(),
                "shadow_settler": self.shadow_settler.snapshot_summary(self.state, self.cfg),
                "symbols": rows,
            }

    def latency_summary_us(self) -> dict[str, float]:
        samples = sorted(self._decision_lat_ns)
        if not samples:
            return {"count": 0.0, "p50_us": 0.0, "p99_us": 0.0, "max_us": 0.0}
        n = len(samples)
        return {
            "count": float(n),
            "p50_us": samples[int(0.50 * (n - 1))] / 1000.0,
            "p99_us": samples[int(0.99 * (n - 1))] / 1000.0,
            "max_us": samples[-1] / 1000.0,
        }

    @staticmethod
    def _compute_basket_breadth(
        ref_ticks: Any,
    ) -> tuple[int, int, float | None]:
        """Compute live 15-coin reference basket drop breadth in O(|basket|)."""
        total = len(ref_ticks)
        if total == 0:
            return 0, 0, None
        dropping = 0
        for tick in ref_ticks.values():
            op = tick.candle_open
            is_down = op is not None and op > 0.0 and tick.price < op * 0.999
            if tick.intrabar_drawdown >= 0.002 or is_down:
                dropping += 1
        return total, dropping, float(dropping / total)

    def _build_wick_radar(
        self,
        *,
        sym: str,
        slot: _SlotRuntime,
        decision: Decision,
        quote: QuotePlan | None,
        own_tick: Any | None,
        ref_tick: Any | None,
        fallback_price: float | None,
        sigma: float | None,
        basket_total: int,
        basket_dropping: int,
        basket_breadth: float | None,
        own_stale: bool,
        ts_ms: int,
    ) -> tuple[dict[str, Any], OpportunityCandidate | None]:
        own_px = own_tick.price if own_tick is not None else fallback_price
        own_open = own_tick.candle_open if own_tick is not None else None
        own_high = own_tick.candle_high if own_tick is not None else None
        own_low = own_tick.candle_low if own_tick is not None else None
        own_dd = own_tick.intrabar_drawdown if own_tick is not None else 0.0
        own_reb = own_tick.intrabar_rebound_ratio if own_tick is not None else 0.0
        own_z = (own_dd / sigma) if (sigma is not None and sigma > 0.0) else 0.0

        ref_px = ref_tick.price if ref_tick is not None else None
        ref_dd = ref_tick.intrabar_drawdown if ref_tick is not None else None
        spread_bps = (
            ((own_px - ref_px) / ref_px) * 10000.0
            if (own_px is not None and ref_px is not None and ref_px > 0.0)
            else None
        )
        rho_live = (
            (ref_dd / own_dd)
            if (ref_dd is not None and own_dd >= 1e-6)
            else None
        )
        activity = classify_live_wick_activity(
            own_wick_dd=own_dd,
            own_wick_z=own_z,
            rho_venue=rho_live,
            basket_breadth=basket_breadth,
        )
        candle_key = (
            own_tick.candle_ts_ms
            if (own_tick is not None and own_tick.candle_ts_ms is not None)
            else (ts_ms // 60_000) * 60_000
        )
        is_new_spike = False
        if (
            activity
            in (
                WickActivityLevel.ISOLATED_PROBE,
                WickActivityLevel.CROSS_VENUE_SPIKE,
                WickActivityLevel.MARKET_PANIC_SPIKE,
            )
            and candle_key > slot.last_spike_candle_ts_ms
        ):
            slot.last_spike_candle_ts_ms = candle_key
            is_new_spike = True
            self._record_event(
                ts_ms,
                sym,
                "REF_SNAPSHOT",
                {
                    "kind": "live_wick_spike",
                    "activity": activity.value,
                    "own_price": own_px,
                    "ref_price": ref_px,
                    "own_wick_dd": own_dd,
                    "ref_wick_dd": ref_dd,
                    "own_wick_z": own_z,
                    "own_rebound_ratio": own_reb,
                    "rho_venue": rho_live,
                    "basket_total": basket_total,
                    "basket_dropping": basket_dropping,
                    "basket_breadth": basket_breadth,
                    "candle_ts_ms": candle_key,
                },
            )

        ladder = (
            list(
                theoretical_ladder(
                    self.state,
                    self.cfg,
                    sym,
                    own_px,
                    decision.tiers,
                )
            )
            if (own_px is not None and own_px > 0.0)
            else []
        )
        posterior_obs = round(
            sum(
                max(0.0, (t.posterior.alpha + t.posterior.beta) - 6.0)
                for t in self.state.tiers
            )
        )
        effective_gate = quote.gate if quote is not None else GateReason.COLD_START
        if slot.fsm.state is StrategyState.HALTED:
            effective_gate = GateReason.HALTED
        elif own_stale and effective_gate is GateReason.ELIGIBLE:
            effective_gate = GateReason.INPUT_STALE
        suggested_limit = (
            quote.limit_price
            if (quote is not None and quote.limit_price is not None)
            else (float(ladder[0]["limit_price"]) if ladder else None)
        )
        candidate: OpportunityCandidate | None = None
        if is_new_spike or effective_gate is GateReason.ELIGIBLE:
            candidate = OpportunityCandidate(
                symbol=sym,
                activity=activity,
                candle_ts_ms=int(candle_key),
                own_price=own_px,
                ref_price=ref_px,
                own_wick_dd=float(own_dd),
                ref_wick_dd=ref_dd,
                own_wick_z=float(own_z),
                rho_venue=rho_live,
                basket_dropping=basket_dropping,
                basket_total=basket_total,
                basket_breadth=basket_breadth,
                gate_reason=effective_gate,
                suggested_limit_price=suggested_limit,
                tier=quote.tier if quote is not None else (0 if ladder else None),
                is_new_spike=is_new_spike,
            )
        radar = {
            "own_price": own_px,
            "own_candle_open": own_open,
            "own_candle_high": own_high,
            "own_candle_low": own_low,
            "own_wick_dd": float(own_dd),
            "own_rebound_ratio": float(own_reb),
            "own_wick_z": float(own_z),
            "ref_price": ref_px,
            "ref_wick_dd": ref_dd,
            "venue_spread_bps": spread_bps,
            "rho_venue_live": rho_live,
            "basket_total": basket_total,
            "basket_dropping": basket_dropping,
            "basket_breadth": basket_breadth,
            "activity": activity.value,
            "theoretical_ladder": ladder,
            "warmup": {
                "z_count": len(self.state.z_fifo),
                "z_required": self.cfg.min_samples,
                "returns_count": len(self.state.returns.get(sym, ())),
                "returns_window": self.cfg.returns_window,
                "posterior_obs": posterior_obs,
            },
        }
        return radar, candidate

    def _build_state_frame(
        self,
        *,
        sym: str,
        slot: _SlotRuntime,
        quote: QuotePlan | None,
        decision: Decision,
        as_of_seq: int,
        ts_ms: int,
        price: float | None,
        pending_entry: tuple[float, Any] | None,
        order_ref: dict[str, Any] | None,
        pos_info: tuple[float, float] | None,
        own_stale: bool,
        budget_used: float,
        wick_radar: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        gate = quote.gate if quote is not None else GateReason.ELIGIBLE
        if slot.fsm.state is StrategyState.HALTED:
            gate = GateReason.HALTED
        elif own_stale and gate is GateReason.ELIGIBLE:
            gate = GateReason.INPUT_STALE
        best_tv = (
            decision.tiers[quote.tier]
            if (quote and quote.tier is not None)
            else (decision.tiers[-1] if decision.tiers else None)
        )
        p_lcb = best_tv.p_lcb if best_tv else None
        ev_bps = best_tv.ev_lcb * 10000.0 if (best_tv and best_tv.ev_lcb is not None) else None
        checks = [
            {
                "code": "INPUT_FRESH",
                "value": 0.0 if own_stale else 1.0,
                "threshold": 1.0,
                "pass": not own_stale,
            },
            {
                "code": "P_LCB",
                "value": p_lcb,
                "threshold": 0.0,
                "pass": p_lcb is not None and p_lcb > 0.0,
            },
            {
                "code": "EV_LCB",
                "value": ev_bps,
                "threshold": self.cfg.ev_min * 10000.0,
                "pass": ev_bps is not None and ev_bps > self.cfg.ev_min * 10000.0,
            },
            {
                "code": "BUDGET",
                "value": budget_used,
                "threshold": self._last_equity * self.cfg.budget.l_max_port,
                "pass": gate is not GateReason.BUDGET_EXHAUSTED,
            },
        ]
        wire_quote: dict[str, Any] | None = None
        if pending_entry is not None:
            notional, sig = pending_entry
            px = float(sig.limit_price or sig.ref_price)
            wire_quote = {
                "tier": slot.active_tier or 0,
                "price": px,
                "qty": notional / px if px > 0 else 0.0,
                "filled_qty": 0.0,
                "phase": "PENDING_APPROVAL",
                "approval_signal_id": str(sig.id),
            }
        elif order_ref is not None:
            filled = float(order_ref.get("filled_qty") or 0.0)
            wire_quote = {
                "tier": slot.active_tier or 0,
                "price": float(order_ref["price"]),
                "qty": float(order_ref["qty"]),
                "filled_qty": filled,
                "phase": "PARTIAL" if filled > 0.0 else "RESTING",
                "approval_signal_id": None,
            }
        wire_position: dict[str, Any] | None = None
        wire_p_adverse: dict[str, Any] | None = None
        if (
            slot.fsm.state
            in (StrategyState.IN_POSITION, StrategyState.TRAILING, StrategyState.EXITING)
            and pos_info is not None
            and pos_info[0] > 0.0
            and pos_info[1] > 0.0
        ):
            qty_pos, avg_px = pos_info
            if price is not None and price > 0.0:
                slot.u_peak = max(slot.u_peak, (price - avg_px) / avg_px)
            hard_px, trail_px, target_px, p_adv, stop_th = self._protection_levels(
                slot, avg_px, ts_ms
            )
            wire_position = {
                "qty": float(qty_pos),
                "avg_price": float(avg_px),
                "hard_stop_price": hard_px,
                "trailing_stop_price": trail_px,
                "target_price": target_px,
            }
            wire_p_adverse = {"value": p_adv, "exit_threshold": stop_th}
        return {
            "kind": "state",
            "symbol": sym,
            "as_of_seq": as_of_seq,
            "ts_ms": ts_ms,
            "decided_at_ms": self._last_decision_ms,
            "fsm_state": slot.fsm.state.value,
            "fsm_since_ms": slot.fsm_since_ms,
            "fsm_reason": slot.fsm_reason,
            "admission": self._admissions.get(sym, Admission.OPEN).value,
            "effective_admission": self.effective_admission(sym).value,
            "price": price,
            "sigma_mad": quote.sigma_hat if quote else None,
            "p_lcb": p_lcb,
            "ev_lcb_bps": ev_bps,
            "gate_reason": gate.value,
            "gate_checks": checks,
            "quote": wire_quote,
            "position": wire_position,
            "attribution": dict(slot.last_attribution),
            "p_adverse": wire_p_adverse,
            "budget_used": budget_used,
            "wick_radar": wick_radar,
        }


class WickCatchStrategy(IStrategy):
    """Freqtrade strategy shell delegating all logic to ``WickCatchRuntime``."""

    INTERFACE_VERSION = 3
    timeframe = "1m"
    process_only_new_candles = False
    can_short = False
    stoploss = -HARD_STOP_LOSS
    use_custom_stoploss = True
    minimal_roi = {"0": 100.0}
    order_types = {
        "entry": "limit",
        "exit": "limit",
        "emergency_exit": "market",
        "force_entry": "limit",
        "force_exit": "market",
        "stoploss": "market",
        "stoploss_on_exchange": True,
        "stoploss_on_exchange_interval": 60,
    }
    order_time_in_force = {"entry": "GTC", "exit": "GTC"}

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config)
        self.runtime: WickCatchRuntime | None = None
        policy = parse_execution_policy(config.get("wick_catch", {}).get("execution_policy"))
        if policy is ExecutionPolicy.OBSERVE_ONLY:
            # Hard-disable exchange-side stop-loss order management in observe-only mode.
            self.order_types = {**self.order_types, "stoploss_on_exchange": False}

    def bot_start(self, **kwargs: Any) -> None:
        from freqtrade.wickcatch.adapter_strategy import (  # noqa: PLW0406
            WickCatchRuntime as CanonicalRuntime,
        )

        mgr = self.dp.get_approval_manager() if self.dp is not None else None
        get_rpc_fn = getattr(self.dp, "get_rpc_manager", None)
        rpc_mgr = get_rpc_fn() if callable(get_rpc_fn) else None
        self.runtime = CanonicalRuntime(
            config=self.config,
            approval_manager=mgr,
            rpc_manager=rpc_mgr,
            start_feeds=bool(self.config.get("wick_catch", {}).get("enable_ro_feeds", False)),
        )

    def ft_bot_cleanup(self) -> None:
        try:
            if self.runtime is not None:
                self.runtime.close()
        finally:
            super().ft_bot_cleanup()

    def bot_loop_start(self, current_time: datetime, **kwargs: Any) -> None:
        if self.runtime is None or self.dp is None:
            return
        equity = float(self.wallets.get_total_stake_amount()) if self.wallets is not None else 0.0
        observations: dict[str, SlotObservation] = {}
        ref_prices: dict[str, float] = {}
        resting: dict[str, float] = {}
        positions: dict[str, float] = {}
        pos_details: dict[str, tuple[float, float]] = {}
        orders: dict[str, dict[str, Any]] = {}
        for trade in Trade.get_open_trades():
            open_entry = [o for o in trade.open_orders if o.ft_order_side == trade.entry_side]
            open_exit = [o for o in trade.open_orders if o.ft_order_side == trade.exit_side]
            amt = float(trade.amount or 0.0)
            open_rate = float(trade.open_rate or 0.0)
            observations[trade.pair] = SlotObservation(
                trade_open=True,
                entry_order_open=bool(open_entry),
                filled_amount=amt,
                exit_order_open=bool(open_exit),
            )
            positions[trade.pair] = amt * open_rate
            if amt > 0.0 and open_rate > 0.0:
                pos_details[trade.pair] = (amt, open_rate)
            if open_entry:
                o = open_entry[0]
                resting[trade.pair] = float(o.safe_remaining or 0.0) * float(o.safe_price or 0.0)
                orders[trade.pair] = {
                    "trade_id": trade.id,
                    "order_id": o.order_id,
                    "price": float(o.safe_price or 0.0),
                    "qty": float(o.safe_remaining or 0.0),
                    "filled_qty": float(o.safe_filled or 0.0),
                }
        candle_ages: list[float] = []
        now_ms = int(current_time.timestamp() * 1000)
        bar_ms = timeframe_to_msecs(self.timeframe)
        all_pairs = dict.fromkeys((*self.runtime.whitelist, *observations.keys()))
        for pair in all_pairs:
            df = self.dp.get_pair_dataframe(pair, self.timeframe)
            if not df.empty:
                slot = self.runtime.slots.setdefault(pair, _SlotRuntime(fsm_since_ms=now_ms))
                tail_df = (
                    df.iloc[-self.runtime.cfg.returns_window :]
                    if slot.last_bar_ts_ms == 0
                    else df.iloc[-1:]
                )
                for row_idx in range(len(tail_df)):
                    row = tail_df.iloc[row_idx]
                    row_open_ms = int(row["date"].timestamp() * 1000)
                    op = float(row["open"])
                    hi = float(row["high"])
                    lo = float(row["low"])
                    cl = float(row["close"])
                    vol = float(row["volume"]) if "volume" in row else 0.0
                    if op > 0.0:
                        bar_obj = Bar1m(
                            row_open_ms,
                            op,
                            max(hi, op, cl),
                            min(lo, op, cl),
                            cl,
                            max(0.0, vol),
                        )
                        self.runtime.ingest_closed_bar(
                            pair,
                            max(0.0, (op - lo) / op),
                            (cl - op) / op,
                            row_open_ms,
                            bar=bar_obj,
                        )
                last = df.iloc[-1]
                close = float(last["close"])
                ref_prices[pair] = close
                last_open_ms = int(last["date"].timestamp() * 1000)
                cached = self.runtime._recent_bars.get(pair)
                cached_last_ms = int(cached[-1]["ts_ms"]) if cached else 0
                if not cached or cached_last_ms < last_open_ms:
                    hist_df = df.iloc[-1440:]
                    dates_col = hist_df["date"]
                    ts_list = [int(d.timestamp() * 1000) for d in dates_col]
                    vol_list = (
                        hist_df["volume"].tolist()
                        if "volume" in hist_df.columns
                        else [0.0] * len(ts_list)
                    )
                    if not cached:
                        rows = [
                            {
                                "ts_ms": t,
                                "open": float(o),
                                "high": float(h),
                                "low": float(lo_v),
                                "close": float(cl_v),
                                "volume": float(vol),
                            }
                            for t, o, h, lo_v, cl_v, vol in zip(
                                ts_list,
                                hist_df["open"].tolist(),
                                hist_df["high"].tolist(),
                                hist_df["low"].tolist(),
                                hist_df["close"].tolist(),
                                vol_list,
                                strict=False,
                            )
                        ]
                        self.runtime.update_recent_bars(pair, rows)
                    else:
                        opens = hist_df["open"].tolist()
                        highs = hist_df["high"].tolist()
                        lows = hist_df["low"].tolist()
                        closes = hist_df["close"].tolist()
                        new_rows = [
                            {
                                "ts_ms": ts_list[idx],
                                "open": float(opens[idx]),
                                "high": float(highs[idx]),
                                "low": float(lows[idx]),
                                "close": float(closes[idx]),
                                "volume": float(vol_list[idx]),
                            }
                            for idx in range(len(ts_list))
                            if ts_list[idx] > cached_last_ms
                        ]
                        self.runtime.append_recent_bars(pair, new_rows)
                # get_pair_dataframe returns completed candles only (date = candle open);
                # next candle is due at last_open_ms + 2 * bar_ms.
                overdue_ms = max(0.0, float(now_ms - (last_open_ms + 2 * bar_ms)))
                candle_ages.append(overdue_ms)
        self.runtime.tick(
            equity=equity,
            observations=observations,
            ref_prices=ref_prices,
            resting_notional=resting,
            position_notional=positions,
            position_details=pos_details,
            open_order_refs=orders,
            dp_candle_age_ms=max(candle_ages) if candle_ages else None,
            now_ms=now_ms,
        )

    def populate_indicators(self, dataframe: DataFrame, metadata: dict[str, Any]) -> DataFrame:
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict[str, Any]) -> DataFrame:
        # Entries flow through manual approval (_rpc_force_entry + approved:<ID>).
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict[str, Any]) -> DataFrame:
        return dataframe

    def custom_entry_price(
        self,
        pair: str,
        trade: Trade | None,
        current_time: datetime,
        proposed_rate: float,
        entry_tag: str | None,
        side: str,
        **kwargs: Any,
    ) -> float:
        if self.runtime is not None:
            px = self.runtime.approved_limit_price(pair, entry_tag)
            if px is not None and px > 0.0:
                return px
        return proposed_rate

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
        **kwargs: Any,
    ) -> float:
        if self.runtime is None or self.runtime.execution_policy is ExecutionPolicy.OBSERVE_ONLY:
            return 0.0
        if not entry_tag or not entry_tag.startswith("approved:"):
            return 0.0
        if (
            self.runtime.boot_state is not EngineBootState.READY
            or self.runtime.halted_reason is not None
        ):
            return 0.0
        bridge = self.runtime.approval_bridge
        sig = bridge.signal_for_token(entry_tag) if bridge else None
        if sig is None or sig.kind != "entry":
            return 0.0
        candidate = min(float(proposed_stake), max_stake)
        res = self.runtime._last_reservation
        other_n = max(0.0, res.total_notional - sig.notional)
        other_t = max(0.0, (res.total_notional - sig.notional) * self.runtime.cfg.tail_loss)
        if not admits_entry(
            self.runtime._last_equity, self.runtime.cfg, other_n, other_t, candidate
        ):
            return 0.0
        return candidate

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
        **kwargs: Any,
    ) -> bool:
        if self.runtime is None or self.runtime.execution_policy is ExecutionPolicy.OBSERVE_ONLY:
            return False
        res = self.runtime._last_reservation
        ok, _ = self.runtime.authorize_entry_execution(
            pair=pair,
            side=side,
            entry_tag=entry_tag,
            proposed_notional=amount * rate,
            committed_notional=res.total_notional,
            committed_tail=res.total_tail(self.runtime.cfg.tail_loss),
        )
        return ok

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
        **kwargs: Any,
    ) -> bool:
        if (
            self.runtime is not None
            and self.runtime.execution_policy is ExecutionPolicy.OBSERVE_ONLY
        ):
            return False
        # Protective exits must never deadlock behind manual entry approval.
        return exit_reason in PROTECTIVE_EXIT_REASONS or exit_reason in (
            "force_exit",
            "emergency_exit",
        )

    def adjust_entry_price(
        self,
        trade: Trade,
        order: Any,
        pair: str,
        current_time: datetime,
        proposed_rate: float,
        current_order_rate: float,
        entry_tag: str | None,
        side: str,
        **kwargs: Any,
    ) -> float | None:
        # Never return a new price (mode="replace" skips confirm_trade_entry), and never
        # return None (cancels silently). Return current_order_rate to keep the order.
        return current_order_rate

    def check_entry_timeout(self, **kwargs: Any) -> bool:
        # D2 conservative: override Freqtrade unfilledtimeout; never silently cancel open orders.
        return False

    def check_exit_timeout(self, **kwargs: Any) -> bool:
        return False

    def custom_exit(
        self,
        pair: str,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        **kwargs: Any,
    ) -> str | None:
        if self.runtime is None or self.runtime.execution_policy is ExecutionPolicy.OBSERVE_ONLY:
            return None
        return self.runtime.evaluate_exit(
            pair=pair,
            entry_price=float(trade.open_rate),
            current_price=current_rate,
            now_ms=int(current_time.replace(tzinfo=UTC).timestamp() * 1000)
            if current_time.tzinfo is None
            else int(current_time.timestamp() * 1000),
        )

    def custom_stoploss(
        self,
        pair: str,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        after_fill: bool,
        **kwargs: Any,
    ) -> float:
        return -self.runtime.cfg.hard_stop if self.runtime is not None else -HARD_STOP_LOSS
