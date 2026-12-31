"""Mission orchestration service.

The service owns the lifecycle state machine, emits frozen ``EventEnvelope``
objects through an injected duck-typed event bus, and produces read-only
:class:`MissionReport` snapshots.  It deliberately holds **no vehicle adapter**
and imports no command/HAL module: ``assigned_vehicle`` is an opaque id that is
never resolved, dialled or commanded here.  Telemetry is accepted as already
measured data via :meth:`MissionService.record_telemetry`.
"""

from __future__ import annotations

import time
from enum import Enum
from typing import Any, Callable

from ss_droneos.sdk.contracts import EventEnvelope

from .lifecycle import (
    INITIAL_STATE,
    TERMINAL_STATES,
    InvalidTransitionError,
    MissionNotFoundError,
    MissionRecord,
    MissionState,
    MissionValidationError,
    assert_transition,
    is_terminal,
)
from .matching import CapabilityMatcher
from .report import MissionEvent, MissionReport

SOURCE = "MISSION_SERVICE"


def _text(value: Any) -> str:
    if isinstance(value, Enum):
        value = value.value
    return str(value).strip() if value is not None else ""


def _strings(values: Any) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, dict):
        values = list(values.values())
    if isinstance(values, (str, bytes)):
        return (_text(values),) if _text(values) else ()
    return tuple(_text(value) for value in values if _text(value))


