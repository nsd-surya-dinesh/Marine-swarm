"""Phase 6 — Integrated Marine GCS service, provenance gate and session lifecycle."""

from __future__ import annotations

import pytest

from ss_droneos.domains.marine.events import MarineEventKind
from ss_droneos.domains.marine.gcs_service import HARDWARE_GATE_REASON, ConnectionProvenance, MarineGCSService
from ss_droneos.domains.marine.mission import MissionStep
from ss_droneos.domains.marine.plugin import MarineDomainPlugin
from ss_droneos.domains.marine.safety import MarinePermission
from ss_droneos.gcs.model import NO_ENDPOINT


def test_gcs_discovery_sessions_and_provenance_gate():
    plugin = MarineDomainPlugin()
    plugin.start()
    gcs = MarineGCSService(plugin)
    discovered = gcs.discover_vehicles()
    assert {d["vehicle_id"] for d in discovered} == {"marine-usv-01", "marine-rov-01", "marine-auv-01"}
    with pytest.raises(PermissionError, match="NOT_IMPLEMENTED"):
        gcs.connect("marine-usv-01", provenance=ConnectionProvenance.LIVE_HARDWARE)
    assert any(e.kind is MarineEventKind.GCS_CONNECTION and e.severity == "ERROR"
               for e in plugin.events.history())
    snap = gcs.snapshot()
    assert snap["simulated_only"] is True and snap["hardware_claim"] is False
    assert snap["command_endpoint"] == NO_ENDPOINT
    assert all(not v["connection"]["is_live_hardware"] for v in snap["vehicles"].values())
    assert all(v["position"]["underwater_gnss_used"] is False for v in snap["vehicles"].values())
    assert HARDWARE_GATE_REASON in snap["hardware_gate"]


def test_disconnect_reconnect_and_heartbeat():
    plugin = MarineDomainPlugin()
    plugin.start()
    gcs = MarineGCSService(plugin)
    session = gcs.connect("marine-rov-01")
    assert session.connected and session.reconnect_count == 0
    assert gcs.heartbeat("marine-rov-01") is True
    assert gcs.disconnect("marine-rov-01") is True
    assert gcs.heartbeat("marine-rov-01") is False
    reconnected = gcs.reconnect("marine-rov-01")
    assert reconnected.connected and reconnected.reconnect_count == 1
    assert reconnected.provenance is ConnectionProvenance.SIMULATED
    assert gcs.status("marine-rov-01")["connection"]["reconnect_count"] == 1


def test_gcs_mission_planning_authorization_and_logs():
    plugin = MarineDomainPlugin()
    plugin.start()
    gcs = MarineGCSService(plugin)
    status = gcs.plan_mission("gcs-msn", "AUV", (MissionStep("leg1"), MissionStep("leg2")),
                              battery_reserve_pct=20.0)
    assert status["canonical_state"] == "ASSIGNED"
    assert gcs.mission_status("gcs-msn")["step_count"] == 2
    assert any(e.kind is MarineEventKind.MISSION_TRANSITION for e in plugin.events.history())

    import time
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import x25519

    _, cert_der, peer_key = plugin.issue_peer_identity("operator", "OPERATOR")
    eph = x25519.X25519PrivateKey.generate()
    now = time.time()
    statement = f"ssd.marine.sec/1.0|marine.domain|operator|gcs-n|{now:.6f}".encode()
    res, session = plugin.security.authenticate_peer(
        local_ephemeral=x25519.X25519PrivateKey.generate(),
        peer_cert_der=cert_der,
        peer_ephemeral_pub=eph.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw),
        nonce="gcs-n", timestamp_s=now,
        proof_signature=peer_key.sign(statement),
    )
    assert res.ok and session is not None
    assert gcs.authorize_command(session, MarinePermission.COMMAND_CONTROL)["ok"] is True
    assert gcs.authorize_command(None, MarinePermission.COMMAND_CONTROL)["ok"] is False
    assert gcs.event_log(limit=10)
