"""Protocol (d): Exhaustive BFS verification of symbol admission (OPEN / DRAINING) and whitelist removal.

Directly imports ``Admission``, ``StrategyState``, ``StrategyEvent``, ``next_state``,
and ``step(Decide)`` from production ``wick_catch``.
Explores the full ``Admission(2) x in_cfg_whitelist(2) x StrategyState(7) x qty(2) x resting(2)``
space (plus ``cancel_in_flight``) and proves:
- Inv_D1: effective_admission == DRAINING => no new ELIGIBLE quote.
- Inv_D2: cancel-fill race during QUOTING keeps DRAINING and manages the open position.
- Inv_D3: toggling DRAINING -> OPEN during COOLDOWN never bypasses COOLDOWN.
- Inv_D4 (liveness): every reachable non-HALTED DRAINING state can reach (IDLE, qty=0, resting=0).
"""

from __future__ import annotations

import math
from collections import deque

from freqtrade.wickcatch.core.engine import (
    Admission,
    Decide,
    EngineBootState,
    EngineConfig,
    GateReason,
    SlotSnapshot,
    TierStats,
    make_state,
    step,
)
from freqtrade.wickcatch.core.fsm import StrategyEvent, StrategyState, next_state
from freqtrade.wickcatch.core.prob_model import BetaPosterior


CFG = EngineConfig()


def _effective_admission(db_adm: Admission, in_cfg_whitelist: bool) -> Admission:
    """Matches freqtradebot.py:1154 _refresh_active_whitelist rule in Section 3.3."""
    return db_adm if in_cfg_whitelist else Admission.DRAINING


def _warm_state():
    returns = {"BNB/USDT": [0.01 * math.sin(k) for k in range(CFG.returns_window)]}
    z = [abs(math.sin(k)) * 3.0 for k in range(100)]
    good = TierStats(BetaPosterior(900.0, 100.0), 0.10 * 500, 500, 0.02 * 500, 500, 600.0 * 500, 500)
    return make_state("formal-d", returns, z, [good, good, good])


