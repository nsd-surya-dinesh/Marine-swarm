"""Phase 4 — Navigation state estimation, geofence and waypoint autonomy."""

from __future__ import annotations

import pytest

from ss_droneos.domains.marine.autonomy import (
    CAPABILITY_MATURITY,
    AlgorithmMaturity,
    GeofencePolicy,
    LocalizationSource,
    NavObservation,
    NavigationStateEstimator,
    WaypointController,
)
from ss_droneos.domains.marine.sensors import SensorBus, SensorKind, SensorPlausibilityRules, SimulatedSensor
from ss_droneos.domains.marine.types import PositionKind


def test_underwater_gnss_refused_and_capability_taxonomy():
    est = NavigationStateEstimator(underwater=True)
    gnss = NavObservation(LocalizationSource.GNSS_SURFACE, x_m=1.0, y_m=2.0,
                          uncertainty_m=0.5, timestamp_s=1.0)
    est.update(gnss)
    assert est.estimate.pose.position_kind is PositionKind.NONE
    assert any("GNSS" in r for r in est.estimate.rejected_sources)
    assert CAPABILITY_MATURITY["navigation_state_estimation"] is AlgorithmMaturity.IMPLEMENTED_ALGORITHM
    assert CAPABILITY_MATURITY["dvl_driver"] is AlgorithmMaturity.DRIVER_INTERFACE_ONLY
    assert CAPABILITY_MATURITY["hydrodynamic_model"] is AlgorithmMaturity.SIMULATION_ONLY


def test_inverse_variance_fusion_and_dead_reckoning():
    est = NavigationStateEstimator(underwater=True, uncertainty_growth_m_per_s=0.2)
    est.update(NavObservation(LocalizationSource.ACOUSTIC_SBL_USBL, x_m=0.0, y_m=0.0,
                              depth_m=10.0, uncertainty_m=2.0, timestamp_s=1.0))
    assert est.estimate.horizontal_uncertainty_m == 2.0
    assert est.estimate.pose.position_kind is PositionKind.ACOUSTIC_FIX
    est.update(NavObservation(LocalizationSource.DVL, x_m=4.0, y_m=0.0,
                              uncertainty_m=1.0, timestamp_s=2.0))
    # Weighted average: (1/1 * 4 + 1/4 * 0) / (1 + 1/4) = 3.2
    assert est.estimate.pose.x_m == pytest.approx(3.2)
    assert est.estimate.horizontal_uncertainty_m == pytest.approx(1.0 / (1.25 ** 0.5))
    assert est.estimate.source is LocalizationSource.FUSED
    est.dead_reckoning_step(2.0, velocity_east_m_s=0.5, velocity_north_m_s=-0.25)
    assert est.estimate.pose.x_m == pytest.approx(4.2)
    assert est.estimate.pose.y_m == pytest.approx(-0.5)
    assert est.estimate.horizontal_uncertainty_m == pytest.approx(1.0 / (1.25 ** 0.5) + 0.4)


def test_sensor_health_gate_excludes_isolated_sensors():
    bus = SensorBus(rules=SensorPlausibilityRules(max_step_per_s={"DVL": 1.0}))
    bus.register(SimulatedSensor(SensorKind.DVL, lambda _: 1.0))
    bus.register(SimulatedSensor(SensorKind.ACOUSTIC_POSITIONING, lambda _: 2.0))
    bus.sample(SensorKind.DVL, 0.0)
    bus._sensors[SensorKind.DVL].set_override(999.0)
    bus.sample(SensorKind.DVL, 1.0)
    bus.sample(SensorKind.DVL, 2.0)
    assert bus.isolation_active(SensorKind.DVL)
    est = NavigationStateEstimator(underwater=True, sensor_bus=bus)
    est.update(NavObservation(LocalizationSource.DVL, x_m=10.0, y_m=0.0, uncertainty_m=0.5))
    assert est.estimate.pose.position_kind is PositionKind.NONE
    assert any("DVL sensor isolated" in r for r in est.estimate.rejected_sources)
    est.update(NavObservation(LocalizationSource.ACOUSTIC_SBL_USBL, x_m=3.0, y_m=4.0,
                              uncertainty_m=1.0))
    assert est.estimate.pose.position_kind is PositionKind.ACOUSTIC_FIX
    assert "ACOUSTIC_POSITIONING" in est.estimate.sensor_health


def test_geofence_and_waypoint_controller():
    fence = GeofencePolicy({"center": (0.0, 0.0), "radius_m": 5.0})
    assert fence.evaluate(4.0, 4.0) is False
    assert fence.evaluate(3.0, 3.0) is True
    assert fence.evaluate(None, 3.0) is None
    assert GeofencePolicy().evaluate(1.0, 1.0) is None

    controller = WaypointController(tolerance_m=0.5)
    assert controller.guide(None, None, 1.0)["arrived"] is False
    controller.set_route([(4.0, 0.0), (8.0, 0.0)])
    first = controller.guide(0.0, 0.0, 1.0)
    assert first["desired_heading_deg"] == 0.0
    assert first["arrived"] is False
    second = controller.guide(4.0, 0.0, 1.0)
    assert second["arrived"] is True and controller.index == 1
    controller.guide(8.0, 0.0, 1.0)
    assert controller.complete is True
