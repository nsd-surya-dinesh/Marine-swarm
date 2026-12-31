"""Independent network-resilience coordinator.

This module watches *genuine* heartbeat timestamps, reports typed failure
events, recommends advisory safe states, and delegates all mesh-relay restoration
to the existing :class:`~drone_os.mesh.relay_manager.RelayManager`.  It never
duplicates relay logic and never issues a flight command: every recommendation
is advisory and must still be authorised by the SafetyKernel.

The coordinator is deterministic: UAVs are processed in sorted id order, every
emitted collection is a tuple in that order, and no wall-clock or random source
is consulted.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Optional

from ..core.fleet_state import FleetState
from ..core.models import FaultEvent, FaultKind, Severity
from .relay_manager import RelayDecision, RelayManager
from .routing import BASE_NODE


class SafeState(str, Enum):
    """Advisory safe-state label.  This is *not* a flight command."""

    CONTINUE = "continue"
    HOLD = "hold"
    RTL = "rtl"
    LAND = "land"


@dataclass(frozen=True)
class HeartbeatStatus:
    """Heartbeat evaluation for one UAV, from its genuine last timestamp."""

    uav_id: str
    last_timestamp_s: float
    age_s: float
    timed_out: bool


@dataclass(frozen=True)
class SafeStateRecommendation:
    """An advisory safe-state suggestion; the controller/SafetyKernel decides."""

    uav_id: str
    safe_state: SafeState
    reason: str
    advisory_only: bool = True


@dataclass(frozen=True)
class RecoveryRecord:
    """A recorded heartbeat recovery, with the real times involved."""

    uav_id: str
    failed_at_s: float
    recovered_at_s: float
    duration_s: float


@dataclass(frozen=True)
class NetworkRecoveryState:
    """Snapshot of recovery state, including RelayManager's recorded times."""

    handoff_phase: Optional[str]
    relay_recovery_times_s: tuple[float, ...]
    heartbeat_recoveries: tuple[RecoveryRecord, ...]
    mean_recovery_s: Optional[float]


@dataclass(frozen=True)
class ResilienceReport:
    """Immutable result of one resilience evaluation tick."""

    now_s: float
    heartbeats: tuple[HeartbeatStatus, ...]
    failures: tuple[FaultEvent, ...]
    relay_decisions: tuple[RelayDecision, ...]
    recommendations: tuple[SafeStateRecommendation, ...]
    recoveries: tuple[RecoveryRecord, ...]
    network: NetworkRecoveryState


def _format_age(age_s: float) -> str:
    return "inf" if math.isinf(age_s) else f"{age_s:.1f}s"


