"""USV surface navigation, GNSS/geofence/RTH, obstacle and degraded states."""

from __future__ import annotations

from ss_droneos.domains.marine import (
    MarineVehicleConfig,
    PositionKind,
    WaterEnvironment,
)
from ss_droneos.domains.marine.navigation import SimulatedObstacleSource
from ss_droneos.domains.marine.plugin import MarineDomainPlugin
from ss_droneos.domains.marine.types import SensorKind


def _usv(**metadata):
    plugin = MarineDomainPlugin(
        configs=(MarineVehicleConfig(
            vehicle_id="u1", vehicle_type="USV",
            home_position=(0.0, 0.0), metadata=metadata,
        ),),
        clock=lambda: 0.0,
    )
    plugin.start()
    return plugin, plugin.vehicle("u1")


def test_usv_gnss_waypoint_route_and_rth():
    plugin, usv = _usv()
    assert usv.pose.position_kind is PositionKind.NONE
    assert usv.trigger_rth() is True
    usv.set_gnss_fix(0.0, 0.0, 90.0)
    usv.set_route([(4.0, 0.0), (8.0, 0.0)])
    for _ in range(4):
        plugin.tick(0.5)
    assert usv.pose.position_kind is PositionKind.GNSS_SURFACE_FIX
    assert usv.navigator._index >= 1
    assert usv.navigator.rth_target == (0.0, 0.0)
    env = usv.telemetry()
    assert env.payload["position_kind"] == "GNSS_SURFACE_FIX"
    assert "surface_gnss_fix" not in env.payload  # GCS view builds this; payload stays raw


def test_usv_geofence_breach_and_safe_degraded():
    plugin, usv = _usv()
    usv.navigator.geofence = {"center": (0.0, 0.0), "radius_m": 5.0}
    usv.set_gnss_fix(20.0, 0.0)
    plugin.tick(0.5)
    assert usv.navigator.inside_geofence(20.0, 0.0) is False
    assert "GEOFENCE_BREACH" in usv.alarms
    assert usv.safety_decision.abort_recommended is True


def test_usv_gnss_loss_never_fabricates_position():
    plugin, usv = _usv()
    usv.set_gnss_fix(1.0, 2.0)
    usv.lose_gnss()
    plugin.tick(0.5)
    env = usv.telemetry()
    assert env.x is None and env.y is None
    assert env.payload["position_kind"] == "NONE"
    assert "GNSS_UNAVAILABLE" in usv.alarms
    assert usv.navigator.state.value == "SAFE_DEGRADED"


def test_usv_obstacle_ais_radar_abstractions():
    obs = SimulatedObstacleSource(({"id": "o1"},))
    plugin, usv = _usv(obstacle_source=obs, ais_source=obs, radar_source=obs)
    usv.set_gnss_fix(0.0, 0.0)
    usv.set_route([(3.0, 0.0)])
    contacts = usv.navigator.check_obstacles(0.0)
    assert {c["source"] for c in contacts} == {"obstacle", "ais", "radar"}
    plugin.tick(0.5)
    assert usv.navigator.state.value == "HOLD"
    assert usv.navigator._index == 0


def test_usv_current_wave_disturbance_configurable():
    env = WaterEnvironment(current_east_m_s=0.5, wave_height_m=0.4, wave_period_s=5.0)
    plugin = MarineDomainPlugin(
        configs=(MarineVehicleConfig(vehicle_id="u2", vehicle_type="USV"),),
        environment=env, clock=lambda: 0.0,
    )
    plugin.start()
    usv = plugin.vehicle("u2")
    usv.set_gnss_fix(0.0, 0.0)
    plugin.tick(1.0)
    assert usv.pose.x_m > 0.0
    assert usv._disturbance["wave_vertical_m"] is not None
    assert env.unknown_fields()  # unconfigured fields remain UNKNOWN


def test_usv_ais_radar_absent_by_default():
    plugin, usv = _usv()
    diag = usv.navigator.diagnostics()
    assert diag["ais_interface_configured"] is False
    assert diag["radar_interface_configured"] is False
    assert "marine.ais_interface" in usv.capabilities
    assert "marine.radar_interface" in usv.capabilities