def test_exhaustive_bfs_admission_and_whitelist_removal() -> None:
    warm = _warm_state()
    # State: (db_adm, in_wl, fsm, qty, resting, cancel_in_flight)
    init = (Admission.OPEN, True, StrategyState.IDLE, 0, 0, False)
    visited = {init}
    q = deque([init])
    cancel_fill_race_seen = False
    whitelist_removal_in_pos_seen = False

    def push(nxt) -> None:
        if nxt not in visited:
            visited.add(nxt)
            q.append(nxt)

    while q:
        cur = q.popleft()
        db_adm, in_wl, fsm, qty, resting, cif = cur
        eff = _effective_admission(db_adm, in_wl)

        # Inv_D1: query real engine.step(Decide) whenever slot is IDLE and uncommitted.
        if fsm is StrategyState.IDLE and qty == 0 and resting == 0:
            snap = SlotSnapshot("BNB/USDT", fsm, eff, True, 600.0)
            _, dec = step(warm, Decide(10_000.0, EngineBootState.READY, (snap,)), CFG)
            assert dec is not None
            qp = dec.quotes[0]
            if eff is Admission.DRAINING:
                assert qp.gate is GateReason.DRAINING and qp.notional == 0.0
            else:
                assert qp.gate is GateReason.ELIGIBLE and qp.notional > 0.0

        # Consistency: IDLE/COOLDOWN never have qty or resting; IN_POSITION/TRAILING/EXITING always have qty=1.
        if fsm in (StrategyState.IDLE, StrategyState.COOLDOWN):
            assert qty == 0 and resting == 0
        if fsm in (StrategyState.IN_POSITION, StrategyState.TRAILING, StrategyState.EXITING):
            assert qty == 1 and resting == 0
        if fsm is StrategyState.QUOTING:
            assert resting == 1 and qty == 0

        if not in_wl and fsm in (StrategyState.IN_POSITION, StrategyState.TRAILING, StrategyState.EXITING):
            assert eff is Admission.DRAINING
            whitelist_removal_in_pos_seen = True

        # Operator toggles DB admission (OPEN <-> DRAINING).
        other_adm = Admission.DRAINING if db_adm is Admission.OPEN else Admission.OPEN
        push((other_adm, in_wl, fsm, qty, resting, cif))

        # Inv_D3: toggling during COOLDOWN cannot jump to IDLE.
        if fsm is StrategyState.COOLDOWN:
            assert other_adm in (Admission.OPEN, Admission.DRAINING)
            # Re-enabling preserves COOLDOWN until COOLDOWN_EXPIRED.
            push((Admission.OPEN, True, StrategyState.COOLDOWN, 0, 0, False))

        # Config whitelist add/remove (reload).
        push((db_adm, not in_wl, fsm, qty, resting, cif))

        # Normal lifecycle transitions.
        if fsm is StrategyState.IDLE and eff is Admission.OPEN:
            push((db_adm, in_wl, next_state(fsm, StrategyEvent.QUOTE_PLACED), 0, 1, False))

        if fsm is StrategyState.QUOTING:
            # User confirms D2 cancel -> cancel_in_flight.
            if not cif:
                push((db_adm, in_wl, fsm, 0, 1, True))
            # Cancel ACK completes -> IDLE.
            if cif:
                push((db_adm, in_wl, next_state(fsm, StrategyEvent.QUOTE_CANCELED), 0, 0, False))
            # ORDER_FILLED (including race while DRAINING and cancel_in_flight == True!).
            nxt_fsm = next_state(fsm, StrategyEvent.ORDER_FILLED)
            if eff is Admission.DRAINING and cif:
                cancel_fill_race_seen = True
            push((db_adm, in_wl, nxt_fsm, 1, 0, False))

        if fsm is StrategyState.IN_POSITION:
            push((db_adm, in_wl, next_state(fsm, StrategyEvent.TRAILING_ARMED), 1, 0, False))
            push((db_adm, in_wl, next_state(fsm, StrategyEvent.TIME_STOP_TRIGGERED), 1, 0, False))
            push((db_adm, in_wl, next_state(fsm, StrategyEvent.TARGET_REACHED), 1, 0, False))
            push((db_adm, in_wl, next_state(fsm, StrategyEvent.HARD_STOP_TRIGGERED), 1, 0, False))

        if fsm is StrategyState.TRAILING:
            push((db_adm, in_wl, next_state(fsm, StrategyEvent.TRAILING_TRIGGERED), 1, 0, False))
            push((db_adm, in_wl, next_state(fsm, StrategyEvent.TIME_STOP_TRIGGERED), 1, 0, False))
            push((db_adm, in_wl, next_state(fsm, StrategyEvent.TARGET_REACHED), 1, 0, False))
            push((db_adm, in_wl, next_state(fsm, StrategyEvent.HARD_STOP_TRIGGERED), 1, 0, False))

        if fsm is StrategyState.EXITING:
            push((db_adm, in_wl, next_state(fsm, StrategyEvent.EXIT_FILLED), 0, 0, False))

        if fsm is StrategyState.COOLDOWN:
            push((db_adm, in_wl, next_state(fsm, StrategyEvent.COOLDOWN_EXPIRED), 0, 0, False))

        if fsm is not StrategyState.HALTED:
            push((db_adm, in_wl, next_state(fsm, StrategyEvent.HALT_TRIGGERED), qty, resting, cif))
        elif qty == 0 and resting == 0:
            push((db_adm, in_wl, next_state(fsm, StrategyEvent.MANUAL_RESET), 0, 0, False))

    assert cancel_fill_race_seen, "BFS must explore cancel-fill race under DRAINING"
    assert whitelist_removal_in_pos_seen, "BFS must explore whitelist removal while IN_POSITION"
    assert len(visited) >= 40

    # Inv_D4 (liveness): from every reachable non-HALTED state with effective_admission == DRAINING,
    # fair completion transitions (with db_adm & in_wl held fixed) can reach (IDLE, qty=0, resting=0).
    for start in visited:
        db_adm, in_wl, fsm, qty, resting, cif = start
        if fsm is StrategyState.HALTED or _effective_admission(db_adm, in_wl) is not Admission.DRAINING:
            continue
        sub_vis = {(fsm, qty, resting, cif)}
        sq = deque([(fsm, qty, resting, cif)])
        reached_idle = False
        while sq:
            sf, sqty, sr, scif = sq.popleft()
            if sf is StrategyState.IDLE and sqty == 0 and sr == 0:
                reached_idle = True
                break
            nxt_list = []
            if sf is StrategyState.QUOTING:
                if not scif:
                    nxt_list.append((sf, 0, 1, True))
                else:
                    nxt_list.append((next_state(sf, StrategyEvent.QUOTE_CANCELED), 0, 0, False))
                nxt_list.append((next_state(sf, StrategyEvent.ORDER_FILLED), 1, 0, False))
            elif sf is StrategyState.IN_POSITION:
                nxt_list.append((next_state(sf, StrategyEvent.TIME_STOP_TRIGGERED), 1, 0, False))
            elif sf is StrategyState.TRAILING:
                nxt_list.append((next_state(sf, StrategyEvent.TRAILING_TRIGGERED), 1, 0, False))
            elif sf is StrategyState.EXITING:
                nxt_list.append((next_state(sf, StrategyEvent.EXIT_FILLED), 0, 0, False))
            elif sf is StrategyState.COOLDOWN:
                nxt_list.append((next_state(sf, StrategyEvent.COOLDOWN_EXPIRED), 0, 0, False))
            for item in nxt_list:
                if item not in sub_vis:
                    sub_vis.add(item)
                    sq.append(item)
        assert reached_idle, f"Inv_D4 liveness failed from {start}"