class NetworkResilienceCoordinator:
    """Coordinates heartbeat health, failures and relay-based restoration.

    Relay behaviour is entirely owned by the injected :class:`RelayManager`:
    this class only prepares its inputs and forwards its :meth:`update` result.
    """

    def __init__(
        self,
        fleet: FleetState,
        relays: RelayManager,
        heartbeat_timeout_s: float = 6.0,
        startup_grace_s: float = 3.0,
    ) -> None:
        self.fleet = fleet
        self.relays = relays
        self.heartbeat_timeout_s = heartbeat_timeout_s
        self.startup_grace_s = startup_grace_s
        self._active: set[tuple[str, FaultKind]] = set()
        self._failed_since: dict[str, float] = {}
        self.events: list[FaultEvent] = []
        self.recovery_records: list[RecoveryRecord] = []

    # -- evaluation -------------------------------------------------------

    def heartbeat_statuses(
        self, now_s: float, hal_heartbeats: Optional[dict[str, float]] = None
    ) -> list[HeartbeatStatus]:
        """Evaluate heartbeat ages from genuine fleet/HAL timestamps only.

        The latest of the authoritative fleet timestamp and the HAL timestamp is
        used, so a fresh HAL heartbeat can keep a UAV healthy and a stale one
        can never be hidden.  A node with no timestamp at all is only flagged
        once the startup grace period has elapsed.
        """
        hal = hal_heartbeats or {}
        statuses: list[HeartbeatStatus] = []
        for uid in self.fleet.uav_ids():  # sorted by FleetState
            latest = max(self.fleet.uav(uid).last_heartbeat_s, hal.get(uid, -math.inf))
            if math.isfinite(latest):
                age_s = max(0.0, now_s - latest)
            else:
                age_s = math.inf
            timed_out = age_s > self.heartbeat_timeout_s and (
                math.isfinite(latest) or now_s > self.startup_grace_s
            )
            statuses.append(HeartbeatStatus(uid, latest, age_s, timed_out))
        return statuses

    def evaluate(
        self, now_s: float, hal_heartbeats: Optional[dict[str, float]] = None
    ) -> ResilienceReport:
        """Run one deterministic resilience tick and return an immutable report."""
        statuses = self.heartbeat_statuses(now_s, hal_heartbeats)
        failures = self._detect_failures(statuses, now_s)
        recoveries = self._detect_recoveries(statuses, now_s)

        # Delegate every relay decision to the existing RelayManager.
        positions, healthy, available = self._relay_inputs(statuses)
        decisions = self.relays.update(positions, healthy, now_s, available)

        handoff = self.relays.handoff
        network = NetworkRecoveryState(
            handoff_phase=handoff.phase if handoff else None,
            relay_recovery_times_s=tuple(self.relays.recovery_times_s),
            heartbeat_recoveries=tuple(self.recovery_records),
            mean_recovery_s=self._mean_recovery_s(),
        )
        return ResilienceReport(
            now_s=now_s,
            heartbeats=tuple(statuses),
            failures=tuple(failures),
            relay_decisions=tuple(decisions),
            recommendations=tuple(self._recommendations(statuses)),
            recoveries=tuple(recoveries),
            network=network,
        )

    # -- detection --------------------------------------------------------

    def _detect_failures(
        self, statuses: list[HeartbeatStatus], now_s: float
    ) -> list[FaultEvent]:
        current: set[tuple[str, FaultKind]] = set()
        for status in statuses:
            if not status.timed_out:
                continue
            uav = self.fleet.uav(status.uav_id)
            kind = (
                FaultKind.COMM_LOST
                if not uav.route_to_base
                else FaultKind.HEARTBEAT_LOST
            )
            current.add((status.uav_id, kind))
            if uav.spec.role.value == "relay":
                current.add((status.uav_id, FaultKind.RELAY_LOST))

        new_keys = current - self._active
        self._active = current
        age_by_id = {s.uav_id: s.age_s for s in statuses}
        events: list[FaultEvent] = []
        for uid, kind in sorted(new_keys, key=lambda key: (key[0], key[1].value)):
            severity = Severity.CRITICAL if kind == FaultKind.COMM_LOST else Severity.WARNING
            uav = self.fleet.uav(uid)
            detail = (
                f"heartbeat age {_format_age(age_by_id[uid])}, "
                f"link quality {uav.link_quality:.2f}"
            )
            event = FaultEvent(uid, kind, severity, now_s, detail)
            events.append(event)
            self.events.append(event)
        return events

    def _detect_recoveries(
        self, statuses: list[HeartbeatStatus], now_s: float
    ) -> list[RecoveryRecord]:
        fresh = {s.uav_id for s in statuses if not s.timed_out}
        records: list[RecoveryRecord] = []
        for uid in sorted(set(self._failed_since) & fresh):
            failed_at_s = self._failed_since.pop(uid)
            record = RecoveryRecord(uid, failed_at_s, now_s, now_s - failed_at_s)
            records.append(record)
            self.recovery_records.append(record)
        for status in statuses:
            if status.timed_out and status.uav_id not in self._failed_since:
                self._failed_since[status.uav_id] = now_s
        return records

    # -- relay delegation -------------------------------------------------

    def _relay_inputs(
        self, statuses: list[HeartbeatStatus]
    ) -> tuple[dict, set[str], set[str]]:
        positions = {BASE_NODE: self.fleet.base_enu}
        healthy_ids: list[str] = []
        for status in statuses:
            positions[status.uav_id] = self.fleet.uav(status.uav_id).position
            if not status.timed_out:
                healthy_ids.append(status.uav_id)
        healthy = {BASE_NODE, *healthy_ids}
        available = {
            uid
            for uid in self.relays.relay_ids
            if uid in healthy
            and uid in self.fleet.uavs
            and self.fleet.uav(uid).mode.value not in ("fault", "charging")
        }
        return positions, healthy, available

    # -- advisory output --------------------------------------------------

    def _recommendations(
        self, statuses: list[HeartbeatStatus]
    ) -> list[SafeStateRecommendation]:
        recommendations: list[SafeStateRecommendation] = []
        for status in statuses:
            uav = self.fleet.uav(status.uav_id)
            if not status.timed_out:
                recommendation = SafeStateRecommendation(
                    status.uav_id, SafeState.CONTINUE, "heartbeat within timeout"
                )
            elif uav.spec.role.value == "relay":
                recommendation = SafeStateRecommendation(
                    status.uav_id,
                    SafeState.HOLD,
                    "relay heartbeat lost; restoration delegated to RelayManager",
                )
            elif not uav.route_to_base:
                recommendation = SafeStateRecommendation(
                    status.uav_id,
                    SafeState.RTL,
                    "communication lost; advisory return-to-base, requires "
                    "SafetyKernel authorisation",
                )
            else:
                recommendation = SafeStateRecommendation(
                    status.uav_id,
                    SafeState.HOLD,
                    "stale heartbeat; advisory hold pending verification",
                )
            recommendations.append(recommendation)
        return recommendations

    def _mean_recovery_s(self) -> Optional[float]:
        samples = list(self.relays.recovery_times_s) + [
            record.duration_s for record in self.recovery_records
        ]
        return sum(samples) / len(samples) if samples else None

    def summary(self) -> dict:
        return {
            "fault_events": len(self.events),
            "active_failures": len(self._active),
            "recovery_records": len(self.recovery_records),
            "relays": self.relays.summary(),
        }
