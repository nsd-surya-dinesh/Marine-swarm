"""USV, ROV and AUV marine vehicle software models.

All three share common marine services (sensors, actuators, communication,
safety, mission and environment) while exposing distinct capability profiles
and behaviour.  Every generated telemetry envelope is ``source=SIMULATED``.
Unavailable measurements are ``None`` and never presented as real telemetry.
No hardware, depth rating, thruster configuration, tether specification or
physical validation is assumed.
"""

from __future__ import annotations

import math
import time
from typing import Any, Callable

from ss_droneos.sdk.contracts import (
    AckEnvelope,
    AckStatus,
    CommandEnvelope,
    CommandSource,
    DomainKind,
    DomainMode,
    HealthEnvelope,
    HealthStatus,
    TelemetryEnvelope,
    TelemetrySource,
)

from .actuators import ActuatorBus, ActuatorCommand
from .communication import MarineMessage, MarineMeshTransport, MarineNode, TransportKind
from .environment import WaterEnvironment
from .navigation import (
    MarinePose6DOF,
    PositionKind,
    SurfaceNavState,
    SurfaceNavigator,
    UnderwaterNavigator,
)
from .safety import (
    MarinePermission,
    MarineRole,
    MarineSafetySupervisor,
    Principal,
    SafetyDecision,
)
from .sensors import SensorBus
from .types import (
    CAPABILITY_PROFILES,
    LinkState,
    MarineSafetyState,
    MarineVehicleConfig,
    MarineVehicleType,
    MessagePriority,
    MissionPhase,
    RecoveryStatus,
)


def _enum_value(value: Any) -> str:
    return str(getattr(value, "value", value))


