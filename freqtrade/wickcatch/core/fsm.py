"""Explicit closed lifecycle state machine for one wick-catch slot (one symbol).

The transition table below is the single authority. Any (state, event) pair
that is not a key of ``TRANSITIONS`` is rejected with ``InvalidTransitionError``
and leaves the machine untouched. Position quantity is data owned by the
caller; this module only tracks the lifecycle.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType


class StrategyState(Enum):
    IDLE = "IDLE"
    QUOTING = "QUOTING"
    IN_POSITION = "IN_POSITION"
    TRAILING = "TRAILING"
    EXITING = "EXITING"
    COOLDOWN = "COOLDOWN"
    HALTED = "HALTED"


class StrategyEvent(Enum):
    QUOTE_PLACED = "QUOTE_PLACED"
    QUOTE_CANCELED = "QUOTE_CANCELED"
    ORDER_FILLED = "ORDER_FILLED"
    TRAILING_ARMED = "TRAILING_ARMED"
    TARGET_REACHED = "TARGET_REACHED"
    TRAILING_TRIGGERED = "TRAILING_TRIGGERED"
    TIME_STOP_TRIGGERED = "TIME_STOP_TRIGGERED"
    HARD_STOP_TRIGGERED = "HARD_STOP_TRIGGERED"
    EXIT_FILLED = "EXIT_FILLED"
    COOLDOWN_EXPIRED = "COOLDOWN_EXPIRED"
    HALT_TRIGGERED = "HALT_TRIGGERED"
    MANUAL_RESET = "MANUAL_RESET"


_S = StrategyState
_E = StrategyEvent

TRANSITIONS: Mapping[tuple[StrategyState, StrategyEvent], StrategyState] = MappingProxyType(
    {
        (_S.IDLE, _E.QUOTE_PLACED): _S.QUOTING,
        (_S.QUOTING, _E.QUOTE_CANCELED): _S.IDLE,
        (_S.QUOTING, _E.ORDER_FILLED): _S.IN_POSITION,
        (_S.IN_POSITION, _E.TRAILING_ARMED): _S.TRAILING,
        (_S.IN_POSITION, _E.TARGET_REACHED): _S.EXITING,
        (_S.IN_POSITION, _E.TIME_STOP_TRIGGERED): _S.EXITING,
        (_S.IN_POSITION, _E.HARD_STOP_TRIGGERED): _S.EXITING,
        (_S.TRAILING, _E.TARGET_REACHED): _S.EXITING,
        (_S.TRAILING, _E.TRAILING_TRIGGERED): _S.EXITING,
        (_S.TRAILING, _E.TIME_STOP_TRIGGERED): _S.EXITING,
        (_S.TRAILING, _E.HARD_STOP_TRIGGERED): _S.EXITING,
        (_S.EXITING, _E.EXIT_FILLED): _S.COOLDOWN,
        (_S.COOLDOWN, _E.COOLDOWN_EXPIRED): _S.IDLE,
        **{(state, _E.HALT_TRIGGERED): _S.HALTED for state in _S if state is not _S.HALTED},
        (_S.HALTED, _E.MANUAL_RESET): _S.IDLE,
    }
)


class InvalidTransitionError(RuntimeError):
    def __init__(self, state: StrategyState, event: StrategyEvent) -> None:
        super().__init__(f"illegal transition: {state.value} --{event.value}-->")
        self.state = state
        self.event = event


@dataclass(frozen=True, slots=True)
class TransitionRecord:
    prev_state: StrategyState
    event: StrategyEvent
    next_state: StrategyState
    reason: str


def next_state(state: StrategyState, event: StrategyEvent) -> StrategyState:
    try:
        return TRANSITIONS[(state, event)]
    except KeyError:
        raise InvalidTransitionError(state, event) from None


class StrategyFSM:
    """Lifecycle holder: the current state plus an immutable audit history."""

    __slots__ = ("_history", "_state")

    def __init__(self) -> None:
        self._state = StrategyState.IDLE
        self._history: tuple[TransitionRecord, ...] = ()

    @property
    def state(self) -> StrategyState:
        return self._state

    @property
    def history(self) -> tuple[TransitionRecord, ...]:
        return self._history

    def apply(self, event: StrategyEvent, reason: str = "") -> StrategyState:
        target = next_state(self._state, event)
        self._history = self._history + (TransitionRecord(self._state, event, target, reason),)
        self._state = target
        return target
