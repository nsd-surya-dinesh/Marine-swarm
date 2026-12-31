"""Read-only GCS snapshot model.

A snapshot is a frozen collection of *observations* produced by
``gcs.service.GCSService`` from injected registries, an event bus and a mission
service.  It exposes no commands, no endpoints and no server: ``command_endpoint``
and ``server`` are literal ``"NONE"``.  Telemetry source labels are reported as
supplied by injected evidence; this model never upgrades them to a hardware or
Mission-Planner-originated ARM claim.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

SCHEMA_VERSION = "1.0"
NO_ENDPOINT = "NONE"
NO_HARDWARE_CLAIM = "Source labels are reported by injected evidence only; no hardware or MP-originated ARM claim."


def _as_dict(value: Any) -> Any:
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
class PluginView:
    name: str
    version: str = ""
    domain: str = "UNKNOWN"
    capabilities: tuple[str, ...] = ()
    lifecycle_state: str = "UNKNOWN"
    health: str = "UNKNOWN"
    connected: bool = False
    simulated: bool | None = None
    supported_vehicle_types: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "domain": self.domain,
            "capabilities": list(self.capabilities),
            "lifecycle_state": self.lifecycle_state,
            "health": self.health,
            "connected": self.connected,
            "simulated": self.simulated,
            "supported_vehicle_types": list(self.supported_vehicle_types),
        }


@dataclass(frozen=True)
class TelemetryView:
    timestamp: float = 0.0
    source: str = "UNKNOWN"
    domain: str = "UNKNOWN"
    vehicle_id: str = ""
    operating_mode: str = "UNKNOWN"
    health: str = "UNKNOWN"
    connection_state: str = "UNKNOWN"
    x: float | None = None
    y: float | None = None
    z: float | None = None
    heading: float | None = None
    ground_speed: float | None = None
    altitude: float | None = None
    battery_pct: float | None = None
    safety_state: str = "UNKNOWN"
    clutch_state: str = "UNKNOWN"
    transformation_state: str = "UNKNOWN"

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "source": self.source,
            "domain": self.domain,
            "vehicle_id": self.vehicle_id,
            "operating_mode": self.operating_mode,
            "health": self.health,
            "connection_state": self.connection_state,
            "x": self.x,
            "y": self.y,
            "z": self.z,
            "heading": self.heading,
            "ground_speed": self.ground_speed,
            "altitude": self.altitude,
            "battery_pct": self.battery_pct,
            "safety_state": self.safety_state,
            "clutch_state": self.clutch_state,
            "transformation_state": self.transformation_state,
        }


@dataclass(frozen=True)
class VehicleView:
    vehicle_id: str
    modes: tuple[str, ...] = ()
    operating_mode: str = "UNKNOWN"
    source: str = "UNKNOWN"
    connection_health: str = "UNKNOWN"
    connected: bool = False
    health: str = "UNKNOWN"
    telemetry: TelemetryView | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "vehicle_id": self.vehicle_id,
            "modes": list(self.modes),
            "operating_mode": self.operating_mode,
            "source": self.source,
            "connection_health": self.connection_health,
            "connected": self.connected,
            "health": self.health,
            "telemetry": _as_dict(self.telemetry) if self.telemetry is not None else None,
        }


@dataclass(frozen=True)
class DomainView:
    name: str
    capabilities: tuple[str, ...] = ()
    plugins: tuple[str, ...] = ()
    vehicles: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "capabilities": list(self.capabilities),
            "plugins": list(self.plugins),
            "vehicles": list(self.vehicles),
        }


@dataclass(frozen=True)
class SourceView:
    """Explicit telemetry-source separation (no source is invented)."""

    label: str = "UNKNOWN"
    telemetry_sources: tuple[str, ...] = ()
    simulated_only: bool = False
    hardware_claim: bool = False
    note: str = NO_HARDWARE_CLAIM

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "telemetry_sources": list(self.telemetry_sources),
            "simulated_only": self.simulated_only,
            "hardware_claim": self.hardware_claim,
            "note": self.note,
        }


@dataclass(frozen=True)
class ConnectionView:
    plugins_connected: int = 0
    plugins_total: int = 0
    vehicles_connected: int = 0
    vehicles_total: int = 0
    bus_available: bool = False
    overall: str = "UNKNOWN"

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugins_connected": self.plugins_connected,
            "plugins_total": self.plugins_total,
            "vehicles_connected": self.vehicles_connected,
            "vehicles_total": self.vehicles_total,
            "bus_available": self.bus_available,
            "overall": self.overall,
        }


@dataclass(frozen=True)
class MissionStatusView:
    mission_id: str = ""
    state: str = "UNKNOWN"
    assigned_vehicle: str = ""
    abort_reason: str = ""
    failure_reason: str = ""
    event_count: int = 0
    report_available: bool = False
    telemetry_summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mission_id": self.mission_id,
            "state": self.state,
            "assigned_vehicle": self.assigned_vehicle,
            "abort_reason": self.abort_reason,
            "failure_reason": self.failure_reason,
            "event_count": self.event_count,
            "report_available": self.report_available,
            "telemetry_summary": _as_dict(self.telemetry_summary),
        }


@dataclass(frozen=True)
class SafetyView:
    estop: bool = False
    safety_state: str = "UNKNOWN"
    faults: tuple[str, ...] = ()
    command_endpoint: str = NO_ENDPOINT
    server: str = NO_ENDPOINT
    note: str = "Read-only GCS service: no command endpoint and no server in the service layer."

    def to_dict(self) -> dict[str, Any]:
        return {
            "estop": self.estop,
            "safety_state": self.safety_state,
            "faults": list(self.faults),
            "command_endpoint": self.command_endpoint,
            "server": self.server,
            "note": self.note,
        }


@dataclass(frozen=True)
class GCSSnapshot:
    """Deterministic, JSON-serialisable aggregate of read-only observations."""

    schema_version: str = SCHEMA_VERSION
    generated_at_s: float = 0.0
    plugins: tuple[PluginView, ...] = ()
    vehicles: tuple[VehicleView, ...] = ()
    domains: dict[str, DomainView] = field(default_factory=dict)
    modes: tuple[str, ...] = ()
    source: SourceView = field(default_factory=SourceView)
    connection: ConnectionView = field(default_factory=ConnectionView)
    telemetry: tuple[TelemetryView, ...] = ()
    mission: MissionStatusView = field(default_factory=MissionStatusView)
    faults: tuple[str, ...] = ()
    safety: SafetyView = field(default_factory=SafetyView)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "generated_at_s": self.generated_at_s,
            "plugins": _as_dict(self.plugins),
            "vehicles": _as_dict(self.vehicles),
            "domains": _as_dict(self.domains),
            "modes": list(self.modes),
            "source": _as_dict(self.source),
            "connection": _as_dict(self.connection),
            "telemetry": _as_dict(self.telemetry),
            "mission": _as_dict(self.mission),
            "faults": list(self.faults),
            "safety": _as_dict(self.safety),
        }


__all__ = [
    "SCHEMA_VERSION",
    "ConnectionView",
    "DomainView",
    "GCSSnapshot",
    "MissionStatusView",
    "PluginView",
    "SafetyView",
    "SourceView",
    "TelemetryView",
    "VehicleView",
]