class MarineVehicle:
    """Shared marine vehicle state, safety evaluation and telemetry emission."""

    VEHICLE_TYPE: MarineVehicleType

    def __init__(
        self,
        config: MarineVehicleConfig,
        *,
        environment: WaterEnvironment | None = None,
        sensor_bus: SensorBus | None = None,
        actuator_bus: ActuatorBus | None = None,
        transport: MarineMeshTransport | None = None,
        safety: MarineSafetySupervisor | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.config = config
        self.vehicle_id = config.vehicle_id
        self.vehicle_type = MarineVehicleType(config.vehicle_type)
        self.environment = environment or WaterEnvironment()
        self.sensors = sensor_bus or SensorBus(environment=self.environment)
        self.actuators = actuator_bus or ActuatorBus(vehicle_type=self.vehicle_type)
        self.transport = transport or MarineMeshTransport()
        self.safety = safety or MarineSafetySupervisor(sensor_bus=self.sensors)
        self._clock = clock or time.time

        self.pose = MarinePose6DOF(timestamp_s=0.0, position_kind=PositionKind.NONE)
        self.battery_pct: float | None = config.initial_battery_pct
        self.link_state: LinkState = LinkState.UNKNOWN
        self.link_quality: float | None = None
        self.mission_phase: MissionPhase = MissionPhase.IDLE
        self.mission_state: str = "IDLE"
        self.recovery_status: RecoveryStatus = RecoveryStatus.NOT_REQUIRED
        self.safety_decision: SafetyDecision = SafetyDecision(state=MarineSafetyState.UNKNOWN)
        self.alarms: tuple[str, ...] = ()
        self.faults: tuple[dict[str, Any], ...] = ()
        self.event_log: list[dict[str, Any]] = []
        self._approval_verifier: Callable[[CommandEnvelope], bool] | None = None
        self._seq = 0

        self.transport.register_node(
            MarineNode(
                node_id=self.vehicle_id,
                vehicle_type=self.vehicle_type,
                underwater=(self.vehicle_type in (MarineVehicleType.ROV, MarineVehicleType.AUV)),
                surface_relay=(self.vehicle_type is MarineVehicleType.USV),
            )
        )
        self.update_safety(now_s=0.0)

    @property
    def capabilities(self) -> tuple[str, ...]:
        return CAPABILITY_PROFILES[self.vehicle_type]

    @property
    def underwater(self) -> bool:
        return self.vehicle_type in (MarineVehicleType.ROV, MarineVehicleType.AUV)

    def set_approval_verifier(self, verifier: Callable[[CommandEnvelope], bool] | None) -> None:
        self._approval_verifier = verifier

    def _log(self, kind: str, detail: str = "", *, level: str = "INFO") -> None:
        self._seq += 1
        self.event_log.append(
            {
                "seq": self._seq,
                "at_s": round(float(self.pose.timestamp_s), 6),
                "level": level,
                "kind": kind,
                "detail": detail,
                "simulated": True,
            }
        )
        if len(self.event_log) > 200:
            del self.event_log[:-200]

    def set_link_state(self, state: LinkState, quality: float | None = None) -> None:
        self.link_state = LinkState(state)
        self.link_quality = quality
        if self.link_state in (LinkState.LOST, LinkState.PARTITIONED):
            self.safety.on_comm_loss(f"{self.vehicle_id} link {self.link_state.value}")
            self._log("comm.loss", self.link_state.value, level="WARN")
        else:
            self.safety.on_comm_restored(f"{self.vehicle_id} link {self.link_state.value}")
            self._log("comm.restored", self.link_state.value)
        for node in self.transport.links.nodes():
            if node.node_id != self.vehicle_id:
                self.transport.set_link(self.vehicle_id, node.node_id, self.link_state, quality)
        self.update_safety()

    def update_safety(self, *, now_s: float | None = None, **extra: Any) -> SafetyDecision:
        now = self.pose.timestamp_s if now_s is None else float(now_s)
        self.safety.heartbeat(now)
        navigator = getattr(self, "navigator", None)
        default_depth_breach = bool(getattr(navigator, "depth_limit_breached", False))
        default_leak = bool(getattr(self, "leak_detected", False))
        params: dict[str, Any] = {
            "now_s": now,
            "link_state": self.link_state,
            "battery_pct": self.battery_pct,
            "battery_reserve_pct": self.config.battery_reserve_pct,
            "depth_limit_breached": bool(extra.pop("depth_limit_breached", default_depth_breach)),
            "geofence_breached": bool(extra.pop("geofence_breached", False)),
            "leak_detected": bool(extra.pop("leak_detected", default_leak)),
            "mission_active": self.mission_phase is MissionPhase.EXECUTING,
        }
        params.update(extra)
        self.safety_decision = self.safety.evaluate(**params)
        self.alarms = self.safety_decision.alarms
        self.faults = tuple(f.to_dict() for f in self.safety_decision.faults)
        self.actuators.set_estop(self.safety_decision.estop_software)
        return self.safety_decision

    def step(self, dt_s: float, *, now_s: float | None = None) -> TelemetryEnvelope:
        """Advance one simulated timestep (overridden by vehicle subclass)."""

        self.pose.timestamp_s += float(dt_s)
        self.sensors.sample_all(self.pose.timestamp_s)
        self.update_safety(now_s=self.pose.timestamp_s)
        return self.telemetry()

    def health(self) -> HealthEnvelope:
        state = self.safety_decision.state
        status = {
            MarineSafetyState.NOMINAL: HealthStatus.OK,
            MarineSafetyState.DEGRADED: HealthStatus.DEGRADED,
            MarineSafetyState.SAFE_MODE: HealthStatus.DEGRADED,
            MarineSafetyState.COMM_LOSS: HealthStatus.DEGRADED,
            MarineSafetyState.RECOVERY: HealthStatus.DEGRADED,
            MarineSafetyState.ESTOP_SOFTWARE: HealthStatus.FAULT,
            MarineSafetyState.ABORT: HealthStatus.FAULT,
            MarineSafetyState.FAULT: HealthStatus.FAULT,
            MarineSafetyState.UNKNOWN: HealthStatus.UNKNOWN,
        }[state]
        return HealthEnvelope(
            component=f"marine.vehicle.{self.vehicle_id}",
            status=status,
            at_s=self.pose.timestamp_s,
            detail=f"SIMULATED {self.vehicle_type.value}; safety={state.value}",
        )

    def diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "vehicle_id": self.vehicle_id,
            "vehicle_type": self.vehicle_type.value,
            "health": self.health().status.value,
            "position_kind": self.pose.position_kind.value,
            "navigation": self.navigation_diagnostics(),
            "sensors": self.sensors.diagnostics(),
            "actuators": self.actuators.diagnostics(),
            "communication": self.transport.diagnostics(),
            "safety": self.safety.diagnostics(),
            "mission_phase": self.mission_phase.value,
            "recovery_status": self.recovery_status.value,
            "alarms": list(self.alarms),
            "faults": list(self.faults),
            "event_log": list(self.event_log[-20:]),
        }

    def navigation_diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "position_kind": self.pose.position_kind.value,
            "uncertainty_m": self.pose.uncertainty_m,
            "underwater_gnss_used": False,
        }

    def telemetry(self, *, timestamp_s: float | None = None) -> TelemetryEnvelope:
        """Build a frozen-contract telemetry envelope with marine payload."""

        ts = self.pose.timestamp_s if timestamp_s is None else float(timestamp_s)
        payload: dict[str, Any] = {
            "simulated": True,
            "marine_domain": True,
            "marine_vehicle_type": self.vehicle_type.value,
            "position_kind": self.pose.position_kind.value,
            "depth_m": self.pose.z_m,
            "attitude": {
                "roll_deg": self.pose.roll_deg,
                "pitch_deg": self.pose.pitch_deg,
                "yaw_deg": self.pose.yaw_deg,
            },
            "battery_pct": self.battery_pct,
            "battery_reserve_pct": self.config.battery_reserve_pct,
            "communication_link_state": self.link_state.value,
            "link_quality": self.link_quality,
            "sensor_status": self.sensors.status_map(),
            "mission_state": self.mission_state,
            "mission_phase": self.mission_phase.value,
            "alarms": list(self.alarms),
            "faults": list(self.faults),
            "recovery_status": self.recovery_status.value,
            "estop_software": self.safety_decision.estop_software,
            "safety_state": self.safety_decision.state.value,
            "navigation": self.navigation_diagnostics(),
            "capabilities": list(self.capabilities),
            "underwater_gnss_used": False,
            "event_log": list(self.event_log[-10:]),
            "notice": "SIMULATED software interface only; no physical or hardware validation.",
        }
        return TelemetryEnvelope(
            timestamp=ts,
            source=TelemetrySource.SIMULATED,
            domain=DomainKind.SIMULATION,
            vehicle_id=self.vehicle_id,
            operating_mode=DomainMode.UNKNOWN,
            vehicle_mode=self.vehicle_type.value,
            health=self.health().status,
            connection_state=self.link_state.value,
            x=self.pose.x_m,
            y=self.pose.y_m,
            z=self.pose.z_m,
            heading=self.pose.yaw_deg,
            altitude=None,
            ground_speed=None,
            battery_pct=self.battery_pct,
            safety_state=self.safety_decision.state.value,
            payload=payload,
        )

    # -- command authority -------------------------------------------------

    @staticmethod
    def _ack(
        cmd: CommandEnvelope,
        accepted: bool,
        status: AckStatus,
        reason: str = "",
        *,
        at_s: float = 0.0,
    ) -> AckEnvelope:
        return AckEnvelope(
            command_id=cmd.command_id,
            accepted=bool(accepted),
            status=status,
            reason=str(reason),
            at_s=at_s,
            source=cmd.source,
        )

    def handle_command(self, cmd: CommandEnvelope) -> AckEnvelope:
        """Translate an already-approved marine command; never self-authorizes."""

        if self._approval_verifier is not None and not self._approval_verifier(cmd):
            return AckEnvelope(
                command_id=cmd.command_id, accepted=False, status=AckStatus.REJECTED,
                reason="UNAUTHORIZED: gateway approval required", source=cmd.source,
            )
        valid, issues = self.safety.validate_command(cmd.payload)
        if not valid:
            return AckEnvelope(
                command_id=cmd.command_id, accepted=False, status=AckStatus.REJECTED,
                reason="; ".join(issues), source=cmd.source,
            )
        kind = str(cmd.kind).upper()
        if kind in ("EMERGENCY_STOP", "ESTOP_SOFTWARE"):
            ok = self.safety.engage_estop(self._principal_for(cmd.source), str(cmd.payload.get("reason", "")))
            self.update_safety()
            self._log("safety.estop.software", "engaged" if ok else "denied", level="WARN")
            return AckEnvelope(
                command_id=cmd.command_id, accepted=ok,
                status=AckStatus.ACCEPTED if ok else AckStatus.REJECTED,
                reason="software ESTOP engaged; NOT physical power isolation" if ok else "ESTOP denied",
                source=cmd.source,
            )
        if kind in ("RESET_SIMULATION", "RESET_ESTOP_SOFTWARE"):
            ok = self.safety.reset_estop(self._principal_for(cmd.source), "reset command")
            self.update_safety()
            self._log("safety.estop.reset", "cleared" if ok else "denied", level="WARN")
            return AckEnvelope(
                command_id=cmd.command_id, accepted=ok,
                status=AckStatus.ACCEPTED if ok else AckStatus.REJECTED,
                reason="software ESTOP cleared" if ok else "only SYSTEM/SUPERVISOR may reset",
                source=cmd.source,
            )
        if self.safety_decision.estop_software:
            return AckEnvelope(
                command_id=cmd.command_id, accepted=False, status=AckStatus.REJECTED,
                reason="software ESTOP latched; RESET required", source=cmd.source,
            )
        ack = self._handle_marine_command(cmd)
        self.update_safety()
        return ack

    @staticmethod
    def _principal_for(source: CommandSource | str) -> Principal | None:
        value = _enum_value(source).upper()
        role = {
            "SYSTEM": MarineRole.SYSTEM,
            "LOCAL": MarineRole.SUPERVISOR,
            "MISSION_AUTONOMY": MarineRole.MISSION_AUTONOMY,
            "CUSTOM_GCS": MarineRole.OPERATOR,
            "EXTERNAL_GCS": MarineRole.GUEST,
        }.get(value)
        return Principal(actor=value, role=role, authenticated=role is not None) if role else None

    def _handle_marine_command(self, cmd: CommandEnvelope) -> AckEnvelope:
        kind = str(cmd.kind).upper()
        if kind == "ACTUATOR_COMMAND":
            ack = self.actuators.apply(
                ActuatorCommand(
                    command_id=cmd.command_id,
                    surge=float(cmd.payload.get("surge", 0.0)),
                    sway=float(cmd.payload.get("sway", 0.0)),
                    heave=float(cmd.payload.get("heave", 0.0)),
                    roll=float(cmd.payload.get("roll", 0.0)),
                    pitch=float(cmd.payload.get("pitch", 0.0)),
                    yaw=float(cmd.payload.get("yaw", 0.0)),
                    lighting_level=cmd.payload.get("lighting_level"),
                    camera_trigger=bool(cmd.payload.get("camera_trigger", False)),
                    created_at_s=self.pose.timestamp_s,
                )
            )
            return AckEnvelope(
                command_id=cmd.command_id, accepted=ack.accepted,
                status=AckStatus.ACCEPTED if ack.accepted else AckStatus.REJECTED,
                reason=ack.reason, source=cmd.source,
            )
        if kind == "SEND_MESSAGE":
            msg = MarineMessage(
                message_id=str(cmd.payload.get("message_id") or self.transport.next_message_id()),
                src=str(cmd.payload.get("src") or self.vehicle_id),
                dst=str(cmd.payload.get("dst") or "gcs"),
                kind=str(cmd.payload.get("msg_kind") or "data"),
                payload=dict(cmd.payload.get("data") or {}),
                priority=MessagePriority(str(cmd.payload.get("priority") or MessagePriority.NORMAL.value)),
                created_at_s=self.pose.timestamp_s,
                transport=TransportKind(str(cmd.payload.get("transport") or self.config.transport.value)),
            )
            signed = self.transport.integrity.sign(msg)
            delivery = self.transport.send(signed, now_s=self.pose.timestamp_s)
            return AckEnvelope(
                command_id=cmd.command_id, accepted=delivery.status.value in ("DELIVERED", "DELAYED", "QUEUED"),
                status=AckStatus.ACCEPTED if delivery.delivered else AckStatus.REJECTED,
                reason=f"{delivery.status.value}: {delivery.reason}", source=cmd.source,
            )
        return AckEnvelope(
            command_id=cmd.command_id, accepted=False, status=AckStatus.UNSUPPORTED,
            reason=f"unsupported marine command kind {cmd.kind!r}", source=cmd.source,
        )


