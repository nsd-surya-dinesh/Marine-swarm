"""Marine sensor interface, plausibility, isolation and availability semantics."""

from __future__ import annotations

import pytest

from ss_droneos.domains.marine import SensorBus, SimulatedSensor, WaterEnvironment
from ss_droneos.domains.marine.sensors import (
    MarineSensor,
    SensorInterfaceAdapter,
    SensorPlausibilityRules,
)
from ss_droneos.domains.marine.types import SensorKind


def test_all_required_sensor_interfaces_registered():
    required = (
        SensorKind.GNSS, SensorKind.IMU, SensorKind.COMPASS,
        SensorKind.PRESSURE_DEPTH, SensorKind.DVL, SensorKind.SONAR,
        SensorKind.CAMERA, SensorKind.TEMPERATURE, SensorKind.LEAK_DETECTION,
        SensorKind.BATTERY, SensorKind.ACOUSTIC_POSITIONING,
        SensorKind.AIS, SensorKind.RADAR,
    )
    bus = SensorBus(environment=WaterEnvironment())
    for kind in required:
        bus.register(SimulatedSensor(kind, lambda _: None, seed=1))
    assert set(bus.kinds()) == set(required)
    assert SensorInterfaceAdapter(bus).all_conform() is True
    for sensor in bus._sensors.values():
        assert isinstance(sensor, MarineSensor)
    # No configured provider -> every reading explicitly UNAVAILABLE, never fabricated.
    for sample in bus.sample_all(1.0).values():
        assert sample.available is False
        assert sample.status == "UNAVAILABLE"
        assert sample.value is None


def test_sensor_plausibility_and_isolation():
    bus = SensorBus(
        rules=SensorPlausibilityRules(min_depth_m=0.0, max_depth_m=100.0),
        isolation_threshold=2,
    )
    sensor = SimulatedSensor(SensorKind.PRESSURE_DEPTH, lambda _: 5.0, seed=2)
    bus.register(sensor)
    assert bus.sample(SensorKind.PRESSURE_DEPTH, 0.0).available is True
    sensor.set_override(-10.0)
    first = bus.sample(SensorKind.PRESSURE_DEPTH, 1.0)
    assert first.status == "IMPLAUSIBLE" and first.value is None
    assert bus.value(SensorKind.PRESSURE_DEPTH) is None  # bad reading never exposed
    assert bus._last_good[SensorKind.PRESSURE_DEPTH][1] == 5.0
    second = bus.sample(SensorKind.PRESSURE_DEPTH, 2.0)
    assert second.status == "ISOLATED"
    assert bus.isolation_active(SensorKind.PRESSURE_DEPTH)
    assert bus.value(SensorKind.PRESSURE_DEPTH) is None
    assert bus.diagnostics()["isolated"] == ["PRESSURE_DEPTH"]
    bus.reset(SensorKind.PRESSURE_DEPTH)
    assert not bus.isolation_active(SensorKind.PRESSURE_DEPTH)


def test_sensor_noise_configured_only():
    env = WaterEnvironment(sensor_noise_std={"DVL": 0.1})
    assert env.noise_std("DVL") == 0.1
    assert env.noise_std("IMU") is None
    bus = SensorBus(environment=env)
    sensor = SimulatedSensor(SensorKind.DVL, lambda _: 1.0, environment=env, seed=7)
    bus.register(sensor)
    samples = [bus.sample(SensorKind.DVL, float(i)).value for i in range(10)]
    assert any(abs(v - 1.0) > 1e-9 for v in samples)


def test_rate_of_change_and_battery_bounds():
    bus = SensorBus(rules=SensorPlausibilityRules(
        max_step_per_s={"BATTERY": 1.0},
        min_battery_pct=0.0, max_battery_pct=100.0,
    ), isolation_threshold=3)
    sensor = SimulatedSensor(SensorKind.BATTERY, lambda _: 50.0)
    bus.register(sensor)
    assert bus.sample(SensorKind.BATTERY, 0.0).available
    sensor.set_override(90.0)
    result = bus.sample(SensorKind.BATTERY, 1.0)
    assert result.status == "IMPLAUSIBLE"
    assert "rate of change" in result.detail
