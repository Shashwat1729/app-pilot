"""Task state machine. Transition table is data; every transition is persisted as an event."""
from __future__ import annotations

from enum import StrEnum

from apppilot.core.errors import InvalidTransition


class TaskState(StrEnum):
    CREATED = "CREATED"
    PLANNING = "PLANNING"
    WAITING_FOR_INPUT = "WAITING_FOR_INPUT"  # extension: ask the user instead of guessing (§3 Mode B)
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    RUNNING = "RUNNING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"  # only when independently VERIFIED (or explicitly confirmed by a human)
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"
    NEEDS_INTERVENTION = "NEEDS_INTERVENTION"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"


T = TaskState
TERMINAL = {T.COMPLETED, T.FAILED, T.CANCELLED, T.TIMED_OUT, T.VERIFICATION_FAILED}
FAILURE_STATES = {T.FAILED, T.CANCELLED, T.TIMED_OUT, T.NEEDS_INTERVENTION, T.VERIFICATION_FAILED}
TRANSITIONS: dict[TaskState, set[TaskState]] = {
    T.CREATED: {T.PLANNING, T.CANCELLED},
    T.PLANNING: {T.WAITING_FOR_INPUT, T.WAITING_FOR_APPROVAL, T.RUNNING, T.NEEDS_INTERVENTION, T.FAILED, T.CANCELLED},
    T.WAITING_FOR_INPUT: {T.PLANNING, T.CANCELLED},
    T.WAITING_FOR_APPROVAL: {T.RUNNING, T.CANCELLED, T.FAILED},
    T.RUNNING: {T.VERIFYING, T.FAILED, T.CANCELLED, T.TIMED_OUT, T.NEEDS_INTERVENTION, T.RUNNING},
    T.VERIFYING: {T.COMPLETED, T.VERIFICATION_FAILED, T.NEEDS_INTERVENTION, T.FAILED, T.CANCELLED},
    T.NEEDS_INTERVENTION: {T.COMPLETED, T.RUNNING, T.WAITING_FOR_APPROVAL, T.CANCELLED, T.FAILED},  # human confirm / retry / abandon
    T.FAILED: set(), T.CANCELLED: set(), T.TIMED_OUT: set(), T.COMPLETED: set(), T.VERIFICATION_FAILED: set(),
}


def check_transition(cur: TaskState, new: TaskState) -> None:
    if new not in TRANSITIONS[cur]:
        raise InvalidTransition(f"task cannot move {cur.value} → {new.value}",
                                details={"allowed": sorted(s.value for s in TRANSITIONS[cur])})
