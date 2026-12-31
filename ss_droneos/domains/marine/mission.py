"""Marine mission planning and lifecycle over the canonical MissionService.

Reuses ``ss_droneos.mission.service.MissionService`` and its nine-state validated
transition table.  Adds marine-specific mission steps, pause/resume/abort,
battery reserve monitoring, configured depth-limit enforcement, communication
loss handling, mission recovery and completion reporting.  No vehicle adapter
is contacted directly by this module.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from ss_droneos.mission.service import MissionService

from .types import CAPABILITY_PROFILES, MarineVehicleType, MissionPhase, RecoveryStatus


class StepKind(str, Enum):
    WAYPOINT = "WAYPOINT"
    DEPTH_HOLD = "DEPTH_HOLD"
    SURVEY = "SURVEY"
    RETURN_TO_HOME = "RETURN_TO_HOME"
    RECOVERY = "RECOVERY"


@dataclass(frozen=True)
class MissionStep:
    name: str
    kind: StepKind = StepKind.WAYPOINT
    target_x_m: float | None = None
    target_y_m: float | None = None
    target_depth_m: float | None = None
    min_battery_pct: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", StepKind(self.kind))


@dataclass
class MarineMissionPlan:
    mission_id: str
    vehicle_type: MarineVehicleType
    steps: tuple[MissionStep, ...]
    creator: str = "MARINE_DOMAIN"
    battery_reserve_pct: float | None = None
    configured_depth_limit_m: float | None = None
    abort_on_comm_loss: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.vehicle_type = MarineVehicleType(self.vehicle_type)
        if self.configured_depth_limit_m is not None and self.configured_depth_limit_m <= 0:
            raise ValueError("configured_depth_limit_m must be > 0 or None")


@dataclass
class MarineMissionStatus:
    mission_id: str
    vehicle_type: MarineVehicleType
    canonical_state: str
    phase: MissionPhase
    step_index: int
    step_count: int
    recovery_status: RecoveryStatus
    abort_reason: str = ""
    report: dict[str, Any] = field(default_factory=dict)
    simulated: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "mission_id": self.mission_id,
            "vehicle_type": self.vehicle_type.value,
            "canonical_state": self.canonical_state,
            "phase": self.phase.value,
            "step_index": self.step_index,
            "step_count": self.step_count,
            "recovery_status": self.recovery_status.value,
            "abort_reason": self.abort_reason,
            "report": dict(self.report),
            "simulated": self.simulated,
        }


class MarineMissionManager:
    """Marine mission lifecycle wrapper on top of the existing MissionService."""

    def __init__(
        self,
        *,
        service: MissionService | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.service = service or MissionService(clock=clock)
        self._clock = clock or time.time
        self._plans: dict[str, MarineMissionPlan] = {}
        self._phase: dict[str, MissionPhase] = {}
        self._step_index: dict[str, int] = {}
        self._recovery: dict[str, RecoveryStatus] = {}

    def create(self, plan: MarineMissionPlan) -> MarineMissionStatus:
        """Create, validate and assign a marine mission (no commands issued)."""

        if plan.mission_id in self._plans:
            raise ValueError(f"marine mission already exists: {plan.mission_id!r}")
        record = self.service.create_mission(
            creator=plan.creator,
            mission_id=plan.mission_id,
            requirements=(CAPABILITY_PROFILES[plan.vehicle_type][0], "marine.mission_management"),
            capabilities=CAPABILITY_PROFILES[plan.vehicle_type],
            required_domain="SIMULATION",
            required_vehicle_types=(plan.vehicle_type.value,),
            metadata=plan.metadata,
        )
        self.service.validate(record.id)
        self.service.assign(record.id, f"marine-{plan.vehicle_type.value.lower()}",
                            plugin_name="marine.domain")
        self._plans[plan.mission_id] = plan
        self._phase[plan.mission_id] = MissionPhase.PLANNING
        self._step_index[plan.mission_id] = 0
        self._recovery[plan.mission_id] = RecoveryStatus.NOT_REQUIRED
        return self.status(plan.mission_id)

    def start(self, mission_id: str) -> MarineMissionStatus:
        self.service.start(mission_id)
        self._phase[mission_id] = MissionPhase.EXECUTING
        return self.status(mission_id)

    def pause(self, mission_id: str) -> MarineMissionStatus:
        self.service.pause(mission_id)
        self._phase[mission_id] = MissionPhase.PAUSED
        return self.status(mission_id)

    def resume(self, mission_id: str) -> MarineMissionStatus:
        self.service.resume(mission_id)
        self._phase[mission_id] = MissionPhase.EXECUTING
        return self.status(mission_id)

    def abort(self, mission_id: str, reason: str) -> MarineMissionStatus:
        self.service.abort(mission_id, reason)
        self._phase[mission_id] = MissionPhase.ABORTED
        self._recovery[mission_id] = RecoveryStatus.PENDING
        return self.status(mission_id)

    def complete(self, mission_id: str, *, telemetry_summary: dict[str, Any] | None = None) -> MarineMissionStatus:
        self.service.complete(mission_id, telemetry_summary=telemetry_summary or {})
        self._phase[mission_id] = MissionPhase.COMPLETED
        self._recovery[mission_id] = RecoveryStatus.NOT_REQUIRED
        return self.status(mission_id)

    def start_recovery(self, mission_id: str) -> MarineMissionStatus:
        self._phase[mission_id] = MissionPhase.RECOVERY
        self._recovery[mission_id] = RecoveryStatus.IN_PROGRESS
        return self.status(mission_id)

    def finish_recovery(self, mission_id: str, *, success: bool) -> MarineMissionStatus:
        self._recovery[mission_id] = RecoveryStatus.RECOVERED if success else RecoveryStatus.FAILED
        self._phase[mission_id] = MissionPhase.PAUSED if success else MissionPhase.ABORTED
        return self.status(mission_id)

    @property
    def current_step(self) -> dict[str, str | None]:
        """Return the active step for the most recently created mission, if any."""

        if not self._plans:
            return {"mission_id": None, "step_name": None, "step_kind": None}
        mission_id = sorted(self._plans)[-1]
        plan = self._plans[mission_id]
        idx = self._step_index.get(mission_id, 0)
        if idx >= len(plan.steps):
            return {"mission_id": mission_id, "step_name": None, "step_kind": None}
        step = plan.steps[idx]
        return {"mission_id": mission_id, "step_name": step.name, "step_kind": step.kind.value}

    def evaluate_conditions(
        self,
        mission_id: str,
        *,
        battery_pct: float | None = None,
        depth_m: float | None = None,
        comm_loss: bool = False,
        estop_software: bool = False,
        at_waypoint: bool = False,
    ) -> dict[str, Any]:
        """Evaluate safety conditions and advance the step index when appropriate."""

        plan = self._plans[mission_id]
        record = self.service.get(mission_id)
        reasons: list[str] = []
        advanced = False

        if estop_software:
            reasons.append("software ESTOP active")
        if plan.battery_reserve_pct is not None and battery_pct is not None:
            if battery_pct <= plan.battery_reserve_pct:
                reasons.append("battery reserve threshold reached")
        if plan.configured_depth_limit_m is not None and depth_m is not None:
            if depth_m > plan.configured_depth_limit_m:
                reasons.append("configured depth limit exceeded")
        if comm_loss and plan.abort_on_comm_loss:
            reasons.append("communication loss with abort_on_comm_loss enabled")

        if reasons:
            if record.state.value not in ("ABORTED", "COMPLETED", "FAILED"):
                self.abort(mission_id, "; ".join(reasons))
            return {"aborted": True, "reasons": reasons, "advanced": False}

        if record.state.value in ("EXECUTING", "PAUSED") and at_waypoint:
            idx = self._step_index[mission_id]
            if idx < len(plan.steps):
                step = plan.steps[idx]
                if step.min_battery_pct is not None and battery_pct is not None:
                    if battery_pct < step.min_battery_pct:
                        return {
                            "aborted": True,
                            "reasons": ["step minimum battery not met"],
                            "advanced": False,
                        }
                self._step_index[mission_id] = idx + 1
                advanced = True
                if self._step_index[mission_id] >= len(plan.steps):
                    self.complete(mission_id, telemetry_summary={"simulated": True})

        return {"aborted": False, "reasons": [], "advanced": advanced}

    def status(self, mission_id: str) -> MarineMissionStatus:
        plan = self._plans[mission_id]
        record = self.service.get(mission_id)
        report = self.service.report(mission_id)
        return MarineMissionStatus(
            mission_id=mission_id,
            vehicle_type=plan.vehicle_type,
            canonical_state=record.state.value,
            phase=self._phase.get(mission_id, MissionPhase.UNKNOWN),
            step_index=self._step_index.get(mission_id, 0),
            step_count=len(plan.steps),
            recovery_status=self._recovery.get(mission_id, RecoveryStatus.UNKNOWN),
            abort_reason=record.abort_reason,
            report=report.to_dict(),
        )

    def diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "mission_count": len(self._plans),
            "missions": {
                uid: self.status(uid).to_dict() for uid in sorted(self._plans)
            },
        }


__all__ = [
    "MarineMissionManager",
    "MarineMissionPlan",
    "MarineMissionStatus",
    "MissionStep",
    "StepKind",
]
