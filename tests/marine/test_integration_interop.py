"""Phase 8 — Integration with universal SS OS interfaces, interop and compatibility."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from ss_droneos.core.config import CoreConfig
from ss_droneos.core.services import CoreServices
from ss_droneos.domains.marine import (
    DriverKind,
    DriverState,
    MarineDomainConfig,
    MarineDomainPlugin,
    MarineEventKind,
    MarineVehicleConfig,
    MarineVehicleType,
    TransportKind,
    load_marine_config,
)
from ss_droneos.integration_marine import MARINE_COMMAND_KINDS, build_marine_os
from ss_droneos.sdk.contracts import (
    AckStatus,
    CommandEnvelope,
    CommandSource,
    DomainKind,
    DomainPlugin,
    HealthStatus,
    LifecycleState,
    TelemetrySource,
)


def test_frozen_contract_and_legacy_exports():
    path = Path(__file__).resolve().parents[2] / "ss_droneos" / "sdk" / "contracts.py"
    assert hashlib.sha256(path.read_bytes()).hexdigest().upper() == (
        "F512938298103F2AB215D41E05FACBB50F28330498C8DB10122320E06EAF253B"
    )
    from ss_droneos.domains.marine import (  # noqa: F401
        AUV, ROV, USV, MarineMeshTransport, MarineSafetySupervisor,
        MarineScenarioRunner, SensorBus, SurfaceNavigator, UnderwaterNavigator,
    )
    assert DomainKind.SIMULATION.value == "SIMULATION"


def test_core_services_install_marine_with_domain_config():
    core = CoreServices(CoreConfig())
    cfg = load_marine_config({
        "vehicles": [
            {"vehicle_id": "u-int", "vehicle_type": "USV"},
            {"vehicle_id": "r-int", "vehicle_type": "ROV"},
            {"vehicle_id": "a-int", "vehicle_type": "AUV", "configured_depth_limit_m": 80.0},
        ],
        "environment": {"water_temperature_c": 15.0},
    })
    plugin = MarineDomainPlugin(
        config=cfg,
        vehicle_registry=core.vehicles,
        capability_registry=core.capabilities,
        event_bus=core.bus,
    )
    assert isinstance(plugin, DomainPlugin)
    assert core.install_plugin(plugin) is LifecycleState.ACTIVE
    assert core.capabilities.get("marine.rov_teleoperation", DomainKind.SIMULATION) is not None
    assert plugin.marine_registry.diagnostics()["count"] == 3
    assert all(s == "STARTED" for s in plugin.drivers.health_summary().values())
    assert len(core.collect_telemetry()) == 3


def test_command_gateway_authority_and_marine_integration():
    os = build_marine_os()
    assert os.plugin_states()["marine.domain"] == "ACTIVE"
    assert os.gateway.supported_kinds.issuperset(MARINE_COMMAND_KINDS)

    direct = CommandEnvelope(
        command_id="direct-bypass", kind="SET_DEPTH",
        source=CommandSource.SYSTEM, target_vehicle_id="marine-rov-01",
        target_domain=DomainKind.SIMULATION, issued_at=0.0, payload={"depth_m": 3.0},
    )
    assert os.marine.handle_command(direct).accepted is False

    denied = os.command("SET_DEPTH", target_vehicle_id="marine-rov-01",
                        source=CommandSource.EXTERNAL_GCS, payload={"depth_m": 3.0})
    assert denied.accepted is False and "PERMISSION_DENIED" in denied.reason

    approved = os.command("SET_DEPTH", target_vehicle_id="marine-rov-01",
                          source=CommandSource.SYSTEM, payload={"depth_m": 4.0})
    assert approved.accepted is True and approved.status is AckStatus.ACCEPTED
    assert os.marine.vehicle("marine-rov-01").depth_setpoint_m == 4.0

    estop = os.command("EMERGENCY_STOP", target_vehicle_id="marine-rov-01",
                       source=CommandSource.CUSTOM_GCS)
    assert estop.accepted is True
    assert os.marine_gcs_service.status("marine-rov-01")["vehicle_health"]["software_estop"] is True
    assert os.command("SET_DEPTH", target_vehicle_id="marine-rov-01",
                      source=CommandSource.CUSTOM_GCS, payload={"depth_m": 9.0}).accepted is False
    os.shutdown()


def test_core_gcs_provenance_and_marine_gcs_service():
    os = build_marine_os()
    core_snap = os.snapshot()
    assert core_snap["core"]["source"]["simulated_only"] is True
    assert core_snap["core"]["source"]["hardware_claim"] is False
    mcs = core_snap["marine_gcs_service"]
    assert mcs["simulated_only"] is True and mcs["hardware_claim"] is False
    assert all(not v["connection"]["is_live_hardware"] for v in mcs["vehicles"].values())
    os.shutdown()


def test_transport_interoperability_constraints():
    plugin = MarineDomainPlugin(clock=lambda: 1000.0)
    plugin.start()
    auv_node = plugin.mesh_nodes["marine-auv-01"]
    usv_node = plugin.mesh_nodes["marine-usv-01"]
    assert auv_node.underwater is True and usv_node.surface_relay is True
    assert auv_node.send("gcs", {"position_source": "UNDERWATER_GNSS"}).status == "REJECTED"
    assert usv_node.send("gcs", {"depth_m": 0.0},
                         transport=TransportKind.SURFACE_RF).status == "DELIVERED"
    # Legacy transport enforces the same physical constraints
    legacy = plugin.transport.send(
        __import__("ss_droneos.domains.marine.communication", fromlist=["MarineMessage"]).MarineMessage(
            message_id="old-1", src="marine-auv-01", dst="gcs", kind="data",
            created_at_s=1000.0, transport=TransportKind.SURFACE_RF,
        )
    )
    assert legacy.status.value == "REJECTED_CONSTRAINT"


def test_hal_driver_fault_recovery_and_event_audit():
    plugin = MarineDomainPlugin()
    plugin.start()
    driver_id = "marine-usv-01.sensors"
    driver = plugin.drivers.get(driver_id)
    assert driver.state is DriverState.STARTED
    driver.mark_degraded("simulated sensor drift")
    assert driver.health().status is HealthStatus.DEGRADED
    driver.fail("simulated sensor fault")
    assert driver.health().status is HealthStatus.FAULT
    assert len(plugin.events.history(MarineEventKind.DRIVER_LIFECYCLE)) > 0


def test_config_backward_and_forward_compatibility():
    legacy = MarineVehicleConfig(vehicle_id="u1", vehicle_type="USV")
    plugin = MarineDomainPlugin(configs=(legacy,))
    plugin.start()
    assert plugin.marine_registry.get("u1").vehicle_type is MarineVehicleType.USV
    assert isinstance(plugin.domain_config, MarineDomainConfig) or plugin.domain_config is None
    with pytest.raises(ValueError):
        load_marine_config({"unknown_field": 1})
