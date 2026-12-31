"""Deterministic simulation scenarios for all marine vehicle categories.

Every result is explicitly labelled ``simulated=True`` / ``source=SIMULATED``.
These are software simulation checks only: they do **not** constitute physical,
hardware, acoustic, radio, tether or underwater qualification.  Scenario
parameters are simulation inputs, not validated vehicle limits.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ss_droneos.sdk.contracts import (
    CommandEnvelope,
    CommandSource,
    DomainKind,
)

from .communication import (
    DeliveryStatus,
    MarineMessage,
    MarineMessageIntegrity,
    MarineMeshTransport,
    MarineNode,
    MessagePriority,
    TransportKind,
    TransportProfile,
    default_profiles,
)
from .environment import WaterEnvironment
from .plugin import MarineDomainPlugin
from .sensors import SensorBus, SimulatedSensor
from .types import LinkState, MarineVehicleConfig, MarineVehicleType, MissionPhase, SensorKind

SIMULATION_LABEL = "SIMULATED SOFTWARE SCENARIO RESULT — NOT PHYSICAL VALIDATION"


@dataclass(frozen=True)
class ScenarioSpec:
    scenario_id: str
    category: str
    description: str
    steps: int = 10
    dt_s: float = 0.5


@dataclass
class ScenarioResult:
    scenario_id: str
    category: str
    description: str
    simulated: bool = True
    source: str = "SIMULATED"
    label: str = SIMULATION_LABEL
    passed: bool = False
    criteria: dict[str, bool] = field(default_factory=dict)
    observations: dict[str, Any] = field(default_factory=dict)
    telemetry_samples: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "category": self.category,
            "description": self.description,
            "simulated": self.simulated,
            "source": self.source,
            "label": self.label,
            "passed": self.passed,
            "criteria": dict(self.criteria),
            "observations": dict(self.observations),
            "telemetry_samples": self.telemetry_samples,
        }


USV_SCENARIOS: tuple[ScenarioSpec, ...] = (
    ScenarioSpec("usv_normal_waypoint", "USV", "Normal simulated waypoint navigation"),
    ScenarioSpec("usv_current_wave_disturbance", "USV", "Configured current and wave disturbance"),
    ScenarioSpec("usv_gnss_loss", "USV", "GNSS loss -> safe degraded state"),
    ScenarioSpec("usv_obstacle_detection", "USV", "Simulated obstacle detection event"),
    ScenarioSpec("usv_comm_interruption", "USV", "Communication interruption handling"),
    ScenarioSpec("usv_battery_warning", "USV", "Battery reserve warning"),
)

ROV_SCENARIOS: tuple[ScenarioSpec, ...] = (
    ScenarioSpec("rov_tethered_operation", "ROV", "Tethered operation interface"),
    ScenarioSpec("rov_depth_control", "ROV", "Depth-control simulation"),
    ScenarioSpec("rov_sensor_failure", "ROV", "Sensor failure and isolation"),
    ScenarioSpec("rov_acoustic_comm_delay", "ROV", "Acoustic communication delay"),
    ScenarioSpec("rov_tether_interruption", "ROV", "Tether interruption and recovery trigger"),
    ScenarioSpec("rov_leak_alarm", "ROV", "Leak alarm software state"),
    ScenarioSpec("rov_recovery_workflow", "ROV", "Recovery workflow"),
)

AUV_SCENARIOS: tuple[ScenarioSpec, ...] = (
    ScenarioSpec("auv_autonomous_mission", "AUV", "Autonomous mission execution"),
    ScenarioSpec("auv_dead_reckoning_drift", "AUV", "Dead-reckoning drift and uncertainty growth"),
    ScenarioSpec("auv_dvl_unavailable", "AUV", "DVL unavailable handling"),
    ScenarioSpec("auv_acoustic_positioning_update", "AUV", "Acoustic SBL/USBL positioning update"),
    ScenarioSpec("auv_comm_blackout", "AUV", "Communication blackout handling"),
    ScenarioSpec("auv_battery_reserve_warning", "AUV", "Battery reserve warning"),
    ScenarioSpec("auv_mission_abort_recovery", "AUV", "Mission abort and recovery"),
)

AEROMESH_SCENARIOS: tuple[ScenarioSpec, ...] = (
    ScenarioSpec("mesh_latency", "AEROMESH", "Acoustic latency and delayed telemetry"),
    ScenarioSpec("mesh_packet_loss", "AEROMESH", "Deterministic packet loss handling"),
    ScenarioSpec("mesh_network_partition", "AEROMESH", "Network partition, store-and-forward and sync"),
    ScenarioSpec("mesh_surface_relay", "AEROMESH", "Surface vehicle relay path"),
)

ALL_SCENARIOS: tuple[ScenarioSpec, ...] = (
    USV_SCENARIOS + ROV_SCENARIOS + AUV_SCENARIOS + AEROMESH_SCENARIOS
)
SCENARIO_BY_ID: dict[str, ScenarioSpec] = {spec.scenario_id: spec for spec in ALL_SCENARIOS}


def _base_configs() -> tuple[MarineVehicleConfig, ...]:
    return (
        MarineVehicleConfig(vehicle_id="sim-usv-01", vehicle_type=MarineVehicleType.USV,
                            home_position=(0.0, 0.0), transport=TransportKind.SURFACE_RF),
        MarineVehicleConfig(vehicle_id="sim-rov-01", vehicle_type=MarineVehicleType.ROV,
                            transport=TransportKind.TETHER_ETHERNET),
        MarineVehicleConfig(vehicle_id="sim-auv-01", vehicle_type=MarineVehicleType.AUV,
                            configured_depth_limit_m=100.0, battery_reserve_pct=20.0,
                            transport=TransportKind.ACOUSTIC_MODEM),
    )


def _make_plugin(
    *,
    environment: WaterEnvironment | None = None,
    configs: tuple[MarineVehicleConfig, ...] | None = None,
    transport_profiles: dict[TransportKind, TransportProfile] | None = None,
    integrity_secret: bytes | None = None,
) -> tuple[MarineDomainPlugin, MarineMeshTransport]:
    plugin = MarineDomainPlugin(
        configs=configs or _base_configs(),
        environment=environment or WaterEnvironment(),
        integrity=MarineMessageIntegrity(secret=integrity_secret),
        clock=lambda: 0.0,
    )
    if transport_profiles:
        plugin.transport.profiles.update(transport_profiles)
    plugin.start()
    return plugin, plugin.transport


def _command(kind: str, vehicle_id: str, payload: dict[str, Any] | None = None) -> CommandEnvelope:
    return CommandEnvelope(
        command_id=f"sim-cmd-{kind.lower()}",
        kind=kind,
        source=CommandSource.SYSTEM,
        target_vehicle_id=vehicle_id,
        target_domain=DomainKind.SIMULATION,
        issued_at=0.0,
        payload=dict(payload or {}),
    )


class MarineScenarioRunner:
    """Runs one or all deterministic marine simulation scenarios."""

    def scenarios(self) -> tuple[ScenarioSpec, ...]:
        return ALL_SCENARIOS

    def run(self, scenario_id: str) -> ScenarioResult:
        spec = SCENARIO_BY_ID[scenario_id]
        handler = _HANDLERS[scenario_id]
        criteria, observations, samples = handler(spec)
        return ScenarioResult(
            scenario_id=spec.scenario_id,
            category=spec.category,
            description=spec.description,
            passed=bool(criteria) and all(criteria.values()),
            criteria=criteria,
            observations=observations,
            telemetry_samples=samples,
        )

    def run_all(self) -> tuple[ScenarioResult, ...]:
        return tuple(self.run(spec.scenario_id) for spec in ALL_SCENARIOS)


# --- USV handlers ---------------------------------------------------------

def _usv_normal_waypoint(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    plugin, _ = _make_plugin()
    usv = plugin.vehicle("sim-usv-01")
    usv.set_gnss_fix(0.0, 0.0, 90.0)
    usv.set_route([(5.0, 0.0), (10.0, 0.0)])
    samples = 0
    for _ in range(spec.steps):
        samples += len(plugin.tick(spec.dt_s))
    return (
        {
            "simulated_telemetry_emitted": samples > 0,
            "gnss_surface_fix": usv.pose.position_kind.value == "GNSS_SURFACE_FIX",
            "waypoint_progress": usv.navigator._index > 0,
        },
        {"waypoint_index": usv.navigator._index, "state": usv.navigator.state.value},
        samples,
    )


def _usv_current_wave_disturbance(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    env = WaterEnvironment(current_east_m_s=0.2, current_north_m_s=-0.1,
                           wave_height_m=0.3, wave_period_s=4.0)
    plugin, _ = _make_plugin(environment=env)
    usv = plugin.vehicle("sim-usv-01")
    usv.set_gnss_fix(1.0, 1.0)
    samples = 0
    for _ in range(spec.steps):
        samples += len(plugin.tick(spec.dt_s))
    disturbance = usv.navigation_diagnostics()["disturbance"]
    return (
        {
            "current_applied": disturbance.get("current_east_m_s") == 0.2,
            "wave_surrogate_present": disturbance.get("wave_vertical_m") is not None,
            "simulated_label": disturbance["current_east_m_s"] is not None,
        },
        {"disturbance": disturbance, "x_m": usv.pose.x_m},
        samples,
    )


def _usv_gnss_loss(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    plugin, _ = _make_plugin()
    usv = plugin.vehicle("sim-usv-01")
    usv.set_gnss_fix(0.0, 0.0)
    usv.set_route([(5.0, 0.0)])
    usv.lose_gnss()
    samples = 0
    for _ in range(3):
        samples += len(plugin.tick(spec.dt_s))
    telemetry = usv.telemetry()
    return (
        {
            "safe_degraded_state": usv.navigator.state.value == "SAFE_DEGRADED",
            "no_fabricated_position": telemetry.x is None and telemetry.y is None,
            "gnss_alarm": "GNSS_UNAVAILABLE" in usv.alarms,
        },
        {"state": usv.navigator.state.value, "x": telemetry.x, "alarms": list(usv.alarms)},
        samples,
    )


def _usv_obstacle_detection(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    from .navigation import SimulatedObstacleSource

    plugin, _ = _make_plugin(configs=(
        MarineVehicleConfig(
            vehicle_id="sim-usv-01", vehicle_type=MarineVehicleType.USV,
            home_position=(0.0, 0.0), metadata={
                "obstacle_source": SimulatedObstacleSource(({"id": "obs-1", "range_m": 12.0},))
            },
        ),
        MarineVehicleConfig(vehicle_id="sim-rov-01", vehicle_type=MarineVehicleType.ROV),
        MarineVehicleConfig(vehicle_id="sim-auv-01", vehicle_type=MarineVehicleType.AUV),
    ))
    usv = plugin.vehicle("sim-usv-01")
    usv.set_gnss_fix(0.0, 0.0)
    usv.set_route([(5.0, 0.0)])
    samples = 0
    for _ in range(3):
        samples += len(plugin.tick(spec.dt_s))
    return (
        {
            "obstacle_detected": usv._obstacle_event is not None,
            "hold_state": usv.navigator.state.value == "HOLD",
            "no_waypoint_advance": usv.navigator._index == 0,
        },
        {"obstacle_event": usv._obstacle_event, "state": usv.navigator.state.value},
        samples,
    )


def _usv_comm_interruption(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    plugin, _ = _make_plugin()
    usv = plugin.vehicle("sim-usv-01")
    usv.set_gnss_fix(0.0, 0.0)
    usv.set_link_state("LOST")
    samples = 0
    for _ in range(3):
        samples += len(plugin.tick(spec.dt_s))
    return (
        {
            "comm_loss_detected": usv.safety_decision.comm_loss,
            "comm_loss_alarm": "COMM_LOSS" in usv.alarms,
            "degraded_state": usv.safety_decision.state.value == "DEGRADED",
        },
        {"safety_state": usv.safety_decision.state.value, "alarms": list(usv.alarms)},
        samples,
    )


def _usv_battery_warning(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    plugin, _ = _make_plugin(configs=(
        MarineVehicleConfig(
            vehicle_id="sim-usv-01", vehicle_type=MarineVehicleType.USV,
            initial_battery_pct=25.0, battery_reserve_pct=25.0,
            metadata={"battery_drain_pct_per_s": 1.0},
        ),
        MarineVehicleConfig(vehicle_id="sim-rov-01", vehicle_type=MarineVehicleType.ROV),
        MarineVehicleConfig(vehicle_id="sim-auv-01", vehicle_type=MarineVehicleType.AUV),
    ))
    usv = plugin.vehicle("sim-usv-01")
    samples = 0
    for _ in range(3):
        samples += len(plugin.tick(spec.dt_s))
    return (
        {
            "reserve_warning": "BATTERY_RESERVE_WARNING" in usv.alarms,
            "battery_decreased": usv.battery_pct is not None and usv.battery_pct < 25.0,
        },
        {"battery_pct": usv.battery_pct, "alarms": list(usv.alarms)},
        samples,
    )


# --- ROV handlers ---------------------------------------------------------

def _rov_tethered_operation(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    plugin, _ = _make_plugin()
    rov = plugin.vehicle("sim-rov-01")
    rov.set_tether(True)
    rov.handle_command(_command("SET_DEPTH", "sim-rov-01", {"depth_m": 4.0}))
    rov.handle_command(_command("SET_HEADING", "sim-rov-01", {"heading_deg": 180.0}))
    samples = 0
    for _ in range(spec.steps):
        samples += len(plugin.tick(spec.dt_s))
    return (
        {
            "tether_connected": rov.tether_connected is True,
            "depth_setpoint_applied": rov.depth_setpoint_m == 4.0,
            "heading_setpoint_applied": rov.heading_setpoint_deg == 180.0,
            "link_connected": rov.link_state.value == "CONNECTED",
        },
        {"depth_m": rov.pose.z_m, "heading_deg": rov.pose.yaw_deg},
        samples,
    )


def _rov_depth_control(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    plugin, _ = _make_plugin()
    rov = plugin.vehicle("sim-rov-01")
    rov.set_tether(True)
    rov.pose.z_m = 0.0
    rov.handle_command(_command("SET_DEPTH", "sim-rov-01", {"depth_m": 6.0}))
    samples = 0
    for _ in range(spec.steps):
        samples += len(plugin.tick(spec.dt_s))
    return (
        {
            "depth_approached_setpoint": rov.pose.z_m is not None and rov.pose.z_m > 5.0,
            "six_dof_state_present": "six_dof" in rov.navigation_diagnostics(),
        },
        {"depth_m": rov.pose.z_m, "setpoint_m": rov.depth_setpoint_m},
        samples,
    )


def _rov_sensor_failure(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    plugin, _ = _make_plugin()
    rov = plugin.vehicle("sim-rov-01")
    bus = rov.sensors
    bus.register(SimulatedSensor(SensorKind.PRESSURE_DEPTH, lambda _: 3.0, seed=1))
    bus.sample(SensorKind.PRESSURE_DEPTH, 0.0)
    # Inject an implausible depth reading (negative depth violates configured minimum).
    bus._sensors[SensorKind.PRESSURE_DEPTH].set_override(-50.0)
    samples = 0
    for t in range(1, spec.steps):
        bus.sample(SensorKind.PRESSURE_DEPTH, float(t) * spec.dt_s)
        samples += len(plugin.tick(spec.dt_s))
    return (
        {
            "sensor_isolated": bus.isolation_active(SensorKind.PRESSURE_DEPTH),
            "no_fabricated_value": bus.value(SensorKind.PRESSURE_DEPTH) is None,
            "fault_isolation_alerted": any(
                "SENSOR_ISOLATED" in alarm for alarm in rov.alarms
            ),
        },
        {"isolated": [k.value for k in bus.isolated()], "alarms": list(rov.alarms)},
        samples,
    )


def _rov_acoustic_comm_delay(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    profiles = default_profiles()
    profiles[TransportKind.ACOUSTIC_MODEM] = TransportProfile(
        TransportKind.ACOUSTIC_MODEM, underwater_capable=True, latency_s=2.0,
        packet_loss_prob=0.0, bandwidth_bits_per_s=200.0, max_payload_bytes=64,
    )
    plugin, transport = _make_plugin(transport_profiles=profiles)
    transport.register_node(MarineNode("gcs", base_station=True, surface_relay=True))
    msg = MarineMessage(
        message_id="rov-acoustic-1", src="sim-rov-01", dst="gcs", kind="status",
        payload={"depth_m": 3.0}, priority=MessagePriority.HIGH, created_at_s=0.0,
        transport=TransportKind.ACOUSTIC_MODEM,
    )
    delivery = transport.send(plugin.integrity.sign(msg), now_s=0.0)
    early = transport.drain(0.5)
    late = transport.drain(2.5)
    return (
        {
            "initial_delay": delivery.status is DeliveryStatus.DELAYED,
            "no_early_delivery": len(early) == 0,
            "delivered_after_latency": any(d.delivered for d in late),
        },
        {"initial_status": delivery.status.value, "delayed_at_s": delivery.at_s,
         "late": [d.status.value for d in late]},
        len(plugin.collect_telemetry()),
    )


def _rov_tether_interruption(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    plugin, _ = _make_plugin()
    rov = plugin.vehicle("sim-rov-01")
    rov.set_tether(True)
    rov.set_tether(False)
    samples = 0
    for _ in range(spec.steps):
        samples += len(plugin.tick(spec.dt_s))
    return (
        {
            "comm_loss": rov.safety_decision.comm_loss,
            "recovery_pending": rov.recovery_status.value == "PENDING",
            "tether_health_interrupted": rov.tether_diagnostics["health"] == "INTERRUPTED",
        },
        {"tether": rov.tether_diagnostics, "recovery": rov.recovery_status.value},
        samples,
    )


def _rov_leak_alarm(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    plugin, _ = _make_plugin()
    rov = plugin.vehicle("sim-rov-01")
    rov.set_leak(True)
    samples = 0
    for _ in range(spec.steps):
        samples += len(plugin.tick(spec.dt_s))
    return (
        {
            "leak_alarm": "LEAK_ALARM" in rov.alarms,
            "recovery_recommended": rov.safety_decision.recovery_recommended,
            "abort_recommended": rov.safety_decision.abort_recommended,
        },
        {"alarms": list(rov.alarms), "safety": rov.safety_decision.state.value},
        samples,
    )


def _rov_recovery_workflow(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    plugin, _ = _make_plugin()
    rov = plugin.vehicle("sim-rov-01")
    rov.set_tether(False)
    in_progress = rov.begin_recovery()
    finished = rov.complete_recovery(success=True)
    samples = len(plugin.tick(spec.dt_s))
    return (
        {
            "in_progress": in_progress.value == "IN_PROGRESS",
            "recovered": finished.value == "RECOVERED",
        },
        {"in_progress": in_progress.value, "finished": finished.value},
        samples,
    )


# --- AUV handlers ---------------------------------------------------------

def _auv_autonomous_mission(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    from .mission import MarineMissionPlan, MissionStep, StepKind

    plugin, _ = _make_plugin()
    auv = plugin.vehicle("sim-auv-01")
    plan = MarineMissionPlan(
        mission_id="sim-auv-msn-1",
        vehicle_type=MarineVehicleType.AUV,
        steps=(MissionStep("leg-1", StepKind.WAYPOINT, 5.0, 0.0, 10.0),),
        battery_reserve_pct=20.0,
        configured_depth_limit_m=100.0,
    )
    plugin.missions.create(plan)
    plugin.missions.start(plan.mission_id)
    # Initial underwater position comes from an acoustic fix, never GNSS.
    auv.apply_acoustic_fix((0.0, 0.0, 10.0), uncertainty_m=2.0)
    auv.set_velocities(east_m_s=0.5)
    samples = 0
    for _ in range(spec.steps):
        samples += len(plugin.tick(spec.dt_s))
    return (
        {
            "mission_executing": plugin.missions.status(plan.mission_id).canonical_state == "EXECUTING",
            "no_underwater_gnss": auv.pose.position_kind.value != "GNSS_SURFACE_FIX",
            "dead_reckoning_used": auv.pose.x_m is not None and auv.pose.x_m > 0.0,
        },
        {"x_m": auv.pose.x_m, "state": plugin.missions.status(plan.mission_id).canonical_state},
        samples,
    )


def _auv_dead_reckoning_drift(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    configs = _base_configs()
    configs = (
        configs[0], configs[1],
        MarineVehicleConfig(
            vehicle_id="sim-auv-01", vehicle_type=MarineVehicleType.AUV,
            metadata={"uncertainty_growth_m_per_s": 0.5, "velocity_east_m_s": 0.2},
        ),
    )
    plugin, _ = _make_plugin(configs=configs)
    auv = plugin.vehicle("sim-auv-01")
    initial_uncertainty = auv.pose.uncertainty_m
    samples = 0
    for _ in range(spec.steps):
        samples += len(plugin.tick(spec.dt_s))
    return (
        {
            "uncertainty_grows": auv.pose.uncertainty_m is not None and (
                initial_uncertainty or 0.0
            ) < auv.pose.uncertainty_m,
            "no_gnss_underwater": auv.pose.position_kind.value != "GNSS_SURFACE_FIX",
        },
        {"initial_uncertainty_m": initial_uncertainty,
         "final_uncertainty_m": auv.pose.uncertainty_m},
        samples,
    )


def _auv_dvl_unavailable(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    plugin, _ = _make_plugin()
    auv = plugin.vehicle("sim-auv-01")
    auv.apply_dvl(None, None)
    samples = len(plugin.tick(spec.dt_s))
    return (
        {
            "dvl_unavailable_reported": auv.dvl_available is False,
            "fusion_source_unavailable": auv.navigator._last_fusion_source == "DVL_UNAVAILABLE",
        },
        {"dvl_available": auv.dvl_available,
         "fusion_source": auv.navigator._last_fusion_source},
        samples,
    )


def _auv_acoustic_positioning_update(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    plugin, _ = _make_plugin()
    auv = plugin.vehicle("sim-auv-01")
    applied = auv.apply_acoustic_fix((12.0, 4.0, 15.0), uncertainty_m=1.5)
    samples = len(plugin.tick(spec.dt_s))
    return (
        {
            "acoustic_fix_applied": applied > 0,
            "position_kind_acoustic": auv.pose.position_kind.value == "ACOUSTIC_FIX",
            "uncertainty_updated": auv.pose.uncertainty_m == 1.5,
            "not_gnss": auv.pose.position_kind.value != "GNSS_SURFACE_FIX",
        },
        {"position_kind": auv.pose.position_kind.value,
         "x_m": auv.pose.x_m, "uncertainty_m": auv.pose.uncertainty_m},
        samples,
    )


def _auv_comm_blackout(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    plugin, _ = _make_plugin()
    auv = plugin.vehicle("sim-auv-01")
    auv.set_link_state(LinkState.LOST.value)
    samples = 0
    for _ in range(spec.steps):
        samples += len(plugin.tick(spec.dt_s))
    return (
        {
            "comm_loss": auv.safety_decision.comm_loss,
            "navigation_continues": auv.mission_phase is not None,
        },
        {"safety_state": auv.safety_decision.state.value, "alarms": list(auv.alarms)},
        samples,
    )


def _auv_battery_reserve_warning(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    configs = _base_configs()
    configs = (
        configs[0], configs[1],
        MarineVehicleConfig(
            vehicle_id="sim-auv-01", vehicle_type=MarineVehicleType.AUV,
            initial_battery_pct=20.0, battery_reserve_pct=22.0,
        ),
    )
    plugin, _ = _make_plugin(configs=configs)
    auv = plugin.vehicle("sim-auv-01")
    auv.mission_phase = MissionPhase.EXECUTING
    samples = 0
    for _ in range(spec.steps):
        samples += len(plugin.tick(spec.dt_s))
    return (
        {
            "reserve_warning": "BATTERY_RESERVE_WARNING" in auv.alarms,
            "abort_recommended": auv.safety_decision.abort_recommended,
        },
        {"battery_pct": auv.battery_pct, "alarms": list(auv.alarms)},
        samples,
    )


def _auv_mission_abort_recovery(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    from .mission import MarineMissionPlan, MissionStep

    plugin, _ = _make_plugin()
    auv = plugin.vehicle("sim-auv-01")
    plan = MarineMissionPlan(
        mission_id="sim-auv-abort-1",
        vehicle_type=MarineVehicleType.AUV,
        steps=(MissionStep("leg-1"),),
        battery_reserve_pct=20.0,
    )
    plugin.missions.create(plan)
    plugin.missions.start(plan.mission_id)
    aborted = plugin.missions.abort(plan.mission_id, "simulated abort trigger")
    recovery = plugin.missions.start_recovery(plan.mission_id)
    finished = plugin.missions.finish_recovery(plan.mission_id, success=True)
    samples = len(plugin.tick(spec.dt_s))
    return (
        {
            "mission_aborted": aborted.canonical_state == "ABORTED",
            "recovery_started": recovery.recovery_status.value == "IN_PROGRESS",
            "recovery_completed": finished.recovery_status.value == "RECOVERED",
            "report_available": aborted.report.get("state") == "ABORTED",
        },
        {"state": finished.canonical_state, "recovery": finished.recovery_status.value},
        samples,
    )


# --- AeroMesh communication handlers --------------------------------------

def _mesh_latency(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    profiles = default_profiles()
    profiles[TransportKind.ACOUSTIC_MODEM] = TransportProfile(
        TransportKind.ACOUSTIC_MODEM, underwater_capable=True, latency_s=3.0,
        packet_loss_prob=0.0, bandwidth_bits_per_s=100.0,
    )
    plugin, transport = _make_plugin(transport_profiles=profiles)
    msg = MarineMessage(
        message_id="mesh-latency-1", src="sim-auv-01", dst="sim-usv-01", kind="telemetry",
        payload={"battery_pct": 55.0}, priority=MessagePriority.TELEMETRY,
        created_at_s=0.0, transport=TransportKind.ACOUSTIC_MODEM,
    )
    delivery = transport.send(plugin.integrity.sign(msg), now_s=0.0)
    early = transport.drain(1.0, include_telemetry=True)
    late = transport.drain(3.5, include_telemetry=True)
    return (
        {
            "delayed_telemetry": delivery.status is DeliveryStatus.DELAYED,
            "delivered_after_latency": any(d.delivered for d in late),
            "no_early_delivery": len(early) == 0,
        },
        {"initial": delivery.status.value, "late": [d.status.value for d in late]},
        len(plugin.collect_telemetry()),
    )


def _mesh_packet_loss(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    profiles = default_profiles()
    profiles[TransportKind.ACOUSTIC_MODEM] = TransportProfile(
        TransportKind.ACOUSTIC_MODEM, underwater_capable=True,
        latency_s=0.0, packet_loss_prob=1.0,
    )
    plugin, transport = _make_plugin(transport_profiles=profiles)
    dropped = 0
    for idx in range(5):
        msg = MarineMessage(
            message_id=f"mesh-loss-{idx}", src="sim-auv-01", dst="sim-usv-01",
            kind="data", payload={"seq": idx}, created_at_s=0.0,
            transport=TransportKind.ACOUSTIC_MODEM,
        )
        result = transport.send(plugin.integrity.sign(msg), now_s=0.0)
        if result.status is DeliveryStatus.DROPPED:
            dropped += 1
    return (
        {"all_dropped": dropped == 5, "loss_counted": transport.diagnostics()["statistics"]["dropped"] == 5},
        {"dropped": dropped},
        len(plugin.collect_telemetry()),
    )


def _mesh_network_partition(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    plugin, transport = _make_plugin()
    transport.register_node(MarineNode("gcs", base_station=True, surface_relay=True))
    for peer in ("sim-usv-01", "sim-rov-01", "gcs"):
        transport.set_link("sim-auv-01", peer, "PARTITIONED")
    partitions = transport.partitions()
    msg = MarineMessage(
        message_id="mesh-part-1", src="sim-auv-01", dst="gcs", kind="status",
        payload={"note": "blackout"}, created_at_s=0.0,
        transport=TransportKind.ACOUSTIC_MODEM,
    )
    blocked = transport.send(plugin.integrity.sign(msg), now_s=0.0)
    recovered = transport.sync_on_reconnect(10.0)
    return (
        {
            "partition_detected": partitions > 0,
            "no_route_during_partition": blocked.status in (
                DeliveryStatus.NO_ROUTE, DeliveryStatus.QUEUED
            ),
            "reconnected_and_synced": any(d.delivered for d in recovered),
        },
        {"partitions_before": partitions, "partitions_after": transport.partitions(),
         "blocked": blocked.status.value,
         "recovered": [d.status.value for d in recovered]},
        len(plugin.collect_telemetry()),
    )


def _mesh_surface_relay(spec: ScenarioSpec) -> tuple[dict[str, bool], dict[str, Any], int]:
    plugin, transport = _make_plugin()
    transport.register_node(MarineNode("gcs", base_station=True, surface_relay=True))
    # Direct underwater -> GCS link lost; USV surface relay remains usable.
    transport.set_link("sim-auv-01", "gcs", "LOST")
    msg = MarineMessage(
        message_id="mesh-relay-1", src="sim-auv-01", dst="gcs", kind="status",
        payload={"depth_m": 8.0}, created_at_s=0.0,
        transport=TransportKind.ACOUSTIC_MODEM,
    )
    delivery = transport.send(plugin.integrity.sign(msg), now_s=0.0)
    forbidden = MarineMessage(
        message_id="mesh-forbidden-1", src="sim-auv-01", dst="gcs", kind="status",
        payload={}, created_at_s=0.0, transport=TransportKind.SURFACE_RF,
    )
    rejected = transport.send(plugin.integrity.sign(forbidden), now_s=0.0)
    return (
        {
            "relay_path_used": "sim-usv-01" in delivery.path,
            "delivered": delivery.delivered,
            "underwater_surface_rf_rejected": rejected.status is DeliveryStatus.REJECTED_CONSTRAINT,
        },
        {"path": list(delivery.path), "forbidden_status": rejected.status.value,
         "forbidden_reason": rejected.reason},
        len(plugin.collect_telemetry()),
    )


_HANDLERS: dict[str, Callable[[ScenarioSpec], tuple[dict[str, bool], dict[str, Any], int]]] = {
    "usv_normal_waypoint": _usv_normal_waypoint,
    "usv_current_wave_disturbance": _usv_current_wave_disturbance,
    "usv_gnss_loss": _usv_gnss_loss,
    "usv_obstacle_detection": _usv_obstacle_detection,
    "usv_comm_interruption": _usv_comm_interruption,
    "usv_battery_warning": _usv_battery_warning,
    "rov_tethered_operation": _rov_tethered_operation,
    "rov_depth_control": _rov_depth_control,
    "rov_sensor_failure": _rov_sensor_failure,
    "rov_acoustic_comm_delay": _rov_acoustic_comm_delay,
    "rov_tether_interruption": _rov_tether_interruption,
    "rov_leak_alarm": _rov_leak_alarm,
    "rov_recovery_workflow": _rov_recovery_workflow,
    "auv_autonomous_mission": _auv_autonomous_mission,
    "auv_dead_reckoning_drift": _auv_dead_reckoning_drift,
    "auv_dvl_unavailable": _auv_dvl_unavailable,
    "auv_acoustic_positioning_update": _auv_acoustic_positioning_update,
    "auv_comm_blackout": _auv_comm_blackout,
    "auv_battery_reserve_warning": _auv_battery_reserve_warning,
    "auv_mission_abort_recovery": _auv_mission_abort_recovery,
    "mesh_latency": _mesh_latency,
    "mesh_packet_loss": _mesh_packet_loss,
    "mesh_network_partition": _mesh_network_partition,
    "mesh_surface_relay": _mesh_surface_relay,
}


__all__ = [
    "AEROMESH_SCENARIOS",
    "ALL_SCENARIOS",
    "AUV_SCENARIOS",
    "ROV_SCENARIOS",
    "SIMULATION_LABEL",
    "USV_SCENARIOS",
    "MarineScenarioRunner",
    "ScenarioResult",
    "ScenarioSpec",
]
