"""A job's life as a state machine: an enum of states, an enum of events, one transition function."""

from __future__ import annotations

import enum
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


class State(enum.Enum):
    IDLE = "idle"
    HANDING_OUT = "handing out"
    GENERATING = "generating"
    HANDING_BACK = "handing back"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def final(self) -> bool:
        return self in (State.DONE, State.FAILED, State.CANCELLED)


class Event(enum.Enum):
    START = "start"
    HANDED_OUT = "handed out"
    GENERATED = "generated"
    HANDED_BACK = "handed back"
    FAIL = "fail"
    CANCEL = "cancel"


_ABORTS = {Event.FAIL: State.FAILED, Event.CANCEL: State.CANCELLED}

TRANSITIONS: dict[State, dict[Event, State]] = {
    State.IDLE: {Event.START: State.HANDING_OUT, **_ABORTS},
    State.HANDING_OUT: {Event.HANDED_OUT: State.GENERATING, **_ABORTS},
    State.GENERATING: {Event.GENERATED: State.HANDING_BACK, **_ABORTS},
    State.HANDING_BACK: {Event.HANDED_BACK: State.DONE, **_ABORTS},
}


class InvalidTransition(Exception):
    pass


class Refused(Exception):
    """The job cannot start from what the person gave or selected. The message says what to change."""

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code  # for the refusals a program acts on (`document_changed`, `not_pasted`); the others are read


def transition(state: State, event: Event) -> State:
    """The state after `event`, or InvalidTransition. Done, Failed and Cancelled end the job."""
    try:
        return TRANSITIONS.get(state, {})[event]
    except KeyError:
        raise InvalidTransition(f"{event.value!r} is not possible while the job is {state.value}") from None


@dataclass
class Job:
    id: str
    action: str
    state: State = State.IDLE
    reason: str | None = None  # why it failed, or was cancelled
    code: str | None = None  # Fugue's code when it said no (`provider_unreachable`, `budget_exceeded`, ...)
    saved_to: str | None = None  # where a result was kept when it could not be pasted
    layer: str | None = None  # the name of the layer pasted into the document
    document: str | None = None  # the name of the document made
    selected: bool = False  # the result is PhotoCraft's selection (Select by words, Select subject)
    documents: list[str] = field(default_factory=list)  # the names of all of them, when variations made one each
    variations: list[dict[str, Any]] = field(default_factory=list)  # per variation: index, layer, preview, seed
    visible: int | None = None  # the variation that is shown, when there are variations
    timings: dict[str, float] = field(default_factory=dict)
    on_state: Callable[[State], None] | None = field(default=None, repr=False, compare=False)  # told of each new state

    def send(self, event: Event, reason: str | None = None) -> State:
        self.state = transition(self.state, event)
        if self.state in (State.FAILED, State.CANCELLED):
            self.reason = reason
        if self.on_state:
            self.on_state(self.state)
        return self.state

    def timed(self, stage: str, started: float) -> None:
        self.timings[stage] = round(time.monotonic() - started, 3)
