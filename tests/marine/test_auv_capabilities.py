"""AUV dead reckoning, DVL, acoustic/SBL-USBL, uncertainty, depth limit."""

from __future__ import annotations

from ss_droneos.domains.marine import MarineVehicleConfig, PositionKind
from ss_droneos.domains.marine.plugin import MarineDomainPlugin
from ss_droneos.domains.marine.types import MissionPhase


def _auv(**metadata):
    plugin = MarineDomainPlugin(
        configs=(MarineVehicleConfig(
            vehicle_id="a1", vehicle_type="AUV",
            configured_depth_limit_m=50.0, battery_reserve_pct=20.0,
            metadata=metadata,
        ),),
        clock=lambda: 0.0,
    )
    plugin.start()
    return plugin, plugin.vehicle("a1")


def test_auv_never_uses_underwater_gnss():
    plugin, auv = _auv()
    assert auv.navigator.underwater_gnss_used is False
    for cap in (
        "marine.imu_dead_reckoning", "marine.dvl_interface",
        "marine.acoustic_positioning_interface", "marine.sbl_usbl_interface",
        "marine.navigation_uncertainty", "marine.configured_depth_limit",
    ):
        assert cap in auv.capabilities
    auv.apply_acoustic_fix((1.0, 2.0, 10.0), uncertainty_m=2.0)
    env = auv.telemetry()
    assert env.payload["underwater_gnss_used"] is False
    assert env.payload["position_kind"] == PositionKind.ACOUSTIC_FIX.value
    assert auv.pose.position_kind is not PositionKind.GNSS_SURFACE_FIX


def test_auv_dead_reckoning_and_uncertainty():
    plugin, auv = _auv(uncertainty_growth_m_per_s=0.4, velocity_east_m_s=0.3)
    auv.apply_acoustic_fix((0.0, 0.0, 10.0), uncertainty_m=1.0)
    plugin.tick(1.0)
    assert auv.pose.x_m == 0.3
    assert auv.pose.uncertainty_m == 1.4
    assert auv.pose.position_kind is PositionKind.UNDERWATER_ESTIMATE


def test_auv_dvl_and_acoustic_fusion():
    plugin, auv = _auv()
    auv.apply_acoustic_fix((0.0, 0.0, 10.0), uncertainty_m=2.0)
    auv.apply_dvl(0.4, -0.2, dt_s=1.0, uncertainty_m=0.8)
    assert auv.dvl_available is True
    assert (auv.pose.x_m, auv.pose.y_m) == (0.4, -0.2)
    assert auv.pose.uncertainty_m == 0.8
    auv.apply_dvl(None, None)
    assert auv.dvl_available is False
    assert auv.navigator._last_fusion_source == "DVL_UNAVAILABLE"

    # Acoustic fixes honor configured latency; no GNSS fallback.
    auv.navigator.acoustic_delay_s = 2.0
    auv.navigator.request_acoustic_fix((9.0, 9.0, 12.0), uncertainty_m=0.5, now_s=10.0)
    assert auv.navigator.apply_due_acoustic_fixes(11.0) == 0
    assert auv.navigator.apply_due_acoustic_fixes(12.0) == 1
    assert auv.pose.position_kind is PositionKind.ACOUSTIC_FIX


def test_auv_configured_depth_limit_enforcement():
    plugin, auv = _auv()
    assert auv.navigator.clamp_depth_command(80.0) == 50.0
    auv.apply_acoustic_fix((0.0, 0.0, 60.0))
    decision = auv.update_safety()
    assert auv.navigator.depth_limit_breached is True
    assert "CONFIGURED_DEPTH_LIMIT_BREACH" in decision.alarms
    assert decision.abort_recommended is True


def test_auv_mission_pause_resume_abort_and_reporting():
    from ss_droneos.domains.marine.mission import MarineMissionPlan, MissionStep

    plugin, auv = _auv()
    plan = MarineMissionPlan(
        mission_id="auv-msn", vehicle_type="AUV",
        steps=(MissionStep("leg1"), MissionStep("leg2")),
        battery_reserve_pct=20.0,
    )
    plugin.missions.create(plan)
    plugin.missions.start(plan.mission_id)
    auv.mission_phase = MissionPhase.EXECUTING
    assert plugin.missions.pause(plan.mission_id).canonical_state == "PAUSED"
    assert plugin.missions.resume(plan.mission_id).canonical_state == "EXECUTING"
    evaluation = plugin.missions.evaluate_conditions(
        plan.mission_id, battery_pct=10.0, at_waypoint=False
    )
    assert evaluation["aborted"] is True
    status = plugin.missions.status(plan.mission_id)
    assert status.canonical_state == "ABORTED"
    assert status.report["state"] == "ABORTED"
    plugin.missions.start_recovery(plan.mission_id)
    assert plugin.missions.finish_recovery(plan.mission_id, success=True).recovery_status.value == "RECOVERED"


def test_auv_comm_blackout_preserves_navigation_estimate():
    plugin, auv = _auv()
    auv.apply_acoustic_fix((3.0, 4.0, 12.0))
    auv.set_link_state("LOST")
    plugin.tick(0.5)
    assert auv.safety_decision.comm_loss is True
    assert auv.pose.x_m == 3.0
    assert auv.pose.position_kind is PositionKind.ACOUSTIC_FIX
