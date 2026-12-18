"""Protocol (a): Exhaustive BFS formal verification of crash recovery and startup reconciliation.

Directly imports and executes production ``wick_catch.engine`` and ``wick_catch.fsm``
transitions. Explores 100% of reachable states under bounded crashes (including crashes
during startup reconciliation, ``RELOAD_CONFIG``, ``< minstake`` partial fills, and
exchange-side stoploss fills while ``HALTED``) and prints the shortest counterexample
trace on any invariant violation.
"""

from __future__ import annotations

import math
from collections import deque

import pytest

from freqtrade.wickcatch.core.engine import (
    BOOT_TRANSITIONS,
    Admission,
    Decide,
    EngineBootState,
    EngineConfig,
    GateReason,
    ObservedLifecycle,
    SlotObservation,
    SlotSnapshot,
    TierStats,
    make_state,
    next_boot_state,
    reconcile_slot,
    step,
)
from freqtrade.wickcatch.core.fsm import TRANSITIONS, StrategyEvent, StrategyState, next_state
from freqtrade.wickcatch.core.prob_model import BetaPosterior


CFG = EngineConfig()


def _warm_state():
    returns = {"BTC/USDT": [0.01 * math.sin(k) for k in range(CFG.returns_window)]}
    z = [abs(math.sin(k)) * 3.0 for k in range(100)]
    good = TierStats(BetaPosterior(900.0, 100.0), 0.05 * 500, 500, 0.02 * 500, 500, 600.0 * 500, 500)
    return make_state("formal-a", returns, z, [good, good, good])


def _trace(parent: dict, state) -> str:
    steps = []
    cur = state
    while cur in parent:
        prev, action = parent[cur]
        steps.append(f"  --[{action}]--> {cur}")
        cur = prev
    steps.reverse()
    return f"init: {cur}\n" + "\n".join(steps)


def _apply_events(fsm_state: StrategyState, events: tuple[StrategyEvent, ...]) -> StrategyState:
    cur = fsm_state
    for ev in events:
        cur = next_state(cur, ev)
    return cur


def test_boot_state_machine_closure_and_reconcile_gate() -> None:
    """Inv_A3: EngineBootState is closed and boot != READY blocks every new quote."""
    for a in EngineBootState:
        for b in EngineBootState:
            if (a, b) in BOOT_TRANSITIONS:
                assert next_boot_state(a, b) is b
            else:
                with pytest.raises(ValueError):
                    next_boot_state(a, b)

    warm = _warm_state()
    slot = SlotSnapshot("BTC/USDT", StrategyState.IDLE, Admission.OPEN, True, 50_000.0)
    for boot in (EngineBootState.AWAITING_STARTUP_RECONCILE, EngineBootState.SHUTTING_DOWN):
        _, decision = step(warm, Decide(10_000.0, boot, (slot,)), CFG)
        assert decision is not None
        assert len(decision.quotes) == 1
        assert decision.quotes[0].gate is GateReason.HALTED
        assert decision.quotes[0].notional == 0.0


def test_reconcile_slot_exhaustive_cartesian_and_fsm_legality() -> None:
    """Every (fsm, obs, intended_quote, closed_by_sl) yields legal FSM events and safe end states."""
    samples: dict[ObservedLifecycle, SlotObservation] = {
        ObservedLifecycle.FLAT: SlotObservation(False, False, 0.0, False),
        ObservedLifecycle.QUOTING: SlotObservation(True, True, 0.2, False),  # partial fill still open
        ObservedLifecycle.POSITION: SlotObservation(True, False, 1.0, False),
        ObservedLifecycle.EXITING: SlotObservation(True, False, 1.0, True),
    }
    checked = 0
    for fsm in StrategyState:
        for obs_kind, base_obs in samples.items():
            for intended in (False, True):
                for closed_sl in (False, True):
                    obs = SlotObservation(
                        base_obs.trade_open,
                        base_obs.entry_order_open,
                        base_obs.filled_amount,
                        base_obs.exit_order_open,
                        closed_by_stoploss=closed_sl,
                    )
                    assert obs.lifecycle() is obs_kind
                    events = reconcile_slot(fsm, obs, intended_quote=intended)
                    end = fsm
                    for ev in events:
                        assert (end, ev) in TRANSITIONS, f"illegal {(fsm, obs_kind, ev)}"
                        end = next_state(end, ev)
                    checked += 1

                    # Inv_A4: HALTED is strictly hands-off in reconcile_slot.
                    if fsm is StrategyState.HALTED:
                        assert events == () and end is StrategyState.HALTED
                        continue

                    # Inv_A1 / Inv_A2: No orphaned or phantom positions.
                    if obs_kind is ObservedLifecycle.QUOTING:
                        assert end in (StrategyState.QUOTING, StrategyState.HALTED)
                    elif obs_kind is ObservedLifecycle.POSITION:
                        assert end in (
                            StrategyState.IN_POSITION,
                            StrategyState.TRAILING,
                            StrategyState.EXITING,
                            StrategyState.HALTED,
                        )
                    elif obs_kind is ObservedLifecycle.EXITING:
                        assert end in (StrategyState.EXITING, StrategyState.HALTED)
                    elif obs_kind is ObservedLifecycle.FLAT:
                        assert end in (StrategyState.IDLE, StrategyState.COOLDOWN, StrategyState.HALTED)

                    # Unexpected order or unexpected position must fail-closed to HALTED.
                    if fsm is StrategyState.IDLE and obs_kind is ObservedLifecycle.QUOTING and not intended:
                        assert end is StrategyState.HALTED
                    if fsm in (StrategyState.IDLE, StrategyState.COOLDOWN) and obs_kind in (
                        ObservedLifecycle.POSITION,
                        ObservedLifecycle.EXITING,
                    ):
                        assert end is StrategyState.HALTED
    assert checked == len(StrategyState) * len(ObservedLifecycle) * 4


