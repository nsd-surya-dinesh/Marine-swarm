"""Phase 5 — Vehicle modes, safety policies, recovery and mission abort."""

from __future__ import annotations

import pytest

from ss_droneos.domains.marine.events import MarineEventBus, MarineEventKind
from ss_droneos.domains.marine.mission import MarineMissionManager, MarineMissionPlan, MissionStep
from ss_droneos.domains.marine.policies import (
    EmergencyRecoveryPolicy,
    MissionSafetyGate,
    RecoveryAction,
    SAFETY_POLICIES,
    VehicleMode,
    VehicleModeManager,
    VehicleSafetyPolicy,
)
from ss_droneos.domains.marine.safety import SafetyDecision
from ss_droneos.domains.marine.types import MarineSafetyState, MarineVehicleType, RecoveryStatus


@pytest.mark.parametrize("kind", [MarineVehicleType.USV, MarineVehicleType.ROV, MarineVehicleType.AUV])
def test_safety_policies_have_no_invented_limits(kind):
    pol = SAFETY_POLICIES[kind]
    assert pol.battery_reserve_pct is None
    assert pol.configured_depth_limit_m is None
    assert pol.max_uncertainty_m is None
    assert pol.notes


def test_vehicle_mode_transitions_and_estop_precedence():
    bus = MarineEventBus()
    mgr = VehicleModeManager("USV", bus=bus)
    assert mgr.transition(VehicleMode.SURFACE_TRANSIT) is True
    assert mgr.transition(VehicleMode.AUV_MISSION) is False  # wrong domain
    assert mgr.transition(VehicleMode.GNSS_DENIED_SAFE) is True
    mgr.set_estop(True)
    assert mgr.mode is VehicleMode.SOFTWARE_ESTOP
    assert mgr.transition(VehicleMode.SURFACE_HOLD) is False
    mgr.set_estop(False)
    assert mgr.mode is VehicleMode.IDLE
    assert len(bus.history(MarineEventKind.VEHICLE_STATE)) >= 4


def test_recovery_actions_for_each_vehicle():
    policy = EmergencyRecoveryPolicy()
    usv = policy.evaluate(vehicle_type="USV", gnss_available=False, home_configured=True)
    assert usv.action is RecoveryAction.RETURN_TO_HOME
    rov = policy.evaluate(vehicle_type="ROV", comm_loss=True)
    assert rov.action is RecoveryAction.TETHER_RECOVERY
    auv = policy.evaluate(vehicle_type="AUV", leak_detected=True)
    assert auv.action is RecoveryAction.SURFACE_RECOVERY and auv.abort_mission is True
    depth = policy.evaluate(vehicle_type="AUV", depth_limit_breached=True,
                            configured_depth_limit_m=50.0)
    assert depth.action is RecoveryAction.CONFIGURED_DEPTH_ASCENT and depth.abort_mission is True
    estop = policy.evaluate(vehicle_type="USV",
                            safety=SafetyDecision(state=MarineSafetyState.ESTOP_SOFTWARE, estop_software=True))
    assert estop.action is RecoveryAction.SOFTWARE_ESTOP_REQUIRED


def test_mission_safety_gate_aborts_and_audits():
    bus = MarineEventBus()
    missions = MarineMissionManager(clock=lambda: 0.0)
    plan = MarineMissionPlan("gate-msn", MarineVehicleType.AUV,
                             (MissionStep("leg1"),), battery_reserve_pct=25.0)
    missions.create(plan)
    missions.start(plan.mission_id)
    gate = MissionSafetyGate(missions, bus=bus, policies={
        MarineVehicleType.AUV: VehicleSafetyPolicy(
            MarineVehicleType.AUV, battery_reserve_pct=25.0, configured_depth_limit_m=40.0
        )
    })
    decision = gate.evaluate(plan.mission_id, vehicle_type="AUV", battery_pct=10.0)
    assert decision.abort_mission is True
    assert missions.status(plan.mission_id).canonical_state == "ABORTED"
    assert decision.recovery_status is RecoveryStatus.PENDING
    assert len(bus.history(MarineEventKind.RECOVERY)) == 1
