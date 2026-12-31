"""Integrated Marine Ground Control Station software service.

Read-only telemetry/status plus mission planning and command-authorization
interfaces.  A provenance gate prevents simulated vehicle views from being
represented as live hardware connections: ``LIVE_HARDWARE`` is rejected while
no physical transport/device binding exists.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable

from ss_droneos.gcs.model import NO_ENDPOINT

from .events import MarineEventBus, MarineEventKind
from .gcs import MarineGCSView
from .mission import MarineMissionManager, MarineMissionPlan, MissionStep
from .safety import MarinePermission
from .types import MarineVehicleType

HARDWARE_GATE_REASON = (
    "LIVE_HARDWARE connection NOT_IMPLEMENTED: no physical transport, device binding "
    "or hardware qualification exists in this software subsystem."
)


class ConnectionProvenance(str, Enum):
    SIMULATED = "SIMULATED"
    REPLAY = "REPLAY"
    LIVE_HARDWARE = "LIVE_HARDWARE"
    UNKNOWN = "UNKNOWN"


@dataclass
class GCSSession:
    vehicle_id: str
    provenance: ConnectionProvenance
    connected_at_s: float
    last_heartbeat_s: float
    connected: bool = True
    reconnect_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "vehicle_id": self.vehicle_id,
            "provenance": self.provenance.value,
            "connected": self.connected,
            "connected_at_s": self.connected_at_s,
            "last_heartbeat_s": self.last_heartbeat_s,
            "reconnect_count": self.reconnect_count,
            "is_live_hardware": self.provenance is ConnectionProvenance.LIVE_HARDWARE and self.connected,
        }


class MarineGCSService:
    """Marine GCS session, discovery, provenance, mission and log service."""

    def __init__(self, plugin: Any, *, clock: Callable[[], float] | None = None) -> None:
        self.plugin = plugin
        self._clock = clock or (plugin._clock if hasattr(plugin, "_clock") else time.time)
        self.view = MarineGCSView(plugin)
        self.events: MarineEventBus = getattr(plugin, "events", MarineEventBus())
        self._sessions: dict[str, GCSSession] = {}

    def _now(self) -> float:
        return float(self._clock())

    def discover_vehicles(self) -> tuple[dict[str, Any], ...]:
        registry = getattr(self.plugin, "marine_registry", None)
        if registry is None:
            return ()
        return [descriptor.to_dict() for descriptor in registry.list()]

    def connect(
        self,
        vehicle_id: str,
        *,
        provenance: ConnectionProvenance | str = ConnectionProvenance.SIMULATED,
        now_s: float | None = None,
    ) -> GCSSession:
        kind = ConnectionProvenance(provenance)
        if kind is ConnectionProvenance.LIVE_HARDWARE:
            self.events.emit(
                MarineEventKind.GCS_CONNECTION,
                vehicle_id=vehicle_id, detail=HARDWARE_GATE_REASON, severity="ERROR",
                payload={"provenance": kind.value, "accepted": False},
            )
            raise PermissionError(HARDWARE_GATE_REASON)
        now = self._now() if now_s is None else float(now_s)
        existing = self._sessions.get(vehicle_id)
        if existing is not None and existing.connected:
            existing.last_heartbeat_s = now
            return existing
        reconnect = existing.reconnect_count + 1 if existing else 0
        session = GCSSession(vehicle_id, kind, now, now, connected=True, reconnect_count=reconnect)
        self._sessions[vehicle_id] = session
        self.events.emit(
            MarineEventKind.GCS_CONNECTION, vehicle_id=vehicle_id,
            detail=f"{kind.value} session connected ({'reconnect' if reconnect else 'initial'})",
            payload=session.to_dict(),
        )
        return session

    def disconnect(self, vehicle_id: str, *, now_s: float | None = None) -> bool:
        session = self._sessions.get(vehicle_id)
        if session is None:
            return False
        session.connected = False
        session.last_heartbeat_s = self._now() if now_s is None else float(now_s)
        self.events.emit(
            MarineEventKind.GCS_CONNECTION, vehicle_id=vehicle_id,
            detail="session disconnected", payload=session.to_dict(),
        )
        return True

    def reconnect(
        self,
        vehicle_id: str,
        *,
        provenance: ConnectionProvenance | str = ConnectionProvenance.SIMULATED,
        now_s: float | None = None,
    ) -> GCSSession:
        self.disconnect(vehicle_id, now_s=now_s)
        return self.connect(vehicle_id, provenance=provenance, now_s=now_s)

    def heartbeat(self, vehicle_id: str, *, now_s: float | None = None) -> bool:
        session = self._sessions.get(vehicle_id)
        if session is None or not session.connected:
            return False
        session.last_heartbeat_s = self._now() if now_s is None else float(now_s)
        return True

    def status(self, vehicle_id: str) -> dict[str, Any]:
        base = self.view.view(vehicle_id)
        session = self._sessions.get(vehicle_id)
        base["connection"] = session.to_dict() if session else {
            "vehicle_id": vehicle_id, "provenance": "UNKNOWN",
            "connected": False, "is_live_hardware": False,
        }
        base["hardware_claim"] = False
        base["command_endpoint"] = NO_ENDPOINT
        return base

    def snapshot(self) -> dict[str, Any]:
        for vid in self.plugin.vehicle_ids():
            if vid not in self._sessions:
                self.connect(vid)
        return {
            "simulated": True,
            "source": "SIMULATED",
            "hardware_claim": False,
            "simulated_only": True,
            "command_endpoint": NO_ENDPOINT,
            "hardware_gate": HARDWARE_GATE_REASON,
            "vehicles": {vid: self.status(vid) for vid in self.plugin.vehicle_ids()},
            "discovered": self.discover_vehicles(),
            "event_log": self.event_log(limit=20),
            "sessions": {vid: s.to_dict() for vid, s in sorted(self._sessions.items())},
        }

    def plan_mission(
        self,
        mission_id: str,
        vehicle_type: MarineVehicleType | str,
        steps: tuple[MissionStep, ...] | list[MissionStep],
        *,
        battery_reserve_pct: float | None = None,
        configured_depth_limit_m: float | None = None,
    ) -> dict[str, Any]:
        plan = MarineMissionPlan(
            mission_id=mission_id,
            vehicle_type=MarineVehicleType(vehicle_type),
            steps=tuple(steps),
            battery_reserve_pct=battery_reserve_pct,
            configured_depth_limit_m=configured_depth_limit_m,
        )
        status = self.plugin.missions.create(plan)
        self.events.emit(
            MarineEventKind.MISSION_TRANSITION,
            detail=f"mission {mission_id} planned for {plan.vehicle_type.value}",
            payload=status.to_dict(),
        )
        return status.to_dict()

    def mission_status(self, mission_id: str) -> dict[str, Any]:
        return self.plugin.missions.status(mission_id).to_dict()

    def authorize_command(self, session: Any, permission: MarinePermission | str) -> dict[str, Any]:
        wanted = MarinePermission(permission)
        result = self.plugin.security.authorize(session, wanted)
        self.events.emit(
            MarineEventKind.SAFETY_ALARM if not result.ok else MarineEventKind.VEHICLE_STATE,
            detail=result.detail or "command authorized",
            severity="WARN" if not result.ok else "INFO",
            payload=result.to_dict(),
        )
        return result.to_dict()

    def event_log(self, limit: int = 50) -> list[dict[str, Any]]:
        return [event.to_dict() for event in list(self.events.history())[-limit:]]

    def diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "hardware_claim": False,
            "hardware_gate": HARDWARE_GATE_REASON,
            "sessions": len(self._sessions),
            "connected": sum(s.connected for s in self._sessions.values()),
            "events": self.events.diagnostics(),
        }


__all__ = [
    "ConnectionProvenance",
    "GCSSession",
    "HARDWARE_GATE_REASON",
    "MarineGCSService",
]
