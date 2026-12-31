"""Phase 1 — Marine events, config, registry, HAL and plugin integration."""

from __future__ import annotations

import pytest

from ss_droneos.domains.marine import (
    DriverKind,
    DriverManager,
    DriverSpec,
    DriverState,
    MarineDomainConfig,
    MarineDomainPlugin,
    MarineEventBus,
    MarineEventKind,
    MarineVehicleRegistry,
    MarineVehicleType,
    SimulatedDriver,
    load_marine_config,
    redacted_config,
    validate_marine_domain_config,
)
from ss_droneos.sdk.contracts import EventEnvelope, HealthStatus


def test_marine_event_bus_and_frozen_bridge():
    bus = MarineEventBus(bridge=None)
    received = []
    bus.subscribe(MarineEventKind.SAFETY_ALARM, received.append)
    event = bus.emit(MarineEventKind.SAFETY_ALARM, vehicle_id="u1", detail="LEAK", severity="CRITICAL")
    assert len(received) == 1
    frozen = event.to_frozen_event()
    assert isinstance(frozen, EventEnvelope)
    assert frozen.kind == "marine.safety_alarm"
    assert frozen.severity == "CRITICAL"
    assert bus.history(MarineEventKind.SAFETY_ALARM)[0].detail == "LEAK"
    assert bus.diagnostics()["counts"]["SAFETY_ALARM"] == 1


def test_domain_config_validation_and_secret_redaction():
    cfg = load_marine_config({
        "vehicles": [
            {"vehicle_id": "u1", "vehicle_type": "USV"},
            {"vehicle_id": "a1", "vehicle_type": "AUV", "configured_depth_limit_m": 100.0},
        ],
        "environment": {"water_temperature_c": 18.0},
    })
    assert isinstance(cfg, MarineDomainConfig)
    assert len(cfg.vehicles) == 2
    redacted = redacted_config(cfg)
    assert redacted["simulation"] is True

    ok, issues = validate_marine_domain_config({"api_key": "plaintext"})
    assert ok is False and any("plaintext secret" in i for i in issues)
    ok, issues = validate_marine_domain_config({
        "vehicles": [{"vehicle_id": "x", "vehicle_type": "AUV", "transport": "SURFACE_RF"}]
    })
    assert ok is False and any("surface-only" in i for i in issues)
    with pytest.raises(ValueError):
        load_marine_config({
            "vehicles": [
                {"vehicle_id": "dup", "vehicle_type": "USV"},
                {"vehicle_id": "dup", "vehicle_type": "ROV"},
            ]
        })


def test_marine_vehicle_registry_capability_discovery():
    bus = MarineEventBus()
    reg = MarineVehicleRegistry(bus)
    reg.register("u1", MarineVehicleType.USV)
    reg.register("r1", MarineVehicleType.ROV)
    reg.register("a1", MarineVehicleType.AUV)
    assert len(reg.list()) == 3
    assert [d.vehicle_id for d in reg.find_by_type("AUV")] == ["a1"]
    assert "marine.surface_navigation" in reg.find_by_capability("marine.surface_navigation")[0].capabilities
    assert [d.vehicle_id for d in reg.find_relays()] == ["u1"]
    assert reg.get("r1").underwater is True
    assert reg.get("u1").underwater is False
    reg.update_health("u1", "DEGRADED")
    assert reg.get("u1").health == "DEGRADED"
    assert len(bus.history(MarineEventKind.VEHICLE_REGISTERED)) == 3
    assert len(reg.discover_capabilities()) > 20


def test_hal_driver_lifecycle_and_fault_isolation():
    bus = MarineEventBus()
    mgr = DriverManager(bus)
    good = SimulatedDriver(
        DriverSpec("s1", "SIMULATED sensor", DriverKind.SENSOR, required_config=("rate",)),
        provider=lambda: {"status": "OK"},
    )
    broken = SimulatedDriver(
        DriverSpec("a1", "SIMULATED actuator", DriverKind.ACTUATOR),
    )
    assert mgr.register(good, {}, vehicle_type=MarineVehicleType.USV) is DriverState.FAILED
    assert mgr.register(good, {"rate": 1.0}, vehicle_type=MarineVehicleType.USV) is DriverState.INITIALIZED
    assert mgr.register(broken, {}, vehicle_type=MarineVehicleType.AUV) is DriverState.INITIALIZED
    states = mgr.start_all()
    assert states["s1"] is DriverState.STARTED
    assert states["a1"] is DriverState.STARTED
    assert mgr.find_by_kind(DriverKind.SENSOR)[0].diagnostics()["reading"] == {"status": "OK"}
    assert mgr.get("s1").health().status is HealthStatus.OK
    assert mgr.stop_all() == {"a1": DriverState.STOPPED, "s1": DriverState.STOPPED}
    assert mgr.diagnostics()["hardware_verified"] is False
    assert len(bus.history(MarineEventKind.DRIVER_LIFECYCLE)) > 0


def test_plugin_integrates_phase1_services():
    plugin = MarineDomainPlugin()
    plugin.start()
    assert plugin.marine_registry.diagnostics()["count"] == 3
    assert all(state == "STARTED" for state in plugin.drivers.health_summary().values())
    diag = plugin.diagnostics()
    assert diag["hal"]["hardware_verified"] is False
    assert diag["marine_registry"]["count"] == 3
    assert diag["events"]["history_size"] > 0
    assert diag["domain_config"] is None
    plugin.stop()
    assert all(state == "STOPPED" for state in plugin.drivers.health_summary().values())
