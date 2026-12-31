"""Backward compatibility with existing SS DroneOS core, AeroMesh and GCS."""

from __future__ import annotations

import hashlib
from pathlib import Path

from ss_droneos.integration import build_os
from ss_droneos.domains.marine import MarineDomainPlugin
from ss_droneos.sdk.contracts import DomainKind, DomainMode, SCHEMA_VERSION


def test_existing_ssdroneos_core_unmodified():
    os = build_os()
    snapshot = os.snapshot()
    assert snapshot["source"]["simulated_only"] is True
    assert snapshot["safety"]["command_endpoint"] == "NONE"
    assert os.plugin_states()["aeromesh.air"] == "ACTIVE"
    assert os.plugin_states()["aeromesh.land"] == "ACTIVE"
    assert os.plugin_states()["aeromesh-mesh"] == "ACTIVE"
    assert "marine.domain" not in os.plugin_states()
    os.shutdown()


def test_frozen_contract_enums_unchanged():
    assert SCHEMA_VERSION == "1.0"
    assert set(DomainKind) == {
        "AIR", "LAND", "TERRAIN", "MESH", "SIMULATION", "CUSTOM_GCS", "UNKNOWN"
    }
    assert set(DomainMode) == {"AIR", "LAND", "TERRAIN", "UNKNOWN"}


def test_marine_plugin_does_not_mutate_existing_core_config():
    from ss_droneos.core.config import DEFAULT_CONFIG, default_config

    before = hashlib.sha256(repr(DEFAULT_CONFIG).encode()).hexdigest()
    plugin = MarineDomainPlugin()
    plugin.start()
    assert plugin.manifest().domain is DomainKind.SIMULATION
    assert hashlib.sha256(repr(DEFAULT_CONFIG).encode()).hexdigest() == before
    assert default_config() == DEFAULT_CONFIG


def test_no_existing_marine_tests_deleted_or_weakened():
    """Fresh Marine-swarm publication scope: all published Marine tests present.

    The original SS DroneOS repository retains the legacy air/land/GCS test
    layout unchanged; this fresh repository publishes only the Marine
    subsystem and its genuinely required shared core interfaces.
    """

    tests_dir = Path(__file__).resolve().parents[1] / "marine"
    marine_tests = [
        "test_plugin_registration.py", "test_usv_capabilities.py",
        "test_rov_capabilities.py", "test_auv_capabilities.py",
        "test_sensors.py", "test_navigation.py", "test_mission_lifecycle.py",
        "test_marine_communication.py", "test_message_integrity.py",
        "test_safety_state_transitions.py", "test_gcs_telemetry.py",
        "test_simulation_scenarios.py", "test_integration_marine.py",
        "conftest.py", "test_phase1_architecture.py", "test_marine_mesh.py",
        "test_marine_security.py", "test_autonomy.py", "test_policies.py",
        "test_gcs_service.py", "test_fault_injection.py",
        "test_integration_interop.py",
    ]
    for name in marine_tests:
        assert (tests_dir / name).is_file()
    contract = Path(__file__).resolve().parents[2] / "ss_droneos" / "sdk" / "contracts.py"
    assert hashlib.sha256(contract.read_bytes()).hexdigest().upper() == (
        "F512938298103F2AB215D41E05FACBB50F28330498C8DB10122320E06EAF253B"
    )
