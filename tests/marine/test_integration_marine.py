"""End-to-end Marine Domain integration through SS DroneOS CommandGateway."""

from __future__ import annotations

from ss_droneos.integration_marine import build_marine_os
from ss_droneos.sdk.contracts import (
    AckStatus,
    CommandEnvelope,
    CommandSource,
    DomainKind,
)


def test_marine_plugin_active_gateway_approval_bound(marine_os):
    assert marine_os.plugin_states()["marine.domain"] == "ACTIVE"
    cmd = CommandEnvelope(
        command_id="direct-unapproved",
        kind="SET_DEPTH",
        source=CommandSource.SYSTEM,
        target_vehicle_id="marine-rov-01",
        target_domain=DomainKind.SIMULATION,
        issued_at=0.0,
        payload={"depth_m": 3.0},
    )
    ack = marine_os.marine.handle_command(cmd)
    assert ack.accepted is False
    assert "UNAUTHORIZED" in ack.reason


def test_gateway_approved_marine_command_and_estop_precedence(marine_os):
    ack = marine_os.command(
        "SET_DEPTH", target_vehicle_id="marine-rov-01",
        payload={"depth_m": 5.0}, source=CommandSource.SYSTEM,
    )
    assert ack.accepted is True
    assert ack.status is AckStatus.ACCEPTED
    assert marine_os.marine.vehicle("marine-rov-01").depth_setpoint_m == 5.0

    denied = marine_os.command(
        "SET_DEPTH", target_vehicle_id="marine-rov-01",
        payload={"depth_m": 6.0}, source=CommandSource.EXTERNAL_GCS,
    )
    assert denied.accepted is False
    assert "PERMISSION_DENIED" in denied.reason

    estop = marine_os.command(
        "EMERGENCY_STOP", target_vehicle_id="marine-rov-01",
        source=CommandSource.CUSTOM_GCS,
    )
    assert estop.accepted is True
    assert marine_os.marine.vehicle("marine-rov-01").safety_decision.estop_software is True
    assert marine_os.marine_gcs.snapshot()["rov"]["vehicle_health"]["software_estop"] is True
    reset = marine_os.command(
        "RESET_SIMULATION", target_vehicle_id="marine-rov-01",
        source=CommandSource.SYSTEM,
    )
    assert reset.accepted is True
    assert marine_os.marine.vehicle("marine-rov-01").safety_decision.estop_software is False


def test_tick_publishes_simulated_telemetry_events(marine_os):
    telemetry = marine_os.tick(0.2)
    assert len(telemetry) == 3
    assert all(t.source.value == "SIMULATED" for t in telemetry)
    events = marine_os.bus.history("telemetry")
    assert len(events) >= 3
    assert all(e.source == "SIMULATION" for _, e in events)
    snap = marine_os.snapshot()
    assert snap["simulated"] is True
    assert "core" in snap and "marine" in snap


def test_marine_diagnostics_report_no_hardware_claim(marine_os):
    diag = marine_os.marine.diagnostics()
    assert diag["simulated"] is True
    assert "frozen_contract_note" in diag
    assert all(v["safety"]["notice"].endswith("physical power isolation.")
               for v in diag["vehicles"].values())
