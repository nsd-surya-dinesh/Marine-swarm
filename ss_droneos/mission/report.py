"""Immutable mission report and timeline-event records.

These records are plain dataclasses (not envelope definitions) so they can be
produced from any duck-typed mission service without importing a specific
runtime module.  The lifecycle state is stored here as its string value to keep
this module dependency-free; the canonical enum lives in ``lifecycle.py``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

SCHEMA_VERSION = "1.0"
_TERMINAL_STATES = frozenset({"COMPLETED", "ABORTED", "FAILED"})


def _as_dict(value: Any) -> Any:
    """Canonicalise dataclasses/enums/collections for JSON-safe output."""
    if isinstance(value, Enum):
        return _as_dict(value.value)
    if hasattr(value, "to_dict"):
        return _as_dict(value.to_dict())
    if isinstance(value, dict):
        return {str(k): _as_dict(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (set, frozenset)):
        return [_as_dict(v) for v in sorted(value, key=str)]
    if isinstance(value, (list, tuple)):
        return [_as_dict(v) for v in value]
    return value


@dataclass(frozen=True)
class MissionEvent:
    """One entry in a mission timeline (a lifecycle observation, not a command)."""

    at_s: float
    kind: str
    detail: str
    from_state: str
    to_state: str
    actor: str = "mission-service"
    event_id: str = ""
    severity: str = "INFO"

    def to_dict(self) -> dict[str, Any]:
        return {
            "at_s": self.at_s,
            "kind": self.kind,
            "detail": self.detail,
            "from_state": self.from_state,
            "to_state": self.to_state,
            "actor": self.actor,
            "event_id": self.event_id,
            "severity": self.severity,
        }


@dataclass(frozen=True)
class MissionReport:
    """Read-only snapshot of a mission's state, evidence and history."""

    mission_id: str
    creator: str
    state: str
    requirements: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ()
    required_domain: str = ""
    required_vehicle_types: tuple[str, ...] = ()
    assigned_vehicle: str = ""
    assigned_plugin: str = ""
    match_score: float = 0.0
    started_at_s: float | None = None
    finished_at_s: float | None = None
    generated_at_s: float = 0.0
    timeline: tuple[MissionEvent, ...] = ()
    event_count: int = 0
    telemetry_summary: dict[str, Any] = field(default_factory=dict)
    abort_reason: str = ""
    failure_reason: str = ""
    hardware_claim: str = "NONE (contract/capability evidence only)"

    @property
    def terminal(self) -> bool:
        return self.state in _TERMINAL_STATES

    @property
    def succeeded(self) -> bool:
        return self.state == "COMPLETED"

    @property
    def timeline_count(self) -> int:
        return len(self.timeline)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "mission_id": self.mission_id,
            "creator": self.creator,
            "state": self.state,
            "requirements": _as_dict(self.requirements),
            "capabilities": _as_dict(self.capabilities),
            "required_domain": self.required_domain,
            "required_vehicle_types": _as_dict(self.required_vehicle_types),
            "assigned_vehicle": self.assigned_vehicle,
            "assigned_plugin": self.assigned_plugin,
            "match_score": self.match_score,
            "started_at_s": self.started_at_s,
            "finished_at_s": self.finished_at_s,
            "generated_at_s": self.generated_at_s,
            "timeline": _as_dict(self.timeline),
            "timeline_count": self.timeline_count,
            "event_count": self.event_count,
            "telemetry_summary": _as_dict(self.telemetry_summary),
            "abort_reason": self.abort_reason,
            "failure_reason": self.failure_reason,
            "terminal": self.terminal,
            "succeeded": self.succeeded,
            "hardware_claim": self.hardware_claim,
        }


__all__ = ["MissionEvent", "MissionReport", "SCHEMA_VERSION"]