class USV(MarineVehicle):
    """Uncrewed Surface Vehicle software interface (SIMULATED)."""

    VEHICLE_TYPE = MarineVehicleType.USV

    def __init__(self, config: MarineVehicleConfig, **kwargs: Any) -> None:
        super().__init__(config, **kwargs)
        if self.vehicle_type is not MarineVehicleType.USV:
            raise ValueError("USV requires vehicle_type=USV")
        self.navigator = SurfaceNavigator(
            home_position=config.home_position,
            geofence=config.geofence,
            waypoint_tolerance_m=config.metadata.get("waypoint_tolerance_m"),
            obstacle_source=config.metadata.get("obstacle_source"),
            ais_source=config.metadata.get("ais_source"),
            radar_source=config.metadata.get("radar_source"),
        )
        self.gnss_available: bool | None = None
        self.battery_drain_pct_per_s: float | None = config.metadata.get("battery_drain_pct_per_s")
        self._disturbance: dict[str, float | None] = {}
        self._obstacle_event: dict[str, Any] | None = None

    def set_gnss_fix(self, x_m: float, y_m: float, heading_deg: float | None = None) -> None:
        self.gnss_available = True
        self.navigator.set_gnss_available(True)
        self.pose.x_m = float(x_m)
        self.pose.y_m = float(y_m)
        self.pose.position_kind = PositionKind.GNSS_SURFACE_FIX
        if heading_deg is not None:
            self.pose.yaw_deg = float(heading_deg) % 360.0
        self._log("gnss.fix", "SIMULATED GNSS surface fix applied")

    def lose_gnss(self) -> None:
        self.gnss_available = False
        self.navigator.set_gnss_available(False)
        self.pose.position_kind = PositionKind.NONE
        self.pose.x_m = None
        self.pose.y_m = None
        self._log("gnss.loss", "safe degraded operating state", level="WARN")

    def set_route(self, waypoints: list[tuple[float, float]]) -> None:
        self.navigator.set_route(waypoints)
        self.mission_phase = MissionPhase.EXECUTING if waypoints else MissionPhase.IDLE
        self._log("route.set", f"{len(waypoints)} waypoints configured")

    def trigger_rth(self) -> bool:
        ok = self.navigator.trigger_rth()
        self.mission_phase = MissionPhase.RETURN_TO_HOME if ok else MissionPhase.IDLE
        self._log("rth.triggered" if ok else "rth.unavailable",
                  "SIMULATED RTH logic" if ok else "home position UNKNOWN")
        return ok

    def step(self, dt_s: float, *, now_s: float | None = None) -> TelemetryEnvelope:
        now = self.pose.timestamp_s if now_s is None else float(now_s)
        self.pose.timestamp_s = now
        self.sensors.sample_all(now)
        self._disturbance = self.environment.disturbance_at(now)
        nav = self.navigator.step(self.pose, dt_s, disturbance=self._disturbance)
        self._obstacle_event = nav["obstacle_contacts"][0] if nav["obstacle_contacts"] else None
        self.mission_phase = {
            SurfaceNavState.IDLE: MissionPhase.IDLE,
            SurfaceNavState.WAYPOINT: MissionPhase.EXECUTING if self.navigator.waypoints else MissionPhase.IDLE,
            SurfaceNavState.RETURN_TO_HOME: MissionPhase.RETURN_TO_HOME,
            SurfaceNavState.SAFE_DEGRADED: MissionPhase.RECOVERY,
            SurfaceNavState.HOLD: MissionPhase.PAUSED,
        }[SurfaceNavState(nav["state"])]
        self.mission_state = nav["state"]
        if self.battery_drain_pct_per_s is not None and self.battery_pct is not None:
            self.battery_pct = max(0.0, self.battery_pct - float(self.battery_drain_pct_per_s) * float(dt_s))
        geofence_breached = nav["inside_geofence"] is False
        self.update_safety(
            now_s=now,
            geofence_breached=geofence_breached,
            gnss_available=self.gnss_available,
        )
        return self.telemetry()

    def navigation_diagnostics(self) -> dict[str, Any]:
        return {
            **super().navigation_diagnostics(),
            "surface": self.navigator.diagnostics(),
            "disturbance": self._disturbance,
            "obstacle_event": self._obstacle_event,
            "position_kind": self.pose.position_kind.value,
        }

    def _handle_marine_command(self, cmd: CommandEnvelope) -> AckEnvelope:
        kind = str(cmd.kind).upper()
        if kind == "SET_WAYPOINTS":
            raw = cmd.payload.get("waypoints") or []
            try:
                points = [(float(p[0]), float(p[1])) for p in raw]
                self.set_route(points)
            except (TypeError, ValueError, IndexError) as exc:
                return self._ack(cmd, False, AckStatus.REJECTED, str(exc))
            return self._ack(cmd, True, AckStatus.ACCEPTED, "SIMULATED route set")
        if kind == "RETURN_TO_HOME":
            ok = self.trigger_rth()
            return self._ack(cmd, ok, AckStatus.ACCEPTED if ok else AckStatus.REJECTED,
                             "SIMULATED RTH" if ok else "home position UNKNOWN")
        if kind == "GNSS_LOSS":
            self.lose_gnss()
            return self._ack(cmd, True, AckStatus.ACCEPTED, "safe degraded state entered")
        return super()._handle_marine_command(cmd)


