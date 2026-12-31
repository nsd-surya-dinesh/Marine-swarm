"""Shared Marine Domain vocabulary and capability profiles.

Everything in this package is a software interface or deterministic simulation.
No marine hardware, depth rating, thruster count, sensor accuracy, tether
specification, link budget or operating limit is assumed.  Values that are not
configured are ``None`` / ``UNKNOWN`` and must never be rendered as measured
telemetry.

The frozen ``ss_droneos.sdk.contracts`` schema 1.0 has no ``MARINE`` /
``WATER`` ``DomainKind`` or ``DomainMode``.  The Marine Domain therefore
publishes itself as ``DomainKind.SIMULATION`` with ``marine.*`` capability names,
``supported_vehicle_types`` = USV/ROV/AUV, and domain-specific detail in
``TelemetryEnvelope.vehicle_mode`` and ``TelemetryEnvelope.payload``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from ss_droneos.sdk.contracts import Capability, DomainKind

MARINE_DOMAIN = DomainKind.SIMULATION
"""Frozen-contract-compatible domain for the simulated Marine Domain plugin."""

MARINE_CAPABILITY_PREFIX = "marine."


class MarineVehicleType(str, Enum):
    USV = "USV"
    ROV = "ROV"
    AUV = "AUV"


class PositionKind(str, Enum):
    """Provenance of a position or navigation estimate."""

    GNSS_SURFACE_FIX = "GNSS_SURFACE_FIX"
    UNDERWATER_ESTIMATE = "UNDERWATER_ESTIMATE"
    ACOUSTIC_FIX = "ACOUSTIC_FIX"
    NONE = "NONE"


class SensorKind(str, Enum):
    GNSS = "GNSS"
    IMU = "IMU"
    COMPASS = "COMPASS"
    PRESSURE_DEPTH = "PRESSURE_DEPTH"
    DVL = "DVL"
    SONAR = "SONAR"
    CAMERA = "CAMERA"
    TEMPERATURE = "TEMPERATURE"
    LEAK_DETECTION = "LEAK_DETECTION"
    BATTERY = "BATTERY"
    ACOUSTIC_POSITIONING = "ACOUSTIC_POSITIONING"
    AIS = "AIS"
    RADAR = "RADAR"


class TransportKind(str, Enum):
    """Transport-independent adapter classes for marine communication."""

    SURFACE_RF = "SURFACE_RF"
    TETHER_ETHERNET = "TETHER_ETHERNET"
    SERIAL = "SERIAL"
    ACOUSTIC_MODEM = "ACOUSTIC_MODEM"
    SURFACE_RELAY = "SURFACE_RELAY"
    STORE_AND_FORWARD = "STORE_AND_FORWARD"


class MessagePriority(str, Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    NORMAL = "NORMAL"
    LOW = "LOW"
    TELEMETRY = "TELEMETRY"

    @property
    def rank(self) -> int:
        return {
            MessagePriority.CRITICAL: 0,
            MessagePriority.HIGH: 1,
            MessagePriority.NORMAL: 2,
            MessagePriority.TELEMETRY: 3,
            MessagePriority.LOW: 4,
        }[self]


class LinkState(str, Enum):
    CONNECTED = "CONNECTED"
    DEGRADED = "DEGRADED"
    LOST = "LOST"
    PARTITIONED = "PARTITIONED"
    UNKNOWN = "UNKNOWN"


class MarineSafetyState(str, Enum):
    NOMINAL = "NOMINAL"
    DEGRADED = "DEGRADED"
    SAFE_MODE = "SAFE_MODE"
    FAULT = "FAULT"
    COMM_LOSS = "COMM_LOSS"
    ESTOP_SOFTWARE = "ESTOP_SOFTWARE"
    RECOVERY = "RECOVERY"
    ABORT = "ABORT"
    UNKNOWN = "UNKNOWN"


class MissionPhase(str, Enum):
    IDLE = "IDLE"
    PLANNING = "PLANNING"
    EXECUTING = "EXECUTING"
    PAUSED = "PAUSED"
    RETURN_TO_HOME = "RETURN_TO_HOME"
    RECOVERY = "RECOVERY"
    ABORTED = "ABORTED"
    COMPLETED = "COMPLETED"
    UNKNOWN = "UNKNOWN"


class FaultSeverity(str, Enum):
    INFO = "INFO"
    WARN = "WARN"
    CRITICAL = "CRITICAL"


class RecoveryStatus(str, Enum):
    NOT_REQUIRED = "NOT_REQUIRED"
    PENDING = "PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    RECOVERED = "RECOVERED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class MarineFault:
    """One detected, isolated marine fault; never implies physical hardware state."""

    code: str
    severity: FaultSeverity
    component: str
    detail: str = ""
    isolated: bool = False
    at_s: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity.value,
            "component": self.component,
            "detail": self.detail,
            "isolated": self.isolated,
            "at_s": self.at_s,
        }


@dataclass(frozen=True)
class MarineAlarm:
    code: str
    message: str
    severity: FaultSeverity = FaultSeverity.WARN
    at_s: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "severity": self.severity.value,
            "at_s": self.at_s,
        }


@dataclass(frozen=True)
class AuditRecord:
    """Append-only-style software audit entry for marine safety decisions."""

    at_s: float
    actor: str
    action: str
    outcome: str
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "at_s": self.at_s,
            "actor": self.actor,
            "action": self.action,
            "outcome": self.outcome,
            "detail": self.detail,
        }


# --- Capability profiles ---------------------------------------------------

COMMON_CAPABILITIES: tuple[str, ...] = (
    "marine.health",
    "marine.battery_monitoring",
    "marine.telemetry",
    "marine.sensor_interface",
    "marine.actuator_interface",
    "marine.safety_supervision",
    "marine.communication_adapter",
    "marine.mission_management",
    "marine.diagnostics",
    "marine.simulation",
    "marine.gcs_view",
)

USV_CAPABILITIES: tuple[str, ...] = COMMON_CAPABILITIES + (
    "marine.surface_navigation",
    "marine.gnss_position_heading",
    "marine.waypoint_navigation",
    "marine.route_planning",
    "marine.geofence",
    "marine.return_to_home",
    "marine.obstacle_detection_interface",
    "marine.ais_interface",
    "marine.radar_interface",
    "marine.current_wave_disturbance",
    "marine.surface_rf",
    "marine.surface_relay",
    "marine.gnss_loss_degraded_state",
    "marine.comm_loss_degraded_state",
)

ROV_CAPABILITIES: tuple[str, ...] = COMMON_CAPABILITIES + (
    "marine.rov_teleoperation",
    "marine.six_dof_state",
    "marine.thruster_allocation_interface",
    "marine.depth_control_interface",
    "marine.heading_control_interface",
    "marine.attitude_stabilization_interface",
    "marine.tethered_control_interface",
    "marine.camera_lighting_interface",
    "marine.pressure_depth_sensor",
    "marine.imu_compass_sensor",
    "marine.temperature_leak_detection",
    "marine.internal_pressure_monitoring",
    "marine.battery_tether_health",
    "marine.estop_software_state",
    "marine.comm_loss_response",
    "marine.recovery_workflow",
)

AUV_CAPABILITIES: tuple[str, ...] = COMMON_CAPABILITIES + (
    "marine.auv_autonomous_navigation",
    "marine.imu_dead_reckoning",
    "marine.sensor_fusion_interface",
    "marine.depth_heading_estimation",
    "marine.dvl_interface",
    "marine.acoustic_positioning_interface",
    "marine.sbl_usbl_interface",
    "marine.navigation_uncertainty",
    "marine.mission_planning",
    "marine.mission_pause_resume_abort",
    "marine.battery_reserve_monitoring",
    "marine.configured_depth_limit",
    "marine.comm_loss_handling",
    "marine.acoustic_modem_adapter",
    "marine.mission_recovery_reporting",
)

CAPABILITY_PROFILES: dict[MarineVehicleType, tuple[str, ...]] = {
    MarineVehicleType.USV: USV_CAPABILITIES,
    MarineVehicleType.ROV: ROV_CAPABILITIES,
    MarineVehicleType.AUV: AUV_CAPABILITIES,
}

CAPABILITY_DESCRIPTIONS: dict[str, str] = {
    "marine.health": "Vehicle health aggregation (SIMULATED software interface).",
    "marine.battery_monitoring": "Battery state interface; capacity and limits configurable or UNKNOWN.",
    "marine.telemetry": "Frozen-contract telemetry envelopes labelled SIMULATED.",
    "marine.sensor_interface": "Pluggable marine sensor read/validate interface; no hardware assumed.",
    "marine.actuator_interface": "Pluggable actuator/propulsion command interface; no hardware assumed.",
    "marine.safety_supervision": "Software safety supervisor, watchdog, fault isolation and audit log.",
    "marine.communication_adapter": "Transport-independent marine messaging over AeroMesh reference pattern.",
    "marine.mission_management": "Mission lifecycle over ss_droneos.mission.service.",
    "marine.diagnostics": "Link, sensor and vehicle diagnostics snapshot.",
    "marine.simulation": "Deterministic software simulation only; no physical validation.",
    "marine.gcs_view": "Read-only GCS view separating GNSS surface fix from underwater estimate.",
    "marine.surface_navigation": "Surface navigation software interface (SIMULATED).",
    "marine.gnss_position_heading": "GNSS/heading sensor interface; no GNSS hardware assumed.",
    "marine.waypoint_navigation": "Waypoint tracking interface (SIMULATED).",
    "marine.route_planning": "Surface route planning interface (SIMULATED).",
    "marine.geofence": "Configurable geofence evaluation (SIMULATED).",
    "marine.return_to_home": "Return-to-home logic interface (SIMULATED).",
    "marine.obstacle_detection_interface": "Obstacle detection interface; no radar/camera hardware assumed.",
    "marine.ais_interface": "AIS integration abstraction only; no AIS receiver assumed.",
    "marine.radar_interface": "Radar integration abstraction only; no radar hardware assumed.",
    "marine.current_wave_disturbance": "Configurable current and wave disturbance simulation.",
    "marine.surface_rf": "Surface RF transport abstraction; not dependable underwater.",
    "marine.surface_relay": "USV-as-surface-relay abstraction (SIMULATED).",
    "marine.gnss_loss_degraded_state": "Safe degraded operating state on GNSS loss.",
    "marine.comm_loss_degraded_state": "Safe degraded operating state on communication loss.",
    "marine.rov_teleoperation": "Remotely operated control interface; no tether hardware assumed.",
    "marine.six_dof_state": "Six-degree-of-freedom software state representation.",
    "marine.thruster_allocation_interface": "Thruster allocation interface; count/thrust UNKNOWN unless configured.",
    "marine.depth_control_interface": "Depth-control software interface (SIMULATED).",
    "marine.heading_control_interface": "Heading-control software interface (SIMULATED).",
    "marine.attitude_stabilization_interface": "Attitude stabilization interface (SIMULATED).",
    "marine.tethered_control_interface": "Tethered control and tether-health abstraction.",
    "marine.camera_lighting_interface": "Camera and lighting control interface; no hardware assumed.",
    "marine.pressure_depth_sensor": "Pressure/depth sensor abstraction; no depth rating assumed.",
    "marine.imu_compass_sensor": "IMU and compass sensor abstraction.",
    "marine.temperature_leak_detection": "Water temperature and leak detection abstraction.",
    "marine.internal_pressure_monitoring": "Internal pressure monitoring abstraction.",
    "marine.battery_tether_health": "Battery and tether health monitoring interface.",
    "marine.estop_software_state": "Software emergency-stop state only; NOT a physical power isolator.",
    "marine.comm_loss_response": "ROV communication-loss response (simulated).",
    "marine.recovery_workflow": "ROV recovery workflow state machine (simulated).",
    "marine.auv_autonomous_navigation": "Autonomous underwater navigation software interface.",
    "marine.imu_dead_reckoning": "IMU-based dead reckoning with explicit uncertainty.",
    "marine.sensor_fusion_interface": "Sensor-fusion abstraction over available underwater sources.",
    "marine.depth_heading_estimation": "Depth and heading estimation interface; underwater GNSS never used.",
    "marine.dvl_interface": "DVL integration abstraction; no DVL hardware assumed.",
    "marine.acoustic_positioning_interface": "Acoustic positioning abstraction; latency and loss explicit.",
    "marine.sbl_usbl_interface": "SBL/USBL positioning abstraction; no acoustic hardware assumed.",
    "marine.navigation_uncertainty": "Explicit navigation uncertainty estimate (UNKNOWN when unavailable).",
    "marine.mission_planning": "AUV mission planning over canonical mission lifecycle.",
    "marine.mission_pause_resume_abort": "Mission pause, resume and abort interface.",
    "marine.battery_reserve_monitoring": "Configurable battery reserve monitoring (SIMULATED).",
    "marine.configured_depth_limit": "Configured depth-limit enforcement; unset means UNKNOWN.",
    "marine.comm_loss_handling": "AUV communication-blackout handling.",
    "marine.acoustic_modem_adapter": "Acoustic modem transport abstraction with latency/loss.",
    "marine.mission_recovery_reporting": "Mission recovery and completion reporting.",
}


def capability_profile(vehicle_type: MarineVehicleType | str) -> tuple[Capability, ...]:
    """Return frozen-contract ``Capability`` records for one vehicle type."""

    kind = MarineVehicleType(vehicle_type)
    return tuple(
        Capability(
            name=name,
            domain=MARINE_DOMAIN,
            description=CAPABILITY_DESCRIPTIONS.get(name, "Marine software interface (SIMULATED)."),
            simulated=True,
        )
        for name in CAPABILITY_PROFILES[kind]
    )


def union_capability_profiles(
    types: tuple[MarineVehicleType, ...] = (
        MarineVehicleType.USV,
        MarineVehicleType.ROV,
        MarineVehicleType.AUV,
    ),
) -> tuple[Capability, ...]:
    """Return the union of capability records across the requested vehicle types."""

    names: set[str] = set()
    for kind in types:
        names.update(CAPABILITY_PROFILES[kind])
    return tuple(
        Capability(
            name=name,
            domain=MARINE_DOMAIN,
            description=CAPABILITY_DESCRIPTIONS.get(name, "Marine software interface (SIMULATED)."),
            simulated=True,
        )
        for name in sorted(names)
    )


@dataclass
class MarineVehicleConfig:
    """Configuration for one simulated marine vehicle; all physical values unknown by default."""

    vehicle_id: str
    vehicle_type: MarineVehicleType
    home_position: tuple[float, float] | None = None
    configured_depth_limit_m: float | None = None
    battery_reserve_pct: float | None = None
    initial_battery_pct: float | None = None
    geofence: dict[str, Any] = field(default_factory=dict)
    sensor_noise: dict[str, float] = field(default_factory=dict)
    transport: TransportKind = TransportKind.SURFACE_RF
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.vehicle_type = MarineVehicleType(self.vehicle_type)
        self.transport = TransportKind(self.transport)
        if self.configured_depth_limit_m is not None and self.configured_depth_limit_m <= 0:
            raise ValueError("configured_depth_limit_m must be > 0 or None")
        if self.battery_reserve_pct is not None and not (0.0 <= self.battery_reserve_pct <= 100.0):
            raise ValueError("battery_reserve_pct must be within [0, 100] or None")
        if self.initial_battery_pct is not None and not (0.0 <= self.initial_battery_pct <= 100.0):
            raise ValueError("initial_battery_pct must be within [0, 100] or None")


__all__ = [
    "AUV_CAPABILITIES",
    "COMMON_CAPABILITIES",
    "CAPABILITY_PROFILES",
    "MARINE_CAPABILITY_PREFIX",
    "MARINE_DOMAIN",
    "ROV_CAPABILITIES",
    "USV_CAPABILITIES",
    "AuditRecord",
    "FaultSeverity",
    "LinkState",
    "MarineAlarm",
    "MarineFault",
    "MarineSafetyState",
    "MarineVehicleConfig",
    "MarineVehicleType",
    "MessagePriority",
    "MissionPhase",
    "PositionKind",
    "RecoveryStatus",
    "SensorKind",
    "TransportKind",
    "capability_profile",
    "union_capability_profiles",
]
