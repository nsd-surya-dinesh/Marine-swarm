"""Marine plugin registration, lifecycle and capability discovery."""

from __future__ import annotations

import hashlib
from pathlib import Path

from ss_droneos.core.config import CoreConfig
from ss_droneos.core.services import CoreServices
from ss_droneos.domains.marine import (
    CAPABILITY_PROFILES,
    MARINE_DOMAIN,
    MarineDomainPlugin,
)
from ss_droneos.sdk.contracts import (
    DomainKind,
    DomainPlugin,
    HealthStatus,
    LifecycleState,
    SCHEMA_VERSION,
)


def test_frozen_contract_sha_unchanged():
    path = Path(__file__).resolve().parents[2] / "ss_droneos" / "sdk" / "contracts.py"
    digest = hashlib.sha256(path.read_bytes()).hexdigest().upper()
    assert digest == "F512938298103F2AB215D41E05FACBB50F28330498C8DB10122320E06EAF253B"


def test_marine_plugin_satisfies_frozen_protocol(marine_plugin):
    assert isinstance(marine_plugin, DomainPlugin)
    manifest = marine_plugin.manifest()
    assert manifest.schema_version == SCHEMA_VERSION
    assert manifest.domain is MARINE_DOMAIN
    assert manifest.supported_vehicle_types == ("USV", "ROV", "AUV")
    assert manifest.permissions
    assert all(cap.simulated for cap in manifest.capabilities)
    assert marine_plugin.health().status is HealthStatus.OK


def test_core_services_install_marine_plugin():
    core = CoreServices(CoreConfig())
    plugin = MarineDomainPlugin(
        vehicle_registry=core.vehicles,
        capability_registry=core.capabilities,
        event_bus=core.bus,
    )
    state = core.install_plugin(plugin)
    assert state is LifecycleState.ACTIVE
    assert "marine.domain" in core.plugins.active_names()
    assert core.capabilities.get("marine.surface_navigation", MARINE_DOMAIN) is not None
    assert core.capabilities.get("marine.rov_teleoperation", MARINE_DOMAIN) is not None
    assert core.capabilities.get("marine.auv_autonomous_navigation", MARINE_DOMAIN) is not None
    assert len(core.vehicles.list()) == 3
    assert {v.vehicle_type for v in core.vehicles.list()} == {"USV", "ROV", "AUV"}


def test_distinct_capability_profiles():
    usv, rov, auv = (
        set(CAPABILITY_PROFILES["USV"]),
        set(CAPABILITY_PROFILES["ROV"]),
        set(CAPABILITY_PROFILES["AUV"]),
    )
    common = {"marine.health", "marine.safety_supervision", "marine.mission_management"}
    assert common.issubset(usv & rov & auv)
    assert "marine.surface_navigation" in usv and "marine.surface_navigation" not in rov | auv
    assert "marine.rov_teleoperation" in rov and "marine.rov_teleoperation" not in usv | auv
    assert "marine.auv_autonomous_navigation" in auv and "marine.auv_autonomous_navigation" not in usv | rov
    assert len(CAPABILITY_PROFILES["USV"]) > len(common)
    assert len(CAPABILITY_PROFILES["ROV"]) > len(common)
    assert len(CAPABILITY_PROFILES["AUV"]) > len(common)


def test_plugin_lifecycle_stop_and_telemetry(marine_plugin):
    assert len(marine_plugin.collect_telemetry()) == 3
    marine_plugin.stop()
    assert marine_plugin.state is LifecycleState.STOPPED
    assert marine_plugin.collect_telemetry() == ()
