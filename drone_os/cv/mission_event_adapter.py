"""Adapter from validated visual events to auditable mission task/PoI proposals.

This module is deliberately thin and side-effect limited: it never imports a
flight-command type, never calls a HAL and never sends a setpoint.  It converts
an already validated :class:`~drone_os.cv.models.VisualEvent` into a
:class:`~drone_os.core.models.PoI` proposal and a
:class:`~drone_os.unification.models.MissionTask` proposal, using the existing
``CVEventBridge`` + ``SafetyKernel.validate_visual_event`` path as the sole
authority on whether a visual event may influence the mission.

Every acceptance, rejection and duplicate suppression is recorded in an
append-only audit journal with source provenance (``source_type`` and
``operator_review_status``) preserved.  Proposals are inert: a separate mission
policy/allocator decides what (if anything) to do with them.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Optional

from ..core.geo import geodetic_to_enu
from ..core.models import GeoPoint, PoI, Vec3
from ..cv.mission_bridge import CVEventBridge, CVEventPolicy
from ..cv.models import EventType, ReviewStatus, SourceType, VisualEvent
from ..unification.models import MissionTask


@dataclass(frozen=True)
class MissionEventProposal:
    """An auditable, inert proposal produced from one visual event."""

    source_event_id: str
    source_type: SourceType
    poi: Optional[PoI]
    reason: str
    accepted: bool
    task: Optional[MissionTask] = None
    operator_review_status: Optional[ReviewStatus] = None
    confidence: float = 0.0
    event_type: Optional[EventType] = None
    evaluated_at_s: float = 0.0
    emergency: bool = False

    def to_dict(self) -> dict[str, object]:
        """Serialise the proposal for the audit journal (provenance intact)."""
        return {
            "source_event_id": self.source_event_id,
            "source_type": self.source_type.value,
            "operator_review_status": (
                self.operator_review_status.value if self.operator_review_status else ""
            ),
            "event_type": self.event_type.value if self.event_type else "",
            "confidence": round(self.confidence, 6),
            "poi_id": self.poi.id if self.poi else None,
            "task_id": self.task.task_id if self.task else None,
            "emergency": self.emergency,
            "accepted": self.accepted,
            "reason": self.reason,
            "evaluated_at_s": round(self.evaluated_at_s, 6),
        }


class MissionEventAdapter:
    """Bridge validated CV events into auditable PoI/MissionTask proposals.

    Side effects are limited to writing audit records and delegating to the
    existing :class:`CVEventBridge` (which may inject a PoI into the mission
    controller).  There is no flight-command path and no HAL access here.
    """

    AUDIT_KIND = "cv.mission_event_adapter"
    AUDIT_ACTOR = "cv-mission-event-adapter"

    def __init__(self, controller, policy: Optional[CVEventPolicy] = None) -> None:
        self._controller = controller
        self._policy = policy or CVEventPolicy()
        self._bridge = CVEventBridge(controller, self._policy)
        self._seen_event_ids: set[str] = set()
        self._proposals: list[MissionEventProposal] = []

    # -- public API --------------------------------------------------------

    def proposals(self) -> list[MissionEventProposal]:
        """Read-only snapshot of all proposals emitted so far."""
        return list(self._proposals)

    def propose(self, event: VisualEvent, now_s: Optional[float] = None) -> MissionEventProposal:
        """Validate ``event`` and, if admissible, propose a PoI and MissionTask.

        Rejections (including duplicates) are first-class, audited outcomes;
        this method never raises for an inadmissible event and never returns a
        flight command.
        """
        now = time.time() if now_s is None else float(now_s)
        audit = getattr(self._controller, "audit", None)

        def record(proposal: MissionEventProposal) -> MissionEventProposal:
            self._proposals.append(proposal)
            if audit is not None:
                audit.append(
                    self.AUDIT_KIND,
                    proposal.to_dict(),
                    now,
                    actor=self.AUDIT_ACTOR,
                )
            return proposal

        def reject(reason: str) -> MissionEventProposal:
            return record(
                MissionEventProposal(
                    source_event_id=event.event_id,
                    source_type=event.source_type,
                    poi=None,
                    reason=reason,
                    accepted=False,
                    operator_review_status=event.operator_review_status,
                    confidence=event.confidence,
                    event_type=event.event_type,
                    evaluated_at_s=now,
                )
            )

        # Duplicate suppression: one visual event yields at most one proposal.
        if event.event_id in self._seen_event_ids:
            return reject(f"duplicate event {event.event_id}: already proposed")

        # Explicit event validation with auditable, keyword-bearing reasons.
        if not all(
            map(
                math.isfinite,
                (event.confidence, event.capture_timestamp, event.processing_timestamp),
            )
        ):
            return reject("non-finite confidence or timestamp")
        if event.confidence < self._policy.min_confidence:
            return reject("confidence below policy threshold")
        if event.source_type not in (
            SourceType.RECORDED_VIDEO,
            SourceType.PHYSICAL_CAMERA,
            SourceType.SIMULATED,
        ):
            return reject("unknown source provenance")
        if self._policy.reject_simulated_sources and event.source_type == SourceType.SIMULATED:
            return reject("simulated source cannot propose mission action")
        if self._policy.require_operator_review and event.operator_review_status != ReviewStatus.CONFIRMED:
            return reject(f"operator review required: {event.operator_review_status.value}")
        if event.location is None:
            return reject("no valid telemetry location for PoI")
        if not all(
            map(math.isfinite, (event.location.lat, event.location.lon, event.location.alt_msl))
        ):
            return reject("non-finite location for PoI")

        safety_cfg = getattr(getattr(self._controller, "safety", None), "_cfg", None)
        stale_after_s = getattr(safety_cfg, "telemetry_stale_s", 3.0)
        age_s = now - event.capture_timestamp
        if age_s > stale_after_s:
            return reject(f"stale event: capture {age_s:.1f}s old")

        # Delegate the authoritative acceptance decision to the existing
        # bridge (policy + SafetyKernel.validate_visual_event + audited PoI
        # injection).  No new command path is introduced here.
        result = self._bridge.process(event, now_s=now)
        if result.action != "accepted" or result.poi_id is None:
            return reject(f"bridge rejected ({result.action}): {result.reason}")

        poi = self._build_poi(event)
        task = self._build_task(event, poi, now)
        emergency = poi.urgent
        label = "emergency PoI" if emergency else "PoI"
        self._seen_event_ids.add(event.event_id)
        return record(
            MissionEventProposal(
                source_event_id=event.event_id,
                source_type=event.source_type,
                poi=poi,
                task=task,
                reason=f"{label} proposed from validated visual event",
                accepted=True,
                operator_review_status=event.operator_review_status,
                confidence=event.confidence,
                event_type=event.event_type,
                evaluated_at_s=now,
                emergency=emergency,
            )
        )

    # -- helpers -----------------------------------------------------------

    def _build_poi(self, event: VisualEvent) -> PoI:
        """Build the same PoI the existing bridge injects, for the proposal."""
        urgent = event.event_type in self._policy.urgent_types
        assert event.location is not None  # guarded by propose()
        return PoI(
            id=f"cv-{event.event_id}",
            name=f"CV {event.event_type.value}",
            location=GeoPoint(
                lat=event.location.lat,
                lon=event.location.lon,
                alt_msl=event.location.alt_msl,
            ),
            priority=9 if urgent else 5,
            urgent=urgent,
            radius_m=20.0,
            description=f"Visual event {event.event_id}; confidence {event.confidence:.2f}",
        )

    def _build_task(self, event: VisualEvent, poi: PoI, now_s: float) -> MissionTask:
        """Build an inert MissionTask proposal carrying provenance."""
        assert event.location is not None  # guarded by propose()
        origin = getattr(self._controller, "origin", None)
        if origin is None:
            origin = getattr(getattr(self._controller, "mission_spec", None), "origin", None)
        if origin is None:
            origin = GeoPoint(lat=0.0, lon=0.0, alt_msl=0.0)
        position_enu: Vec3 = geodetic_to_enu(
            GeoPoint(
                lat=event.location.lat,
                lon=event.location.lon,
                alt_msl=event.location.alt_msl,
            ),
            origin,
        )
        return MissionTask(
            task_id=f"cv-task-{event.event_id}",
            poi_id=poi.id,
            position_enu=position_enu,
            priority=poi.priority,
            urgent=poi.urgent,
            required_visits=poi.required_visits,
            created_at_s=now_s,
            source="cv",
        )
