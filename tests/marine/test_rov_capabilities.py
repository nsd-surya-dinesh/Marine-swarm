"""ROV 6-DOF, thruster allocation, tether, depth/heading, leak and recovery."""

from __future__ import annotations

from ss_droneos.domains.marine import (
    ActuatorCommand,
    MarineVehicleConfig,
    ThrusterAllocation,
)
from ss_droneos.domains.marine.plugin import MarineDomainPlugin
from ss_droneos.sdk.contracts import CommandEnvelope, CommandSource, DomainKind


def _rov(**metadata):
    plugin = MarineDomainPlugin(
        configs=(MarineVehicleConfig(vehicle_id="r1", vehicle_type="ROV", metadata=metadata),),
        clock=lambda: 0.0,
    )
    plugin.start()
    return plugin, plugin.vehicle("r1")


def _cmd(kind, payload=None):
    return CommandEnvelope(
        command_id=f"r-{kind}",
        kind=kind,
        source=CommandSource.SYSTEM,
        target_vehicle_id="r1",
        target_domain=DomainKind.SIMULATION,
        issued_at=0.0,
        payload=dict(payload or {}),
    )


def test_rov_six_dof_and_interface_caps():
    plugin, rov = _rov()
    diag = rov.navigation_diagnostics()
    assert set(diag["six_dof"]) == {
        "x_m", "y_m", "z_m", "roll_deg", "pitch_deg", "yaw_deg"
    }
    for capability in (
        "marine.six_dof_state", "marine.thruster_allocation_interface",
        "marine.depth_control_interface", "marine.heading_control_interface",
        "marine.tethered_control_interface", "marine.camera_lighting_interface",
        "marine.temperature_leak_detection", "marine.internal_pressure_monitoring",
        "marine.estop_software_state", "marine.recovery_workflow",
    ):
        assert capability in rov.capabilities
    assert rov.actuators.allocation.configured is False


def test_rov_thruster_allocation_requires_configuration():
    plugin, rov = _rov()
    ack = rov.actuators.apply(ActuatorCommand("a1", surge=1.0))
    assert ack.accepted is False and ack.status == "NOT_CONFIGURED"
    allocation = ThrusterAllocation(
        matrix=((1.0, 0.0, 0.0, 0.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0, 0.0, 0.0)),
        min_output=-1.0, max_output=1.0, channel_names=("c1", "c2"),
    )
    rov.actuators.configure_allocation(allocation)
    ack = rov.actuators.apply(ActuatorCommand("a2", surge=0.5, heave=2.0))
    assert ack.accepted is True
    assert ack.applied is True
    assert rov.actuators._last_outputs == (0.5, 1.0)


def test_rov_depth_heading_camera_lighting_commands():
    plugin, rov = _rov(camera_available=True, lighting_available=True)
    assert rov.handle_command(_cmd("SET_DEPTH", {"depth_m": 5.0})).accepted
    assert rov.handle_command(_cmd("SET_HEADING", {"heading_deg": 270.0})).accepted
    assert rov.handle_command(_cmd("ACTUATOR_COMMAND", {"lighting_level": 0.5, "camera_trigger": True})).accepted
    rov.pose.z_m = 0.0  # simulated initial depth estimate (never fabricated)
    rov.pose.yaw_deg = 0.0
    plugin.tick(0.5)
    assert rov.pose.z_m is not None and rov.pose.z_m < 5.0
    assert rov.pose.yaw_deg == 315.0  # shortest-turn step toward 270 deg


def test_rov_tether_health_and_comm_loss_recovery():
    plugin, rov = _rov()
    rov.set_tether(True)
    assert rov.tether_diagnostics["health"] == "CONNECTED"
    rov.set_tether(False)
    assert rov.tether_diagnostics["health"] == "INTERRUPTED"
    assert rov.safety_decision.comm_loss is True
    assert rov.recovery_status.value == "PENDING"
    rov.begin_recovery()
    assert rov.recovery_status.value == "IN_PROGRESS"
    rov.complete_recovery(success=True)
    assert rov.recovery_status.value == "RECOVERED"


def test_rov_leak_internal_pressure_and_software_estop():
    plugin, rov = _rov()
    rov.internal_pressure_pa = 101325.0
    rov.set_leak(True)
    plugin.tick(0.5)
    decision = rov.update_safety()
    assert "LEAK_ALARM" in decision.alarms
    assert decision.abort_recommended is True
    assert rov.handle_command(_cmd("EMERGENCY_STOP")).accepted is True
    assert rov.actuators.estop_active is True
    ack = rov.handle_command(_cmd("SET_DEPTH", {"depth_m": 2.0}))
    assert ack.accepted is False
    assert "physical power isolation" not in ack.reason
    assert rov.handle_command(_cmd("RESET_SIMULATION")).accepted is True
    assert rov.actuators.estop_active is False
