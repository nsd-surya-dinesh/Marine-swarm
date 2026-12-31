"""Agent 0 integration facade for the unified SS Drone OS architecture.

This facade composes new intelligence and hybrid modules with the existing
controller. It is intentionally *advisory*: it returns typed proposals and
status snapshots. It never calls a HAL command, never imports an autopilot
client, and never bypasses ``SafetyKernel`` or ``MissionController``.

Existing SwarmController remains the only component allowed to submit a
validated command to a HAL backend.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from ..config import SafetyConfig
from ..controller import SwarmController
from ..core.models import MissionStatus
from ..cv.mission_event_adapter import MissionEventAdapter, MissionEventProposal
from ..cv.models import VisualEvent
from ..hybrid.transformation import TransformationInputs, TransformationStateMachine
from ..mesh.resilience import NetworkResilienceCoordinator, ResilienceReport
from ..swarm.cbba import CBBAEngine, proposals_to_allocation_result
from ..swarm.energy_reassignment import EnergyAdvice, EnergyReassignmentAdvisor
from ..swarm.task_allocator import AllocationResult
from ..ui.unified_gcs import UnifiedGCSState, build_unified_state
from ..unification.models import TransformationState


@dataclass
class UnifiedIntelligenceReport:
    """Deterministic set of proposals from one integration evaluation."""

    now_s: float
    allocation: Optional[AllocationResult] = None
    resilience: Optional[ResilienceReport] = None
    energy: Optional[EnergyAdvice] = None
    cv_proposals: list[MissionEventProposal] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "now_s": self.now_s,
            "allocation": self.allocation.to_dict() if self.allocation else None,
            "resilience": None
            if self.resilience is None
            else {
                "now_s": self.resilience.now_s,
                "heartbeats": len(self.resilience.heartbeats),
                "failures": [e.to_dict() for e in self.resilience.failures],
                "recommendations": [r.safe_state.value for r in self.resilience.recommendations],
                "network": {
                    "handoff_phase": self.resilience.network.handoff_phase,
                    "relay_recovery_times_s": list(
                        self.resilience.network.relay_recovery_times_s
                    ),
                    "mean_recovery_s": self.resilience.network.mean_recovery_s,
                },
            },
            "energy": self.energy.to_dict() if self.energy else None,
            "cv_proposals": [p.to_dict() for p in self.cv_proposals],
            "actions": list(self.actions),
        }


class UnifiedIntelligence:
    """Advisory integration layer owned by the Chief Systems Architect."""

    def __init__(self, controller: SwarmController) -> None:
        self.controller = controller
        safety: SafetyConfig = controller.app.safety
        self.cbba = CBBAEngine(
            reserve_fraction=safety.battery_reserve_fraction,
            observation_time_s=10.0,
        )
        self.energy = EnergyReassignmentAdvisor(safety)
        self.cv_adapter = MissionEventAdapter(controller)
        self.resilience = NetworkResilienceCoordinator(
            controller.fleet,
            controller.relays,
            heartbeat_timeout_s=safety.telemetry_stale_s,
        )
        self._transformers: dict[str, TransformationStateMachine] = {}

    def propose_allocation(self, now_s: Optional[float] = None) -> AllocationResult:
        """CBBA proposal converted to the existing AllocationResult shape."""
        now = self.controller.time_s if now_s is None else now_s
        pois = list(self.controller.fleet.pois.values())
        positions = dict(self.controller.fleet.poi_positions)
        current = dict(self.controller.mission.assignments)
        proposal = self.cbba.allocate(
            list(self.controller.fleet.uavs.values()),
            pois,
            task_positions=positions,
            current=current,
        )
        result = proposals_to_allocation_result(proposal)
        self.controller.audit.append(
            "unification.cbba_proposal",
            {"now_s": now, "proposal": proposal.to_dict()},
            now,
            actor="unification",
        )
        return result

    async def evaluate_resilience(self, now_s: Optional[float] = None) -> ResilienceReport:
        now = self.controller.time_s if now_s is None else now_s
        heartbeats = await self.controller.hal.heartbeats()
        report = self.resilience.evaluate(now, heartbeats)
        self.controller.audit.append(
            "unification.resilience_report",
            {
                "now_s": now,
                "heartbeats": len(report.heartbeats),
                "failures": [e.to_dict() for e in report.failures],
                "relay_decisions": [d.__dict__ for d in report.relay_decisions],
                "recommendations": [
                    {
                        "uav_id": r.uav_id,
                        "safe_state": r.safe_state.value,
                        "reason": r.reason,
                        "advisory_only": r.advisory_only,
                    }
                    for r in report.recommendations
                ],
                "recoveries": [r.__dict__ for r in report.recoveries],
                "network": report.network.__dict__,
            },
            now,
            actor="unification",
        )
        return report

    def advise_energy(self, now_s: Optional[float] = None) -> EnergyAdvice:
        now = self.controller.time_s if now_s is None else now_s
        current = dict(self.controller.mission.assignments)
        advice = self.energy.advise(
            self.controller.fleet,
            current,
            exclude_uav_ids=set(self.controller.relay_ids),
        )
        self.controller.audit.append(
            "unification.energy_advice",
            {"now_s": now, "advice": advice.to_dict()},
            now,
            actor="unification",
        )
        return advice

    def propose_from_cv(self, event: VisualEvent, now_s: Optional[float] = None) -> MissionEventProposal:
        now = self.controller.time_s if now_s is None else now_s
        return self.cv_adapter.propose(event, now)

    def gcs_state(self, now_s: Optional[float] = None) -> UnifiedGCSState:
        now = self.controller.time_s if now_s is None else now_s
        return build_unified_state(
            fleet=self.controller.fleet,
            metrics=self.controller.metrics,
            mesh=self.controller.mesh,
            relays=self.controller.relays,
            mission=self.controller.mission,
            cv_events=self.cv_adapter.proposals(),
            hal=self.controller.hal,
            app=self.controller.app,
            now_s=now,
        )

    def transformation_for(self, uav_id: str) -> TransformationStateMachine:
        if uav_id not in self._transformers:
            self._transformers[uav_id] = TransformationStateMachine(uav_id)
        return self._transformers[uav_id]

    def request_transformation(
        self,
        uav_id: str,
        target: TransformationState,
        inputs: TransformationInputs,
        now_s: Optional[float] = None,
    ) -> tuple[bool, dict]:
        now = self.controller.time_s if now_s is None else now_s
        accepted, status = self.transformation_for(uav_id).request(target, now, inputs)
        record = {
            "uav_id": uav_id,
            "target": target.value,
            "accepted": accepted,
            "status": status.model_dump(mode="json"),
        }
        self.controller.audit.append(
            "unification.transformation_proposal", record, now, actor="unification"
        )
        return accepted, record

    async def evaluate_all(
        self, now_s: Optional[float] = None, include_cv: Optional[list[VisualEvent]] = None
    ) -> UnifiedIntelligenceReport:
        """Run all advisory engines and return one deterministic report."""
        now = self.controller.time_s if now_s is None else now_s
        report = UnifiedIntelligenceReport(now_s=now)
        if self.controller.mission.status == MissionStatus.RUNNING:
            report.allocation = self.propose_allocation(now)
            report.energy = self.advise_energy(now)
            report.resilience = await self.evaluate_resilience(now)
        for event in include_cv or []:
            proposal = self.propose_from_cv(event, now)
            if proposal.accepted:
                report.cv_proposals.append(proposal)
        report.actions.append("all proposals require existing MissionController/SafetyKernel path")
        return report
