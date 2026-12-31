"""Mission state machine, validated transition table and mission record.

The state machine is intentionally independent of any vehicle adapter, plugin
implementation or transport.  Transitions are data, not behaviour: a service
decides *when* a transition happens, while this module decides *whether* it is
allowed.  All mission evidence (timeline, telemetry summary, abort reason,
report) lives on :class:`MissionRecord` so a read-only consumer can inspect it
without reaching into a runtime object.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from ss_droneos.sdk.contracts import EventEnvelope

from .report import MissionEvent, MissionReport

SCHEMA_VERSION = "1.0"


class MissionState(str, Enum):
    """The nine canonical mission lifecycle states (frozen for the MVP)."""

    DRAFT = "DRAFT"
    VALIDATING = "VALIDATING"
    READY = "READY"
    ASSIGNED = "ASSIGNED"
    EXECUTING = "EXECUTING"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    ABORTED = "ABORTED"
    FAILED = "FAILED"


INITIAL_STATE = MissionState.DRAFT

#: Single authoritative transition table.  Terminal states have no exits.
VALID_TRANSITIONS: dict[MissionState, frozenset[MissionState]] = {
    MissionState.DRAFT: frozenset(
        {MissionState.VALIDATING, MissionState.ABORTED, MissionState.FAILED}
    ),
    MissionState.VALIDATING: frozenset(
        {MissionState.READY, MissionState.ABORTED, MissionState.FAILED}
    ),
    MissionState.READY: frozenset(
        {MissionState.ASSIGNED, MissionState.ABORTED, MissionState.FAILED}
    ),
    MissionState.ASSIGNED: frozenset(
        {MissionState.EXECUTING, MissionState.ABORTED, MissionState.FAILED}
    ),
    MissionState.EXECUTING: frozenset(
        {
            MissionState.PAUSED,
            MissionState.COMPLETED,
            MissionState.ABORTED,
            MissionState.FAILED,
        }
    ),
    MissionState.PAUSED: frozenset(
        {
            MissionState.EXECUTING,
            MissionState.COMPLETED,
            MissionState.ABORTED,
            MissionState.FAILED,
        }
    ),
    MissionState.COMPLETED: frozenset(),
    MissionState.ABORTED: frozenset(),
    MissionState.FAILED: frozenset(),
}

TERMINAL_STATES = frozenset(
    {MissionState.COMPLETED, MissionState.ABORTED, MissionState.FAILED}
)


class MissionError(Exception):
    """Base class for mission lifecycle errors."""


class MissionNotFoundError(MissionError):
    """Raised when a mission id is unknown to the service."""


class InvalidTransitionError(MissionError):
    """Raised when a requested state change is not in VALID_TRANSITIONS."""


class MissionValidationError(MissionError):
    """Raised when a mission is incomplete or has no acceptable match."""


def _coerce_state(state: MissionState | str) -> MissionState:
    if isinstance(state, MissionState):
        return state
    try:
        return MissionState(str(state))
    except ValueError as exc:
        raise InvalidTransitionError(f"unknown mission state: {state!r}") from exc


def can_transition(current: MissionState | str, target: MissionState | str) -> bool:
    """True only when ``current -> target`` appears in the validated table."""
    return _coerce_state(target) in VALID_TRANSITIONS[_coerce_state(current)]


def assert_transition(current: MissionState | str, target: MissionState | str) -> None:
    """Raise :class:`InvalidTransitionError` for a disallowed transition."""
    if not can_transition(current, target):
        raise InvalidTransitionError(
            f"invalid mission transition {_coerce_state(current).value} -> "
            f"{_coerce_state(target).value}"
        )


def next_states(state: MissionState | str) -> frozenset[MissionState]:
    """Return the allowed successors of ``state`` (empty for terminal states)."""
    return VALID_TRANSITIONS[_coerce_state(state)]


def is_terminal(state: MissionState | str) -> bool:
    return _coerce_state(state) in TERMINAL_STATES


@dataclass
class MissionRecord:
    """Mutable working record; reports and snapshots are built from it.

    ``assigned_vehicle``/``assigned_plugin`` are opaque identifiers.  Nothing in
    this module resolves them into an adapter or issues a vehicle command.
    """

    id: str
    creator: str = ""
    requirements: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ()
    required_domain: str = ""
    required_vehicle_types: tuple[str, ...] = ()
    assigned_vehicle: str = ""
    assigned_plugin: str = ""
    match_score: float = 0.0
    state: MissionState = INITIAL_STATE
    timeline: list[MissionEvent] = field(default_factory=list)
    events: list[EventEnvelope] = field(default_factory=list)
    telemetry_summary: dict[str, Any] = field(default_factory=dict)
    abort_reason: str = ""
    failure_reason: str = ""
    report: MissionReport | None = None
    created_at_s: float = 0.0
    updated_at_s: float = 0.0
    started_at_s: float | None = None
    finished_at_s: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def mission_id(self) -> str:
        return self.id

    @property
    def status(self) -> MissionState:
        """Alias used by read-only status consumers."""
        return self.state

    @property
    def terminal(self) -> bool:
        return is_terminal(self.state)

    def append_event(self, event: MissionEvent, envelope: EventEnvelope) -> None:
        self.timeline.append(event)
        self.events.append(envelope)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "id": self.id,
            "creator": self.creator,
            "requirements": list(self.requirements),
            "capabilities": list(self.capabilities),
            "required_domain": self.required_domain,
            "required_vehicle_types": list(self.required_vehicle_types),
            "assigned_vehicle": self.assigned_vehicle,
            "assigned_plugin": self.assigned_plugin,
            "match_score": self.match_score,
            "state": self.state.value,
            "timeline": [event.to_dict() for event in self.timeline],
            "telemetry_summary": dict(self.telemetry_summary),
            "abort_reason": self.abort_reason,
            "failure_reason": self.failure_reason,
            "report": self.report.to_dict() if self.report is not None else None,
            "created_at_s": self.created_at_s,
            "updated_at_s": self.updated_at_s,
            "started_at_s": self.started_at_s,
            "finished_at_s": self.finished_at_s,
        }


__all__ = [
    "INITIAL_STATE",
    "TERMINAL_STATES",
    "VALID_TRANSITIONS",
    "InvalidTransitionError",
    "MissionError",
    "MissionNotFoundError",
    "MissionRecord",
    "MissionState",
    "MissionValidationError",
    "assert_transition",
    "can_transition",
    "is_terminal",
    "next_states",
]
