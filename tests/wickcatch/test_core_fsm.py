from collections import deque

import pytest
from hypothesis import given
from hypothesis import strategies as st

from freqtrade.wickcatch.core.fsm import (
    TRANSITIONS,
    InvalidTransitionError,
    StrategyEvent,
    StrategyFSM,
    StrategyState,
    next_state,
)


S, E = StrategyState, StrategyEvent


def _reachable(start: StrategyState, banned: frozenset[StrategyState] = frozenset()) -> set[StrategyState]:
    seen, todo = {start}, deque([start])
    while todo:
        s = todo.popleft()
        for (src, _), dst in TRANSITIONS.items():
            if src is s and dst not in seen and dst not in banned:
                seen.add(dst)
                todo.append(dst)
    return seen


def test_table_shape():
    assert len(S) == 7 and len(E) == 12 and len(TRANSITIONS) == 20


@pytest.mark.parametrize("state", list(S))
@pytest.mark.parametrize("event", list(E))
def test_cartesian_totality(state, event):
    if (state, event) in TRANSITIONS:
        assert next_state(state, event) is TRANSITIONS[(state, event)]
    else:
        with pytest.raises(InvalidTransitionError):
            next_state(state, event)


@given(st.lists(st.sampled_from(list(E)), max_size=60))
def test_illegal_transitions_are_atomic(events):
    fsm = StrategyFSM()
    for ev in events:
        before_state, before_history = fsm.state, fsm.history
        if (before_state, ev) in TRANSITIONS:
            after = fsm.apply(ev, reason="r")
            assert after is TRANSITIONS[(before_state, ev)] is fsm.state
            assert fsm.history[:-1] == before_history
            assert fsm.history[-1].prev_state is before_state and fsm.history[-1].event is ev
        else:
            with pytest.raises(InvalidTransitionError):
                fsm.apply(ev)
            assert fsm.state is before_state and fsm.history is before_history


@given(st.lists(st.sampled_from(list(E)), max_size=60))
def test_history_replays_to_current_state(events):
    fsm = StrategyFSM()
    for ev in events:
        if (fsm.state, ev) in TRANSITIONS:
            fsm.apply(ev)
    state = S.IDLE
    for rec in fsm.history:
        assert rec.prev_state is state
        state = next_state(state, rec.event)
        assert rec.next_state is state
    assert state is fsm.state


def test_halted_latch():
    for s in S:
        if s is S.HALTED:
            continue
        assert next_state(s, E.HALT_TRIGGERED) is S.HALTED
    exits = [e for e in E if (S.HALTED, e) in TRANSITIONS]
    assert exits == [E.MANUAL_RESET] and next_state(S.HALTED, E.MANUAL_RESET) is S.IDLE


def test_lifecycle_closure():
    assert _reachable(S.IDLE) == set(S)
    for s in S:
        assert S.IDLE in _reachable(s)
    without_position = _reachable(S.IDLE, frozenset({S.IN_POSITION}))
    assert S.TRAILING not in without_position and S.COOLDOWN not in without_position
    assert S.COOLDOWN not in _reachable(S.IDLE, frozenset({S.EXITING}))


def test_position_states_never_jump_to_idle():
    for s in (S.IN_POSITION, S.TRAILING, S.EXITING):
        assert all(dst is not S.IDLE for (src, _), dst in TRANSITIONS.items() if src is s)


def test_table_is_read_only():
    with pytest.raises(TypeError):
        TRANSITIONS[(S.IDLE, E.ORDER_FILLED)] = S.IN_POSITION  # type: ignore[index]