class ROV(MarineVehicle):
    """Remotely Operated Underwater Vehicle software interface (SIMULATED)."""

    VEHICLE_TYPE = MarineVehicleType.ROV

    def __init__(self, config: MarineVehicleConfig, **kwargs: Any) -> None:
        super().__init__(config, **kwargs)
        if self.vehicle_type is not MarineVehicleType.ROV:
            raise ValueError("ROV requires vehicle_type=ROV")
        self.pose.position_kind = PositionKind.UNDERWATER_ESTIMATE
        self.tether_connected: bool | None = None
        self.internal_pressure_pa: float | None = None
        self.leak_detected: bool = False
        self.depth_setpoint_m: float | None = None
        self.heading_setpoint_deg: float | None = None
        self.attitude_stabilization_enabled: bool = False
        self.tether_diagnostics: dict[str, Any] = {
            "connected": None,
            "health": "UNKNOWN",
            "simulated": True,
        }
        self.initial_depth_m = config.metadata.get("initial_depth_m")
        self.camera_available = bool(config.metadata.get("camera_available", False))
        self.lighting_available = bool(config.metadata.get("lighting_available", False))
        self.actuators.configure_device("camera", self.camera_available)
        self.actuators.configure_device("lighting", self.lighting_available)

    def set_tether(self, connected: bool | None) -> None:
        self.tether_connected = connected
        self.tether_diagnostics = {
            "connected": connected,
            "health": "UNKNOWN" if connected is None else ("CONNECTED" if connected else "INTERRUPTED"),
            "simulated": True,
        }
        if connected is False:
            self.set_link_state(LinkState.LOST)
            self.recovery_status = RecoveryStatus.PENDING
            self.mission_phase = MissionPhase.RECOVERY
            self._log("tether.interrupted", "comm-loss response + recovery workflow", level="CRITICAL")
        elif connected is True:
            self.set_link_state(LinkState.CONNECTED)
            self._log("tether.connected", "SIMULATED tether link")

    def set_leak(self, detected: bool) -> None:
        self.leak_detected = bool(detected)
        self._log("leak.alarm" if detected else "leak.cleared",
                  "SIMULATED leak alarm", level="CRITICAL" if detected else "INFO")
        if detected:
            self.recovery_status = RecoveryStatus.PENDING
            self.mission_phase = MissionPhase.RECOVERY
        self.update_safety()

    def begin_recovery(self) -> RecoveryStatus:
        self.recovery_status = RecoveryStatus.IN_PROGRESS
        self.mission_phase = MissionPhase.RECOVERY
        self._log("recovery.started", "SIMULATED ROV recovery workflow", level="WARN")
        return self.recovery_status

    def complete_recovery(self, *, success: bool) -> RecoveryStatus:
        self.recovery_status = RecoveryStatus.RECOVERED if success else RecoveryStatus.FAILED
        self.mission_phase = MissionPhase.IDLE if success else MissionPhase.ABORTED
        self._log("recovery.completed", f"success={success}", level="WARN" if not success else "INFO")
        return self.recovery_status

    def step(self, dt_s: float, *, now_s: float | None = None) -> TelemetryEnvelope:
        now = self.pose.timestamp_s if now_s is None else float(now_s)
        self.pose.timestamp_s = now
        self.sensors.sample_all(now)
        if self.initial_depth_m is not None and self.pose.z_m is None:
            self.pose.z_m = float(self.initial_depth_m)
        # Depth/heading control interfaces: setpoint tracking is simulated only
        # when actuator allocation and setpoints are configured.
        if self.depth_setpoint_m is not None and self.pose.z_m is not None:
            self.pose.z_m += (float(self.depth_setpoint_m) - self.pose.z_m) * min(1.0, float(dt_s))
        if self.heading_setpoint_deg is not None and self.pose.yaw_deg is not None:
            delta = (float(self.heading_setpoint_deg) - self.pose.yaw_deg + 180.0) % 360.0 - 180.0
            self.pose.yaw_deg = (self.pose.yaw_deg + delta * min(1.0, float(dt_s))) % 360.0
        self.update_safety(
            now_s=now,
            leak_detected=self.leak_detected,
            depth_limit_breached=(
                self.config.configured_depth_limit_m is not None
                and self.pose.z_m is not None
                and self.pose.z_m > self.config.configured_depth_limit_m
            ),
        )
        return self.telemetry()

    def navigation_diagnostics(self) -> dict[str, Any]:
        return {
            **super().navigation_diagnostics(),
            "six_dof": {
                "x_m": self.pose.x_m, "y_m": self.pose.y_m, "z_m": self.pose.z_m,
                "roll_deg": self.pose.roll_deg, "pitch_deg": self.pose.pitch_deg,
                "yaw_deg": self.pose.yaw_deg,
            },
            "depth_setpoint_m": self.depth_setpoint_m,
            "heading_setpoint_deg": self.heading_setpoint_deg,
            "attitude_stabilization_enabled": self.attitude_stabilization_enabled,
            "tether": self.tether_diagnostics,
            "camera_available": self.camera_available,
            "lighting_available": self.lighting_available,
            "internal_pressure_pa": self.internal_pressure_pa,
            "leak_detected": self.leak_detected,
        }

    def _handle_marine_command(self, cmd: CommandEnvelope) -> AckEnvelope:
        kind = str(cmd.kind).upper()
        payload = cmd.payload
        if kind == "SET_DEPTH":
            depth = payload.get("depth_m")
            if depth is None:
                return self._ack(cmd, False, AckStatus.REJECTED, "depth_m UNKNOWN")
            self.depth_setpoint_m = float(depth)
            if self.config.configured_depth_limit_m is not None:
                self.depth_setpoint_m = min(self.depth_setpoint_m, self.config.configured_depth_limit_m)
            return self._ack(cmd, True, AckStatus.ACCEPTED, "SIMULATED depth setpoint accepted")
        if kind == "SET_HEADING":
            heading = payload.get("heading_deg")
            if heading is None:
                return self._ack(cmd, False, AckStatus.REJECTED, "heading_deg UNKNOWN")
            self.heading_setpoint_deg = float(heading) % 360.0
            return self._ack(cmd, True, AckStatus.ACCEPTED, "SIMULATED heading setpoint accepted")
        if kind == "SET_TETHER":
            value = payload.get("connected")
            self.set_tether(None if value is None else bool(value))
            return self._ack(cmd, True, AckStatus.ACCEPTED, "tether software state updated")
        if kind == "SET_LEAK":
            self.set_leak(bool(payload.get("detected", False)))
            return self._ack(cmd, True, AckStatus.ACCEPTED, "leak software state updated")
        if kind == "RECOVER":
            self.begin_recovery()
            ok = bool(payload.get("success", True))
            self.complete_recovery(success=ok)
            return self._ack(cmd, True, AckStatus.ACCEPTED, "SIMULATED recovery workflow")
        return super()._handle_marine_command(cmd)


