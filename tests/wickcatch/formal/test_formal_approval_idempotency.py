"""Protocol (f): Exhaustive BFS verification of multi-channel approval idempotency & budget safety.

Directly imports ``ApprovalChannel``, ``ApprovalState``, ``APPROVAL_TERMINAL``,
``APPROVAL_TRANSITIONS``, ``next_approval_state``, ``approval_reserves_budget``,
``BudgetReservation``, and ``admits_entry`` from production ``wick_catch.engine``.

Explores 100% of reachable interleavings of concurrent Approve / Reject / Expire / HaltVoid /
ExecuteOk / ExecuteFail / Restart across Web UI, Discord, Telegram, and System and verifies:
- Inv_F1 (At-most-once execution): orders_submitted <= 1 under all races and restarts.
- Inv_F2 (Single terminal winner): terminal status & winner_channel never change on replay/race.
- Inv_F3 (No post-reject/expire/void execution): REJECTED / EXPIRED / VOIDED => orders_submitted == 0.
- Inv_F4 (Token & budget conservation): token_active => EXECUTING; budget bucket conservation
  (pending -> resting on APPROVED, 0 on REJECTED/EXPIRED/FAILED/VOIDED; no double-spend or leak).
"""

from __future__ import annotations

import math
from collections import deque

import pytest

from freqtrade.wickcatch.core.engine import (
    APPROVAL_TERMINAL,
    APPROVAL_TRANSITIONS,
    ApprovalChannel,
    ApprovalState,
    BudgetReservation,
    EngineConfig,
    admits_entry,
    approval_reserves_budget,
    next_approval_state,
)


HUMAN_CHANNELS = (ApprovalChannel.WEB, ApprovalChannel.DISCORD, ApprovalChannel.TELEGRAM)


def _trace(parent: dict, state) -> str:
    steps = []
    cur = state
    while cur in parent:
        prev, action = parent[cur]
        steps.append(f"  --[{action}]--> {cur}")
        cur = prev
    steps.reverse()
    return f"init: {cur}\n" + "\n".join(steps)


def test_approval_fsm_closure_and_terminal_absorption() -> None:
    """All 7x7 pairs obey APPROVAL_TRANSITIONS; terminal states have zero outgoing edges."""
    for a in ApprovalState:
        for b in ApprovalState:
            if (a, b) in APPROVAL_TRANSITIONS:
                assert next_approval_state(a, b) is b
                assert a not in APPROVAL_TERMINAL
            else:
                with pytest.raises(ValueError):
                    next_approval_state(a, b)

    assert approval_reserves_budget(ApprovalState.PENDING) is True
    assert approval_reserves_budget(ApprovalState.EXECUTING) is True
    for term in APPROVAL_TERMINAL:
        assert approval_reserves_budget(term) is False


def test_budget_reservation_validation_fail_closed() -> None:
    for bad in (-0.01, math.nan, math.inf):
        with pytest.raises(ValueError):
            BudgetReservation(pending_notional=bad)
        with pytest.raises(ValueError):
            BudgetReservation(resting_notional=bad)
        with pytest.raises(ValueError):
            BudgetReservation(position_notional=bad)


