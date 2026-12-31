"""Energy-aware reassignment *advisor* for the swarm.

This module is deliberately advisory.  It never builds, signs, routes or
executes commands -- it only returns typed proposals that a caller (and, in
production, the SafetyKernel) may choose to act on.

The energy numbers come from the *existing* battery model
(:class:`~drone_os.core.models.BatteryModel`) and from
:class:`~drone_os.swarm.task_allocator.TaskAllocator`; no power curve or
reserve policy is re-implemented here.  In particular, return energy is always
computed with ``BatteryModel.estimate_return_wh``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Iterable, Mapping, Optional

from ..config import SafetyConfig
from ..core.fleet_state import FleetState
from ..core.models import BatteryModel, FlightMode, UAVState, Vec3
from .task_allocator import AllocationResult, TaskAllocator

__all__ = [
    "EnergyStatus",
    "EnergyAssessment",
    "ReassignmentProposal",
    "RTBRecommendation",
    "EnergyAdvice",
    "EnergyReassignmentAdvisor",
]


class EnergyStatus(str, Enum):
    """Energy state of a UAV relative to its emergency reserve policy."""

    FEASIBLE = "feasible"
    MARGINAL = "marginal"
    INFEASIBLE = "infeasible"


@dataclass(frozen=True)
class EnergyAssessment:
    """Typed, immutable energy assessment for a single UAV."""

    uav_id: str
    status: EnergyStatus
    reason: str
    remaining_wh: float
    reserve_wh: float
    # Conservative energy to fly home from the current position.
    return_wh: float
    return_margin_wh: float
    poi_id: Optional[str] = None
    # Full go-observe-return energy for the assigned task (None when idle).
    mission_energy_wh: Optional[float] = None
    mission_margin_wh: Optional[float] = None

    def to_dict(self) -> dict:
        return {
            "uav_id": self.uav_id,
            "status": self.status.value,
            "reason": self.reason,
            "remaining_wh": round(self.remaining_wh, 3),
            "reserve_wh": round(self.reserve_wh, 3),
            "return_wh": round(self.return_wh, 3),
            "return_margin_wh": round(self.return_margin_wh, 3),
            "poi_id": self.poi_id,
            "mission_energy_wh": (
                None if self.mission_energy_wh is None else round(self.mission_energy_wh, 3)
            ),
            "mission_margin_wh": (
                None if self.mission_margin_wh is None else round(self.mission_margin_wh, 3)
            ),
        }


@dataclass(frozen=True)
class ReassignmentProposal:
    """Suggestion to move one PoI from a struggling UAV to a capable one."""

    poi_id: str
    from_uav_id: str
    to_uav_id: str
    from_status: EnergyStatus
    from_mission_margin_wh: float
    target_headroom_wh: float
    reason: str

    def to_dict(self) -> dict:
        return {
            "poi_id": self.poi_id,
            "from_uav_id": self.from_uav_id,
            "to_uav_id": self.to_uav_id,
            "from_status": self.from_status.value,
            "from_mission_margin_wh": round(self.from_mission_margin_wh, 3),
            "target_headroom_wh": round(self.target_headroom_wh, 3),
            "reason": self.reason,
        }


@dataclass(frozen=True)
class RTBRecommendation:
    """Battery-aware return-to-base *recommendation* with explicit evidence."""

    uav_id: str
    status: EnergyStatus
    reason: str
    remaining_wh: float
    reserve_wh: float
    return_wh: float
    return_margin_wh: float
    mission_energy_wh: float
    mission_margin_wh: float
    deficit_wh: float

    def evidence(self) -> dict[str, float]:
        """The concrete numbers that justify this recommendation."""
        return {
            "remaining_wh": round(self.remaining_wh, 3),
            "reserve_wh": round(self.reserve_wh, 3),
            "return_wh": round(self.return_wh, 3),
            "return_margin_wh": round(self.return_margin_wh, 3),
            "mission_energy_wh": round(self.mission_energy_wh, 3),
            "mission_margin_wh": round(self.mission_margin_wh, 3),
            "deficit_wh": round(self.deficit_wh, 3),
        }

    def to_dict(self) -> dict:
        return {
            "uav_id": self.uav_id,
            "status": self.status.value,
            "reason": self.reason,
            "evidence": self.evidence(),
        }


@dataclass(frozen=True)
class EnergyAdvice:
    """Complete, deterministic advisory output -- proposals, never commands."""

    assessments: tuple[EnergyAssessment, ...] = ()
    reassignments: tuple[ReassignmentProposal, ...] = ()
    rtb_recommendations: tuple[RTBRecommendation, ...] = ()

    def to_dict(self) -> dict:
        return {
            "assessments": [a.to_dict() for a in self.assessments],
            "reassignments": [p.to_dict() for p in self.reassignments],
            "rtb_recommendations": [r.to_dict() for r in self.rtb_recommendations],
        }


class EnergyReassignmentAdvisor:
    """Classify UAV energy state and propose task reassignment / RTB.

    Parameters mirror :class:`TaskAllocator` so the two agree on reserve and
    observation time.  All decisions derived here are pure functions of the
    supplied state and are stable across repeated calls.
    """

    def __init__(
        self,
        safety: SafetyConfig,
        reserve_fraction: Optional[float] = None,
        observation_time_s: float = 10.0,
    ) -> None:
        self.safety = safety
        self.reserve_fraction = (
            safety.battery_reserve_fraction
            if reserve_fraction is None
            else reserve_fraction
        )
        self.observation_time_s = observation_time_s
        # Reuse the allocator's proven energy/reserve helpers rather than
        # duplicating the battery model or the reserve policy.
        self._allocator = TaskAllocator(
            safety,
            reserve_fraction=reserve_fraction,
            observation_time_s=observation_time_s,
        )

    # -- energy helpers ---------------------------------------------------

    def reserve_wh(self, uav: UAVState) -> float:
        """Emergency reserve that must remain after any manoeuvre."""
        return self._allocator.reserve_wh(uav)

    def return_energy_wh(self, uav: UAVState, from_pos: Optional[Vec3] = None) -> float:
        """Energy to fly home, using the shared BatteryModel estimate."""
        bm: BatteryModel = uav.battery_model
        speed = uav.spec.cruise_speed_mps
        return bm.estimate_return_wh(
            uav.position if from_pos is None else from_pos,
            uav.home,
            speed,
        )

    def mission_energy_wh(self, uav: UAVState, poi_pos: Vec3) -> float:
        """Full go-observe-return energy for a PoI (delegated to allocator)."""
        return self._allocator.estimate_mission_energy(uav, poi_pos)

    # -- classification ---------------------------------------------------

    def classify(
        self,
        uav: UAVState,
        poi_pos: Optional[Vec3] = None,
        poi_id: Optional[str] = None,
    ) -> EnergyAssessment:
        """Classify a UAV as feasible / marginal / infeasible.

        ``feasible``  -- can complete the assigned task (or at least return)
                         while keeping the emergency reserve.
        ``marginal``  -- can still return home with the reserve, but cannot
                         complete the assigned task; the task should be shed.
        ``infeasible`` -- cannot return home while keeping the reserve (or the
                         battery is already at/below reserve).
        """
        remaining = uav.battery.remaining_wh
        reserve = self.reserve_wh(uav)
        return_wh = self.return_energy_wh(uav)
        return_margin = remaining - reserve - return_wh

        mission_energy: Optional[float] = None
        mission_margin: Optional[float] = None
        if poi_pos is not None:
            mission_energy = self.mission_energy_wh(uav, poi_pos)
            mission_margin = remaining - reserve - mission_energy

        if remaining <= reserve:
            status = EnergyStatus.INFEASIBLE
            reason = "battery at or below emergency reserve"
        elif return_margin < 0.0:
            status = EnergyStatus.INFEASIBLE
            reason = "insufficient energy to return to base while keeping reserve"
        elif mission_margin is not None and mission_margin < 0.0:
            status = EnergyStatus.MARGINAL
            reason = "cannot complete assigned task with reserve; still able to return to base"
        else:
            status = EnergyStatus.FEASIBLE
            if mission_margin is not None:
                reason = "can complete assigned task and return while keeping reserve"
            else:
                reason = "can return to base while keeping reserve"

        return EnergyAssessment(
            uav_id=uav.uav_id,
            status=status,
            reason=reason,
            remaining_wh=remaining,
            reserve_wh=reserve,
            return_wh=return_wh,
            return_margin_wh=return_margin,
            poi_id=poi_id,
            mission_energy_wh=mission_energy,
            mission_margin_wh=mission_margin,
        )

    # -- advisory output --------------------------------------------------

    @staticmethod
    def _eligible_target(uav: UAVState) -> bool:
        """A reassignment target must be able to fly a mission."""
        return uav.mode not in (FlightMode.FAULT, FlightMode.CHARGING) and not uav.charging

    def _rtb(self, assessment: EnergyAssessment) -> RTBRecommendation:
        reference = (
            assessment.mission_energy_wh
            if assessment.mission_energy_wh is not None
            else assessment.return_wh
        )
        deficit = max(
            0.0,
            assessment.reserve_wh + reference - assessment.remaining_wh,
        )
        return RTBRecommendation(
            uav_id=assessment.uav_id,
            status=assessment.status,
            reason=assessment.reason,
            remaining_wh=assessment.remaining_wh,
            reserve_wh=assessment.reserve_wh,
            return_wh=assessment.return_wh,
            return_margin_wh=assessment.return_margin_wh,
            mission_energy_wh=(
                0.0 if assessment.mission_energy_wh is None else assessment.mission_energy_wh
            ),
            mission_margin_wh=(
                0.0 if assessment.mission_margin_wh is None else assessment.mission_margin_wh
            ),
            deficit_wh=deficit,
        )

    def advise(
        self,
        fleet: FleetState,
        current: Optional[Mapping[str, str]] = None,
        *,
        exclude_uav_ids: Iterable[str] = (),
    ) -> EnergyAdvice:
        """Produce a deterministic :class:`EnergyAdvice` for the fleet.

        ``current`` maps UAV ids to their assigned PoI ids.  When omitted the
        UAV's own ``assigned_poi`` is used.  ``exclude_uav_ids`` (e.g. relay
        UAVs) are still assessed, but are never proposed as targets.
        """
        current = {} if current is None else current
        excluded = set(exclude_uav_ids)

        # Effective task assignment per UAV, resolved deterministically.
        effective: dict[str, str] = {}
        for uav_id in sorted(fleet.uavs):
            poi_id = current.get(uav_id) or fleet.uavs[uav_id].assigned_poi
            if poi_id:
                effective[uav_id] = poi_id

        assessments: list[EnergyAssessment] = []
        for uav_id in sorted(fleet.uavs):
            uav = fleet.uavs[uav_id]
            poi_id = effective.get(uav_id)
            poi_pos = fleet.poi_positions.get(poi_id) if poi_id is not None else None
            assessments.append(self.classify(uav, poi_pos, poi_id))
        assessment_by_id = {a.uav_id: a for a in assessments}

        # RTB advice for any UAV that should not continue its current mission.
        rtb_recommendations = tuple(
            self._rtb(a)
            for a in assessments
            if a.status in (EnergyStatus.MARGINAL, EnergyStatus.INFEASIBLE)
        )

        # Candidate targets: feasible, not excluded, and able to fly.
        candidate_ids = [
            a.uav_id
            for a in assessments
            if a.status is EnergyStatus.FEASIBLE
            and a.uav_id not in excluded
            and self._eligible_target(fleet.uavs[a.uav_id])
        ]

        reassignments: list[ReassignmentProposal] = []
        for source in assessments:
            if source.status not in (EnergyStatus.MARGINAL, EnergyStatus.INFEASIBLE):
                continue
            poi_id = source.poi_id
            if poi_id is None or poi_id not in fleet.poi_positions:
                continue
            if source.mission_margin_wh is None:
                continue
            new_pos = fleet.poi_positions[poi_id]

            best: Optional[tuple[float, str]] = None  # (headroom, uav_id)
            for target_id in candidate_ids:
                if target_id == source.uav_id:
                    continue
                target = fleet.uavs[target_id]
                target_assessment = assessment_by_id[target_id]
                extra = self.mission_energy_wh(target, new_pos)
                existing = (
                    0.0
                    if target_assessment.mission_energy_wh is None
                    else target_assessment.mission_energy_wh
                )
                headroom = (
                    target.battery.remaining_wh
                    - self.reserve_wh(target)
                    - existing
                    - extra
                )
                if headroom < 0.0:
                    continue
                key = (headroom, target_id)
                if best is None or (-key[0], key[1]) < (-best[0], best[1]):
                    best = key

            if best is None:
                continue
            headroom, target_id = best
            reassignments.append(
                ReassignmentProposal(
                    poi_id=poi_id,
                    from_uav_id=source.uav_id,
                    to_uav_id=target_id,
                    from_status=source.status,
                    from_mission_margin_wh=source.mission_margin_wh,
                    target_headroom_wh=headroom,
                    reason=(
                        f"{source.uav_id} is {source.status.value} "
                        f"(task margin {source.mission_margin_wh:.1f} Wh); "
                        f"{target_id} has {headroom:.1f} Wh headroom"
                    ),
                )
            )

        return EnergyAdvice(
            assessments=tuple(assessments),
            reassignments=tuple(reassignments),
            rtb_recommendations=rtb_recommendations,
        )

    def advise_allocation(
        self,
        fleet: FleetState,
        allocation: AllocationResult,
        *,
        exclude_uav_ids: Iterable[str] = (),
    ) -> EnergyAdvice:
        """Convenience adapter for a TaskAllocator :class:`AllocationResult`."""
        current = {uid: a.poi_id for uid, a in allocation.assignments.items()}
        return self.advise(fleet, current, exclude_uav_ids=exclude_uav_ids)