class AUV(MarineVehicle):
    """Autonomous Underwater Vehicle software interface (SIMULATED).

    Underwater GNSS is never used: position estimates come from IMU dead
    reckoning, DVL velocity updates and acoustic (SBL/USBL) positioning only.
    """

    VEHICLE_TYPE = MarineVehicleType.AUV

    def __init__(self, config: MarineVehicleConfig, **kwargs: Any) -> None:
        super().__init__(config, **kwargs)
        if self.vehicle_type is not MarineVehicleType.AUV:
            raise ValueError("AUV requires vehicle_type=AUV")
        self.navigator = UnderwaterNavigator(
            configured_depth_limit_m=config.configured_depth_limit_m,
            uncertainty_growth_m_per_s=config.metadata.get("uncertainty_growth_m_per_s"),
            acoustic_delay_s=config.metadata.get("acoustic_delay_s"),
        )
        self.pose = self.navigator.pose
        self.dvl_available: bool | None = None
        self.acoustic_positioning_available: bool | None = None
        self.sensor_fusion_active: bool = False
        self._velocity_east_m_s: float | None = config.metadata.get("velocity_east_m_s")
        self._velocity_north_m_s: float | None = config.metadata.get("velocity_north_m_s")
        self._heave_m_s: float | None = config.metadata.get("heave_m_s")

    def set_velocities(
        self,
        east_m_s: float | None = None,
        north_m_s: float | None = None,
        heave_m_s: float | None = None,
    ) -> None:
        self._velocity_east_m_s = east_m_s
        self._velocity_north_m_s = north_m_s
        self._heave_m_s = heave_m_s

    def apply_dvl(self, east_m_s: float | None, north_m_s: float | None, *, dt_s: float = 0.0,
                  uncertainty_m: float | None = None) -> None:
        self.dvl_available = east_m_s is not None and north_m_s is not None
        self.navigator.fuse_dvl(east_m_s, north_m_s, dt_s=dt_s, uncertainty_m=uncertainty_m)
        self.pose = self.navigator.pose

    def apply_acoustic_fix(
        self,
        position: tuple[float, float, float],
        *,
        uncertainty_m: float | None = None,
    ) -> int:
        self.acoustic_positioning_available = True
        self.navigator.request_acoustic_fix(position, uncertainty_m=uncertainty_m,
                                           now_s=self.pose.timestamp_s)
        applied = self.navigator.apply_due_acoustic_fixes(self.pose.timestamp_s)
        self.pose = self.navigator.pose
        return applied

    def step(self, dt_s: float, *, now_s: float | None = None) -> TelemetryEnvelope:
        now = self.pose.timestamp_s if now_s is None else float(now_s)
        self.pose.timestamp_s = now
        self.sensors.sample_all(now)
        self.navigator.apply_due_acoustic_fixes(now)
        self.navigator.dead_reckoning_step(
            dt_s,
            velocity_east_m_s=self._velocity_east_m_s,
            velocity_north_m_s=self._velocity_north_m_s,
            heave_m_s=self._heave_m_s,
        )
        self.pose = self.navigator.pose
        self.update_safety(
            now_s=now,
            depth_limit_breached=self.navigator.depth_limit_breached,
        )
        return self.telemetry()

    def navigation_diagnostics(self) -> dict[str, Any]:
        return {
            **super().navigation_diagnostics(),
            "auv": self.navigator.diagnostics(),
            "dvl_available": self.dvl_available,
            "acoustic_positioning_available": self.acoustic_positioning_available,
            "sensor_fusion_active": self.sensor_fusion_active,
        }

    def _handle_marine_command(self, cmd: CommandEnvelope) -> AckEnvelope:
        kind = str(cmd.kind).upper()
        payload = cmd.payload
        if kind == "SET_VELOCITIES":
            try:
                self.set_velocities(
                    payload.get("east_m_s"), payload.get("north_m_s"), payload.get("heave_m_s")
                )
            except (TypeError, ValueError) as exc:
                return self._ack(cmd, False, AckStatus.REJECTED, str(exc))
            return self._ack(cmd, True, AckStatus.ACCEPTED, "SIMULATED velocities set")
        if kind == "ACOUSTIC_FIX":
            pos = payload.get("position")
            if not isinstance(pos, (list, tuple)) or len(pos) != 3:
                return self._ack(cmd, False, AckStatus.REJECTED, "position [x, y, depth] required")
            applied = self.apply_acoustic_fix(
                (float(pos[0]), float(pos[1]), float(pos[2])),
                uncertainty_m=payload.get("uncertainty_m"),
            )
            return self._ack(cmd, applied > 0,
                             AckStatus.ACCEPTED if applied > 0 else AckStatus.REJECTED,
                             "acoustic fix applied" if applied else "acoustic fix delayed by simulated latency")
        return super()._handle_marine_command(cmd)


def build_marine_vehicle(config: MarineVehicleConfig, **kwargs: Any) -> MarineVehicle:
    """Factory returning the concrete vehicle for a configured marine type."""

    factories = {
        MarineVehicleType.USV: USV,
        MarineVehicleType.ROV: ROV,
        MarineVehicleType.AUV: AUV,
    }
    return factories[MarineVehicleType(config.vehicle_type)](config, **kwargs)


__all__ = ["AUV", "ROV", "USV", "MarineVehicle", "build_marine_vehicle"]