def test_exhaustive_bfs_multichannel_approval_races_and_restart() -> None:
    """Exhaustive BFS across Web/Discord/Telegram concurrent approve/reject/expire/halt/restart."""
    cfg = EngineConfig()
    equity = 100.0
    order_size = 10.0  # fits inside E_max=100 and L_max_port*100/0.156 ~= 96.15
    assert admits_entry(equity, cfg, 0.0, 0.0, order_size)

    # State tuple:
    # (status, winner, token_active, orders_submitted, pend_u, rest_u, crashed, crash_left,
    #  exch_order_orphaned, halted_for_reconcile)
    # status is None after crash in PENDING/EXECUTING (in-memory SignalApprovalManager cleared on restart).
    init = (ApprovalState.PENDING, None, False, 0, 1, 0, False, 1, False, False)
    visited = {init}
    parent: dict = {}
    q = deque([init])
    conflict_count = 0
    seen_winners: set[ApprovalChannel] = set()

    def push(cur, nxt, action: str) -> None:
        if nxt not in visited:
            visited.add(nxt)
            parent[nxt] = (cur, action)
            q.append(nxt)

    while q:
        cur = q.popleft()
        status, winner, tok, orders, pend_u, rest_u, crashed, crash_left, orphan, halted_rec = cur

        # Inv_F1: At most one order ever submitted to exchange across all races & restarts.
        assert orders <= 1, f"Inv_F1 duplicate order:\n{_trace(parent, cur)}"

        # Budget conservation using real BudgetReservation.
        res = BudgetReservation(pend_u * order_size, rest_u * order_size, 0.0)
        assert res.total_notional <= order_size, f"Inv_F4 budget double-count:\n{_trace(parent, cur)}"
        assert res.total_tail(cfg.tail_loss) <= cfg.budget.l_max_port * equity

        if status is not None:
            # Inv_F3: rejected / expired / voided never submitted an order.
            if status in (ApprovalState.REJECTED, ApprovalState.EXPIRED, ApprovalState.VOIDED):
                assert orders == 0, f"Inv_F3 order after terminal reject/expire/void:\n{_trace(parent, cur)}"
            # Inv_F4: token strictly scoped to EXECUTING; budget bucket matches approval_reserves_budget.
            if tok:
                assert status is ApprovalState.EXECUTING, f"Inv_F4 leaked token:\n{_trace(parent, cur)}"
            if approval_reserves_budget(status):
                assert pend_u == 1 and rest_u == 0, f"Inv_F4 missing pending reservation:\n{_trace(parent, cur)}"
            elif status is ApprovalState.APPROVED:
                assert pend_u == 0 and rest_u == 1 and orders == 1 and not tok
            else:
                assert pend_u == 0 and rest_u == 0 and not tok
            if winner is not None:
                seen_winners.add(winner)

        if crashed:
            # After crash: any exchange order submitted during EXECUTING is reconciled to HALTED
            # (or pending cleared with 0 orders). Late clicks from any channel see 404/conflict, no order.
            if orphan and not halted_rec:
                push(cur, (None, None, False, orders, 0, 1, True, crash_left, False, True), "startup_reconcile_halt")
            continue

        assert status is not None

        # 1. Human channels concurrently click Approve or Reject (serialized by SignalApprovalManager RLock).
        for ch in HUMAN_CHANNELS:
            if status is ApprovalState.PENDING:
                nxt = next_approval_state(status, ApprovalState.EXECUTING)
                push(cur, (nxt, ch, True, orders, 1, 0, False, crash_left, False, False), f"approve_{ch.value}")
                nxt_r = next_approval_state(status, ApprovalState.REJECTED)
                push(cur, (nxt_r, ch, False, orders, 0, 0, False, crash_left, False, False), f"reject_{ch.value}")
            else:
                # Inv_F2: concurrent/late request on EXECUTING or TERMINAL MUST be a conflict no-op.
                conflict_count += 1
                with pytest.raises(ValueError):
                    next_approval_state(status, ApprovalState.EXECUTING)
                if status in APPROVAL_TERMINAL:
                    with pytest.raises(ValueError):
                        next_approval_state(status, ApprovalState.REJECTED)
                assert cur in visited

        # 2. System TTL expiration or HALT voiding (only from PENDING).
        if status is ApprovalState.PENDING:
            push(cur, (next_approval_state(status, ApprovalState.EXPIRED), ApprovalChannel.SYSTEM, False, 0, 0, 0, False, crash_left, False, False), "expire_ttl")
            push(cur, (next_approval_state(status, ApprovalState.VOIDED), ApprovalChannel.SYSTEM, False, 0, 0, 0, False, crash_left, False, False), "halt_void")

        # 3. Execution completion (only from EXECUTING with active single-use token).
        if status is ApprovalState.EXECUTING:
            assert tok and winner in HUMAN_CHANNELS
            # Success: order accepted, token revoked, budget transfers pending -> resting atomically.
            push(cur, (next_approval_state(status, ApprovalState.APPROVED), winner, False, orders + 1, 0, 1, False, crash_left, False, False), "exec_ok")
            # Failure: order not accepted, token revoked, pending budget released.
            push(cur, (next_approval_state(status, ApprovalState.FAILED), winner, False, orders, 0, 0, False, crash_left, False, False), "exec_fail")
            # Crash mid-EXECUTING AFTER exchange accepted order, before local APPROVED recorded.
            if crash_left > 0:
                push(cur, (None, None, False, orders + 1, 0, 0, True, crash_left - 1, True, False), "crash_after_exch_submit")
                # Crash mid-EXECUTING BEFORE exchange received order.
                push(cur, (None, None, False, orders, 0, 0, True, crash_left - 1, False, False), "crash_before_exch_submit")

        # 4. Crash while PENDING (in-memory signal lost, 0 orders submitted, budget reset).
        if status is ApprovalState.PENDING and crash_left > 0:
            push(cur, (None, None, False, 0, 0, 0, True, crash_left - 1, False, False), "crash_in_pending")

    assert seen_winners == set(ApprovalChannel), f"all channels must be reachable winners, got {seen_winners}"
    assert conflict_count > 0
    assert len(visited) == 18, f"expected exact 18 reachable states (1+3*4+2+3), got {len(visited)}"