class MissionService:
    """In-process mission lifecycle coordinator.

    Parameters
    ----------
    event_bus:
        Any object exposing ``publish(event)``.  ``subscribe`` is not required
        by this service, but the bus is expected to support publish/subscribe
        for its own consumers.
    clock:
        Zero-argument time source; injectable for deterministic tests.
    id_factory:
        Zero-argument mission-id factory.
    matcher:
        Optional :class:`CapabilityMatcher` (or duck-typed equivalent with a
        ``match(mission, candidates)`` method).
    """

    def __init__(
        self,
        *,
        event_bus: Any = None,
        clock: Callable[[], float] | None = None,
        id_factory: Callable[[], str] | None = None,
        matcher: Any = None,
    ) -> None:
        self._bus = event_bus
        self._clock = clock or time.time
        self._id_factory = id_factory
        self._matcher = matcher if matcher is not None else CapabilityMatcher()
        self._missions: dict[str, MissionRecord] = {}
        self._sequence = 0
        self._event_sequence = 0

    # -- basic accessors ---------------------------------------------------

    @property
    def missions(self) -> tuple[MissionRecord, ...]:
        return tuple(self._missions[uid] for uid in sorted(self._missions))

    def list_missions(self) -> tuple[MissionRecord, ...]:
        return self.missions

    def get(self, mission_id: str) -> MissionRecord:
        try:
            return self._missions[str(mission_id)]
        except KeyError as exc:
            raise MissionNotFoundError(f"unknown mission id: {mission_id}") from exc

    def history(self, mission_id: str) -> tuple[EventEnvelope, ...]:
        """Return every envelope emitted for a mission, in emission order."""
        return tuple(self.get(mission_id).events)

    def _now(self) -> float:
        return float(self._clock())

    def _new_id(self) -> str:
        if self._id_factory is not None:
            return _text(self._id_factory()) or f"msn-{self._sequence:04d}"
        self._sequence += 1
        return f"msn-{self._sequence:04d}"

    def _new_event_id(self) -> str:
        self._event_sequence += 1
        return f"msn-evt-{self._event_sequence:06d}"

    # -- internal emission / transition -----------------------------------

    def _emit(self, kind: str, detail: str, severity: str = "INFO") -> EventEnvelope:
        envelope = EventEnvelope(
            event_id=self._new_event_id(),
            at_s=self._now(),
            kind=kind,
            severity=severity,
            detail=detail,
            source=SOURCE,
        )
        if self._bus is not None:
            publish = getattr(self._bus, "publish", None)
            if callable(publish):
                publish(envelope)
        return envelope

    def _transition(
        self,
        record: MissionRecord,
        target: MissionState,
        *,
        kind: str,
        detail: str = "",
        severity: str = "INFO",
    ) -> MissionEvent:
        """Validate, apply and record one transition (never skips the table)."""
        assert_transition(record.state, target)
        previous = record.state
        at_s = self._now()
        record.state = target
        record.updated_at_s = at_s
        if target is MissionState.EXECUTING and record.started_at_s is None:
            record.started_at_s = at_s
        if target in TERMINAL_STATES and record.finished_at_s is None:
            record.finished_at_s = at_s
        envelope = self._emit(kind, detail, severity)
        event = MissionEvent(
            at_s=envelope.at_s,
            kind=kind,
            detail=detail,
            from_state=previous.value,
            to_state=target.value,
            actor=SOURCE,
            event_id=envelope.event_id,
            severity=severity,
        )
        record.append_event(event, envelope)
        return event

    def _build_report(self, record: MissionRecord) -> MissionReport:
        return MissionReport(
            mission_id=record.id,
            creator=record.creator,
            state=record.state.value,
            requirements=tuple(record.requirements),
            capabilities=tuple(record.capabilities),
            required_domain=record.required_domain,
            required_vehicle_types=tuple(record.required_vehicle_types),
            assigned_vehicle=record.assigned_vehicle,
            assigned_plugin=record.assigned_plugin,
            match_score=float(record.match_score),
            started_at_s=record.started_at_s,
            finished_at_s=record.finished_at_s,
            generated_at_s=record.updated_at_s,
            timeline=tuple(record.timeline),
            event_count=len(record.events),
            telemetry_summary=dict(record.telemetry_summary),
            abort_reason=record.abort_reason,
            failure_reason=record.failure_reason,
        )

    # -- lifecycle operations ---------------------------------------------

    def create_mission(
        self,
        *,
        creator: str,
        mission_id: str | None = None,
        requirements: Any = (),
        capabilities: Any = (),
        required_domain: str = "",
        required_vehicle_types: Any = (),
        metadata: Any = None,
    ) -> MissionRecord:
        """Create a DRAFT mission.  Incomplete drafts are allowed."""
        uid = _text(mission_id) or self._new_id()
        if uid in self._missions:
            raise MissionValidationError(f"mission id already exists: {uid}")
        at_s = self._now()
        record = MissionRecord(
            id=uid,
            creator=_text(creator),
            requirements=_strings(requirements),
            capabilities=_strings(capabilities),
            required_domain=_text(required_domain),
            required_vehicle_types=_strings(required_vehicle_types),
            state=INITIAL_STATE,
            created_at_s=at_s,
            updated_at_s=at_s,
            metadata=dict(metadata) if isinstance(metadata, dict) else {},
        )
        self._missions[uid] = record
        envelope = self._emit("mission.created", f"created mission {uid}")
        record.append_event(
            MissionEvent(
                at_s=envelope.at_s,
                kind="mission.created",
                detail=f"created mission {uid}",
                from_state="",
                to_state=MissionState.DRAFT.value,
                actor=SOURCE,
                event_id=envelope.event_id,
            ),
            envelope,
        )
        return record

    def validate(self, mission_id: str) -> MissionRecord:
        """DRAFT -> VALIDATING -> READY, or DRAFT -> VALIDATING -> FAILED."""
        record = self.get(mission_id)
        if record.state is MissionState.READY:
            return record
        if record.state is not MissionState.DRAFT:
            raise InvalidTransitionError(
                f"cannot validate mission in state {record.state.value}"
            )

        self._transition(
            record, MissionState.VALIDATING, kind="mission.validating", detail="checking mission contract"
        )
        problems: list[str] = []
        if not record.creator:
            problems.append("creator is empty")
        if not record.id:
            problems.append("mission id is empty")
        if not record.requirements:
            problems.append("no required capabilities declared")

        if problems:
            reason = "; ".join(problems)
            record.failure_reason = reason
            self._transition(
                record,
                MissionState.FAILED,
                kind="mission.validation_failed",
                detail=reason,
                severity="ERROR",
            )
            record.report = self._build_report(record)
            return record

        self._transition(
            record, MissionState.READY, kind="mission.ready", detail=f"mission {record.id} is ready"
        )
        return record

    def match(self, mission_id: str, candidates: Any) -> Any:
        """Score candidates against a mission without commanding anything."""
        record = self.get(mission_id)
        return self._matcher.match(record, candidates)

    def assign(
        self,
        mission_id: str,
        vehicle_id: str,
        *,
        candidates: Any = None,
        plugin_name: str = "",
        score: float | None = None,
    ) -> MissionRecord:
        """READY -> ASSIGNED.  ``vehicle_id`` is an opaque label, not an adapter."""
        record = self.get(mission_id)
        if record.state is not MissionState.READY:
            raise InvalidTransitionError(
                f"cannot assign mission in state {record.state.value}"
            )

        selected_plugin = _text(plugin_name)
        match_score = float(score) if score is not None else 0.0
        if candidates is not None:
            outcome = self.match(mission_id, candidates)
            best = getattr(outcome, "best", None)
            if best is None:
                reason = "no candidate satisfies all mission requirements"
                raise MissionValidationError(reason)
            selected_plugin = selected_plugin or _text(getattr(best, "plugin_name", ""))
            match_score = float(getattr(best, "score", 0.0))

        record.assigned_vehicle = _text(vehicle_id)
        record.assigned_plugin = selected_plugin
        record.match_score = match_score
        self._transition(
            record,
            MissionState.ASSIGNED,
            kind="mission.assigned",
            detail=f"assigned vehicle {record.assigned_vehicle} via {selected_plugin or 'UNKNOWN'} (no command issued)",
        )
        return record

    def start(self, mission_id: str) -> MissionRecord:
        return self._simple_transition(
            mission_id,
            MissionState.EXECUTING,
            kind="mission.started",
            allowed=(MissionState.ASSIGNED,),
        )

    def pause(self, mission_id: str) -> MissionRecord:
        return self._simple_transition(
            mission_id,
            MissionState.PAUSED,
            kind="mission.paused",
            allowed=(MissionState.EXECUTING,),
        )

    def resume(self, mission_id: str) -> MissionRecord:
        return self._simple_transition(
            mission_id,
            MissionState.EXECUTING,
            kind="mission.resumed",
            allowed=(MissionState.PAUSED,),
        )

    def complete(
        self, mission_id: str, *, telemetry_summary: Any = None
    ) -> MissionRecord:
        record = self.get(mission_id)
        if record.state not in (MissionState.EXECUTING, MissionState.PAUSED):
            raise InvalidTransitionError(
                f"cannot complete mission in state {record.state.value}"
            )
        if telemetry_summary is not None:
            self.record_telemetry(mission_id, telemetry_summary)
        self._transition(
            record, MissionState.COMPLETED, kind="mission.completed", detail="mission completed"
        )
        record.report = self._build_report(record)
        return record

    def abort(self, mission_id: str, reason: str) -> MissionRecord:
        record = self.get(mission_id)
        if is_terminal(record.state):
            raise InvalidTransitionError(
                f"cannot abort terminal mission in state {record.state.value}"
            )
        record.abort_reason = _text(reason) or "unspecified abort reason"
        self._transition(
            record,
            MissionState.ABORTED,
            kind="mission.aborted",
            detail=record.abort_reason,
            severity="WARN",
        )
        record.report = self._build_report(record)
        return record

    def fail(self, mission_id: str, reason: str) -> MissionRecord:
        record = self.get(mission_id)
        if is_terminal(record.state):
            raise InvalidTransitionError(
                f"cannot fail terminal mission in state {record.state.value}"
            )
        record.failure_reason = _text(reason) or "unspecified failure reason"
        self._transition(
            record,
            MissionState.FAILED,
            kind="mission.failed",
            detail=record.failure_reason,
            severity="ERROR",
        )
        record.report = self._build_report(record)
        return record

    def _simple_transition(
        self,
        mission_id: str,
        target: MissionState,
        *,
        kind: str,
        allowed: tuple[MissionState, ...],
    ) -> MissionRecord:
        record = self.get(mission_id)
        if record.state not in allowed:
            raise InvalidTransitionError(
                f"cannot {kind} mission in state {record.state.value}"
            )
        assert_transition(record.state, target)
        self._transition(record, target, kind=kind, detail=f"{kind} for {record.id}")
        return record

    def record_telemetry(self, mission_id: str, summary: Any) -> MissionRecord:
        """Merge already-measured telemetry data (never contacts a vehicle)."""
        record = self.get(mission_id)
        if isinstance(summary, dict):
            record.telemetry_summary.update(dict(summary))
        elif hasattr(summary, "model_dump"):
            record.telemetry_summary.update(summary.model_dump(mode="json"))
        elif summary is not None:
            record.telemetry_summary["value"] = summary
        record.updated_at_s = self._now()
        return record

    def report(self, mission_id: str) -> MissionReport:
        """Return a fresh read-only report for any mission state."""
        return self._build_report(self.get(mission_id))


__all__ = ["MissionService", "SOURCE"]
