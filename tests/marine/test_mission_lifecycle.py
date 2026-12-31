"""Marine mission lifecycle tests over canonical MissionService."""

from __future__ import annotations

import pytest

from ss_droneos.domains.marine.mission import (
    MarineMissionManager,
    MarineMissionPlan,
    MissionStep,
    StepKind,
)
from ss_droneos.domains.marine.types import MarineVehicleType
from ss_droneos.mission.service import MissionService


def _manager():
    service = MissionService()
    manager = MarineMissionManager(service=service, clock=lambda: 0.0)
    plan = MarineMissionPlan(
        mission_id="m1", vehicle_type=MarineVehicleType.AUV,
        steps=(MissionStep("leg1", StepKind.WAYPOINT, 1.0, 2.0, 5.0),
               MissionStep("leg2", StepKind.RETURN_TO_HOME)),
        battery_reserve_pct=20.0, configured_depth_limit_m=50.0,
        abort_on_comm_loss=True,
    )
    return manager, manager.create(plan)


def test_mission_create_start_pause_resume_complete():
    manager, status = _manager()
    assert status.canonical_state == "ASSIGNED"
    assert status.phase.value == "PLANNING"
    assert status.step_count == 2
    assert manager.start("m1").canonical_state == "EXECUTING"
    assert manager.pause("m1").canonical_state == "PAUSED"
    assert manager.resume("m1").canonical_state == "EXECUTING"
    assert manager.evaluate_conditions("m1", at_waypoint=True)["advanced"] is True
    assert manager.current_step["step_name"] == "leg2"
    assert manager.evaluate_conditions("m1", at_waypoint=True)["advanced"] is True
    finished = manager.status("m1")
    assert finished.canonical_state == "COMPLETED"
    assert finished.report["state"] == "COMPLETED"


def test_mission_abort_on_battery_depth_estop_comm_loss():
    for idx, kwargs in enumerate((
        {"battery_pct": 15.0},
        {"depth_m": 60.0},
        {"estop_software": True},
        {"comm_loss": True},
    )):
        manager = MarineMissionManager(service=MissionService(), clock=lambda: 0.0)
        plan = MarineMissionPlan(
            mission_id=f"abort-{idx}", vehicle_type=MarineVehicleType.AUV,
            steps=(MissionStep("leg"),), battery_reserve_pct=20.0,
            configured_depth_limit_m=50.0, abort_on_comm_loss=True,
        )
        manager.create(plan)
        manager.start(plan.mission_id)
        result = manager.evaluate_conditions(plan.mission_id, **kwargs)
        assert result["aborted"] is True
        assert manager.status(plan.mission_id).canonical_state == "ABORTED"


def test_mission_recovery_reporting():
    manager, _ = _manager()
    manager.start("m1")
    aborted = manager.abort("m1", "simulated abort")
    assert aborted.canonical_state == "ABORTED"
    assert aborted.abort_reason == "simulated abort"
    assert manager.start_recovery("m1").recovery_status.value == "IN_PROGRESS"
    assert manager.finish_recovery("m1", success=True).recovery_status.value == "RECOVERED"
    assert manager.status("m1").report["abort_reason"] == "simulated abort"


def test_duplicate_mission_rejected():
    manager, _ = _manager()
    with pytest.raises(ValueError):
        manager.create(MarineMissionPlan("m1", MarineVehicleType.AUV, (MissionStep("x"),)))
