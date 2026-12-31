"""Surface and underwater navigation interface tests."""

from __future__ import annotations

import pytest

from ss_droneos.domains.marine.navigation import (
    UNDERWATER_GNSS_FORBIDDEN,
    MarinePose6DOF,
    SurfaceNavigator,
    UnderwaterNavigator,
)
from ss_droneos.domains.marine.types import PositionKind


def test_surface_navigator_waypoints_and_rth():
    nav = SurfaceNavigator(home_position=(0.0, 0.0), waypoint_tolerance_m=0.1)
    nav.set_gnss_available(True)
    nav.set_route([(2.0, 0.0), (4.0, 0.0)])
    pose = MarinePose6DOF(x_m=0.0, y_m=0.0, position_kind=PositionKind.GNSS_SURFACE_FIX)
    nav.step(pose, 1.0)
    assert nav.state.value == "WAYPOINT"
    assert nav.current_waypoint == (4.0, 0.0)
    nav.step(pose, 1.0)
    assert nav.route_complete is True
    assert nav.trigger_rth() is True
    assert nav.rth_target == (0.0, 0.0)
    for _ in range(4):
        nav.step(pose, 1.0)
    assert nav.state.value == "IDLE"


def test_surface_geofence_and_gnss_loss_degraded():
    nav = SurfaceNavigator(geofence={"min_x": 0.0, "max_x": 10.0, "min_y": 0.0, "max_y": 10.0})
    assert nav.inside_geofence(None, None) is None
    assert nav.inside_geofence(5.0, 5.0) is True
    assert nav.inside_geofence(15.0, 5.0) is False
    nav.set_gnss_available(False)
    pose = MarinePose6DOF(position_kind=PositionKind.NONE)
    outcome = nav.step(pose, 1.0)
    assert outcome["state"] == "SAFE_DEGRADED"
    assert outcome["desired_velocity"]["east_m_s"] is None


def test_underwater_dead_reckoning_without_gnss():
    nav = UnderwaterNavigator(
        initial_pose=MarinePose6DOF(x_m=1.0, y_m=2.0, z_m=10.0,
                                    position_kind=PositionKind.UNDERWATER_ESTIMATE),
        uncertainty_growth_m_per_s=0.25,
    )
    assert nav.underwater_gnss_used is False
    assert UNDERWATER_GNSS_FORBIDDEN in nav.diagnostics()["notice"]
    nav.dead_reckoning_step(2.0, velocity_east_m_s=0.5, velocity_north_m_s=-0.25)
    assert nav.pose.x_m == 2.0
    assert nav.pose.y_m == 1.5
    assert nav.pose.uncertainty_m == 0.5
    assert nav.pose.position_kind is PositionKind.UNDERWATER_ESTIMATE


def test_underwater_uncertainty_without_velocity_measurement():
    nav = UnderwaterNavigator(
        initial_pose=MarinePose6DOF(x_m=1.0, position_kind=PositionKind.UNDERWATER_ESTIMATE),
        uncertainty_growth_m_per_s=0.5,
    )
    nav.dead_reckoning_step(2.0)
    assert nav.pose.x_m == 1.0  # no fabricated motion
    assert nav.pose.uncertainty_m == 1.0


def test_configured_depth_limit_and_clamping():
    nav = UnderwaterNavigator(configured_depth_limit_m=40.0)
    assert nav.clamp_depth_command(60.0) == 40.0
    nav.pose.z_m = 45.0
    assert nav.depth_limit_breached is True
    nav.pose.z_m = 30.0
    assert nav.depth_limit_breached is False
    with pytest.raises(ValueError):
        UnderwaterNavigator(configured_depth_limit_m=-1.0)