def _make_obs(exch_order: str, exch_pos: int, exit_open: int, closed_sl: bool) -> SlotObservation:
    if exch_order == "OPEN":
        return SlotObservation(True, True, 0.0, False, False)
    if exch_order in ("PARTIAL_LT_MIN", "PARTIAL_GE_MIN"):
        return SlotObservation(True, True, 0.25 if exch_order == "PARTIAL_LT_MIN" else 0.75, False, False)
    if exch_pos == 1:
        return SlotObservation(True, False, 1.0, bool(exit_open), False)
    return SlotObservation(False, False, 0.0, False, closed_sl)


def test_exhaustive_bfs_crash_recovery_and_reload_config() -> None:
    """Exhaustive BFS across crash/restart, RELOAD_CONFIG, partial fills and HALTED exits."""
    # State tuple:
    # (boot, fsm, exch_order, exch_pos, exit_open, intended, closed_sl, stale_snap, crashes_left, reconciled, halt_fills)
    # exch_order in {"NONE", "OPEN", "PARTIAL_LT_MIN", "PARTIAL_GE_MIN"}
    init = (
        EngineBootState.AWAITING_STARTUP_RECONCILE,
        StrategyState.IDLE,
        "NONE",
        0,
        0,
        False,
        False,
        False,
        2,
        False,
        0,
    )
    visited = {init}
    parent: dict = {}
    q = deque([init])

    def push(cur, nxt, action: str) -> None:
        if nxt not in visited:
            visited.add(nxt)
            parent[nxt] = (cur, action)
            q.append(nxt)

    while q:
        cur = q.popleft()
        boot, fsm, exch_order, exch_pos, exit_open, intended, closed_sl, stale_snap, crashes_left, reconciled, halt_fills = cur

        # Check invariants at every reconciled steady state (when snapshot is fresh).
        if boot is EngineBootState.READY and reconciled and not stale_snap:
            if exch_order in ("OPEN", "PARTIAL_LT_MIN", "PARTIAL_GE_MIN"):
                assert fsm in (StrategyState.QUOTING, StrategyState.HALTED), (
                    f"Inv_A1 violation (open entry):\n{_trace(parent, cur)}"
                )
            elif exch_pos == 1:
                assert fsm in (
                    StrategyState.IN_POSITION,
                    StrategyState.TRAILING,
                    StrategyState.EXITING,
                    StrategyState.HALTED,
                ), f"Inv_A1 violation (orphaned position):\n{_trace(parent, cur)}"
            else:
                assert fsm in (StrategyState.IDLE, StrategyState.COOLDOWN, StrategyState.HALTED), (
                    f"Inv_A2 violation (phantom position):\n{_trace(parent, cur)}"
                )

        # Startup gate: before first bot_loop_start reconciliation, only reconcile or crash/reload may run.
        if boot is EngineBootState.AWAITING_STARTUP_RECONCILE:
            if not stale_snap:
                obs = _make_obs(exch_order, exch_pos, exit_open, closed_sl)
                new_fsm = _apply_events(fsm, reconcile_slot(fsm, obs, intended_quote=intended))
                nxt_boot = next_boot_state(boot, EngineBootState.READY)
                push(cur, (nxt_boot, new_fsm, exch_order, exch_pos, exit_open, False, False, False, crashes_left, True, halt_fills), "reconcile_first_loop")
            else:
                # Stale read-after-write: adapter stays un-reconciled or halts conservatively.
                obs_stale = SlotObservation(False, False, 0.0, False, False)
                new_fsm = _apply_events(fsm, reconcile_slot(fsm, obs_stale, intended_quote=intended))
                nxt_boot = next_boot_state(boot, EngineBootState.READY)
                push(cur, (nxt_boot, new_fsm, exch_order, exch_pos, exit_open, intended, closed_sl, True, crashes_left, False, halt_fills), "reconcile_stale_snap")
            # Crash/RELOAD_CONFIG during startup reconciliation.
            if crashes_left > 0:
                _ = next_boot_state(boot, EngineBootState.SHUTTING_DOWN)
                push(cur, (EngineBootState.AWAITING_STARTUP_RECONCILE, fsm, exch_order, exch_pos, exit_open, intended, closed_sl, False, crashes_left - 1, False, halt_fills), "crash_during_startup")
            continue

        assert boot is EngineBootState.READY

        # Periodic reconcile if snapshot became fresh (or after any exchange drift).
        if not reconciled or stale_snap:
            obs = _make_obs(exch_order, exch_pos, exit_open, closed_sl)
            new_fsm = _apply_events(fsm, reconcile_slot(fsm, obs, intended_quote=intended))
            push(cur, (boot, new_fsm, exch_order, exch_pos, exit_open, False, False, False, crashes_left, True, halt_fills), "periodic_reconcile")

        # Steady-state actions when reconciled and fresh.
        if reconciled and not stale_snap:
            # 1. Place resting entry order (only from IDLE, flat exchange).
            if fsm is StrategyState.IDLE and exch_order == "NONE" and exch_pos == 0:
                nxt_fsm = next_state(fsm, StrategyEvent.QUOTE_PLACED)
                push(cur, (boot, nxt_fsm, "OPEN", 0, 0, False, False, False, crashes_left, True, halt_fills), "place_quote")
                # Crash after exchange accepted OPEN, before WAL persisted QUOTE_PLACED (intended=True).
                if crashes_left > 0:
                    push(cur, (EngineBootState.AWAITING_STARTUP_RECONCILE, StrategyState.IDLE, "OPEN", 0, 0, True, False, False, crashes_left - 1, False, halt_fills), "crash_after_exch_place")
                    push(cur, (EngineBootState.AWAITING_STARTUP_RECONCILE, StrategyState.IDLE, "OPEN", 0, 0, True, False, True, crashes_left - 1, False, halt_fills), "crash_after_exch_place_stale")

            # 2. Partial fills while entry order is OPEN.
            if exch_order == "OPEN":
                push(cur, (boot, fsm, "PARTIAL_LT_MIN", 0, 0, intended, False, False, crashes_left, True, halt_fills), "partial_lt_min")
                push(cur, (boot, fsm, "PARTIAL_GE_MIN", 0, 0, intended, False, False, crashes_left, True, halt_fills), "partial_ge_min")
            if exch_order == "PARTIAL_LT_MIN":
                # Freqtrade L2854-2864 refuses cancel when filled < minstake: state stays unchanged (no false HALT).
                push(cur, (boot, fsm, "PARTIAL_GE_MIN", 0, 0, intended, False, False, crashes_left, True, halt_fills), "partial_grows_ge_min")

            # 3. Cancel open entry (only OPEN or PARTIAL_GE_MIN allowed by minstake guard).
            if exch_order == "OPEN" and fsm is StrategyState.QUOTING:
                push(cur, (boot, next_state(fsm, StrategyEvent.QUOTE_CANCELED), "NONE", 0, 0, False, False, False, crashes_left, True, halt_fills), "cancel_open")
            if exch_order == "PARTIAL_GE_MIN" and fsm is StrategyState.QUOTING:
                push(cur, (boot, next_state(fsm, StrategyEvent.ORDER_FILLED), "NONE", 1, 0, False, False, False, crashes_left, True, halt_fills), "cancel_remainder_ge_min")

            # 4. Full fill on exchange (and crash-before-WAL variant).
            if exch_order in ("OPEN", "PARTIAL_LT_MIN", "PARTIAL_GE_MIN"):
                if fsm is StrategyState.QUOTING:
                    push(cur, (boot, next_state(fsm, StrategyEvent.ORDER_FILLED), "NONE", 1, 0, False, False, False, crashes_left, True, halt_fills), "full_fill")
                elif fsm is StrategyState.HALTED:
                    # HALTED is hands-off: exchange fill logged, FSM remains HALTED.
                    push(cur, (boot, StrategyState.HALTED, "NONE", 1, 0, False, False, False, crashes_left, True, min(1, halt_fills + 1)), "fill_while_halted")
                if crashes_left > 0:
                    push(cur, (EngineBootState.AWAITING_STARTUP_RECONCILE, fsm, "NONE", 1, 0, False, False, False, crashes_left - 1, False, halt_fills), "crash_after_fill")

            # 5. External manual order / position injection (must be caught and HALTED).
            if exch_order == "NONE" and exch_pos == 0 and fsm in (StrategyState.IDLE, StrategyState.COOLDOWN):
                push(cur, (boot, fsm, "OPEN", 0, 0, False, False, False, crashes_left, False, halt_fills), "external_manual_order")
                push(cur, (boot, fsm, "NONE", 1, 0, False, False, False, crashes_left, False, halt_fills), "external_manual_pos")

            # 6. Position lifecycle: trailing, target/time exit, exit fill, cooldown.
            if fsm is StrategyState.IN_POSITION and exch_pos == 1 and exit_open == 0:
                push(cur, (boot, next_state(fsm, StrategyEvent.TRAILING_ARMED), "NONE", 1, 0, False, False, False, crashes_left, True, halt_fills), "arm_trailing")
            if fsm in (StrategyState.IN_POSITION, StrategyState.TRAILING) and exch_pos == 1 and exit_open == 0:
                push(cur, (boot, next_state(fsm, StrategyEvent.TARGET_REACHED), "NONE", 1, 1, False, False, False, crashes_left, True, halt_fills), "submit_exit")
            if fsm is StrategyState.EXITING and exit_open == 1:
                push(cur, (boot, next_state(fsm, StrategyEvent.EXIT_FILLED), "NONE", 0, 0, False, False, False, crashes_left, True, halt_fills), "exit_filled")
            if fsm is StrategyState.COOLDOWN and exch_pos == 0 and exch_order == "NONE":
                push(cur, (boot, next_state(fsm, StrategyEvent.COOLDOWN_EXPIRED), "NONE", 0, 0, False, False, False, crashes_left, True, halt_fills), "cooldown_expired")

            # 7. Exchange-side stoploss fill (including while HALTED -> no FSM transition!).
            if exch_pos == 1:
                if fsm in (StrategyState.IN_POSITION, StrategyState.TRAILING):
                    ev_seq = reconcile_slot(fsm, SlotObservation(False, False, 0.0, False, True), False)
                    push(cur, (boot, _apply_events(fsm, ev_seq), "NONE", 0, 0, False, False, False, crashes_left, True, halt_fills), "exch_sl_fill")
                elif fsm is StrategyState.HALTED:
                    push(cur, (boot, StrategyState.HALTED, "NONE", 0, 0, False, True, False, crashes_left, True, min(1, halt_fills + 1)), "exch_sl_fill_while_halted")

            # 8. Halt and guarded MANUAL_RESET (only when exchange is flat!).
            if fsm is not StrategyState.HALTED:
                push(cur, (boot, next_state(fsm, StrategyEvent.HALT_TRIGGERED), exch_order, exch_pos, exit_open, intended, closed_sl, False, crashes_left, True, halt_fills), "halt")
            elif exch_pos == 0 and exch_order == "NONE" and exit_open == 0:
                push(cur, (boot, next_state(fsm, StrategyEvent.MANUAL_RESET), "NONE", 0, 0, False, False, False, crashes_left, True, halt_fills), "manual_reset_flat")

        # 9. RELOAD_CONFIG clean shutdown + restart from READY.
        if crashes_left > 0:
            _ = next_boot_state(boot, EngineBootState.SHUTTING_DOWN)
            push(cur, (EngineBootState.AWAITING_STARTUP_RECONCILE, fsm, exch_order, exch_pos, exit_open, intended, closed_sl, False, crashes_left - 1, False, halt_fills), "reload_config")

    assert any(s[2] == "PARTIAL_LT_MIN" for s in visited), "must explore < minstake partial fill"
    assert any(s[10] > 0 for s in visited), "must explore exchange fill while HALTED"
    assert any(s[1] is StrategyState.HALTED and s[3] == 0 and s[2] == "NONE" for s in visited), "must explore HALTED flat reset path"
    assert len(visited) >= 200, f"expected rich state space, got {len(visited)}"
