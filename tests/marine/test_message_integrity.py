"""Marine message integrity and honest security-status tests."""

from __future__ import annotations

from ss_droneos.domains.marine.communication import (
    DeliveryStatus,
    MarineMessage,
    MarineMessageIntegrity,
    MarineMeshTransport,
    MarineNode,
    MessagePriority,
    TransportKind,
)
from ss_droneos.domains.marine.safety import MarineSafetySupervisor


def _msg(mid="i1"):
    return MarineMessage(
        message_id=mid, src="auv", dst="gcs", kind="status",
        payload={"depth_m": 12.0}, priority=MessagePriority.HIGH,
        created_at_s=0.0, transport=TransportKind.ACOUSTIC_MODEM,
    )


def test_hmac_sign_and_verify():
    integrity = MarineMessageIntegrity(secret=b"test-key-only")
    signed = integrity.sign(_msg())
    assert signed.integrity is not None and len(signed.integrity) == 64
    assert integrity.verify(signed) is True
    tampered = MarineMessage(
        message_id=signed.message_id, src=signed.src, dst=signed.dst,
        kind=signed.kind, payload={"depth_m": 99.0},
        priority=signed.priority, created_at_s=signed.created_at_s,
        transport=signed.transport, integrity=signed.integrity,
    )
    assert integrity.verify(tampered) is False


def test_enforced_integrity_rejects_unsigned_and_tampered():
    integrity = MarineMessageIntegrity(secret=b"key", enforce=True)
    t = MarineMeshTransport(integrity=integrity, seed=1)
    t.register_node(MarineNode("auv", underwater=True))
    t.register_node(MarineNode("gcs", base_station=True))
    assert t.send(_msg("unsigned")).status is DeliveryStatus.INTEGRITY_FAILED
    signed = integrity.sign(_msg("signed"))
    assert t.send(signed).delivered is True
    status = integrity.status()
    assert status["hmac_integrity"] == "IMPLEMENTED"
    assert status["encryption"] == "NOT_IMPLEMENTED"
    assert status["production_mesh_security"] == "NOT_CLAIMED"


def test_safety_supervisor_message_integrity_audit():
    integrity = MarineMessageIntegrity(secret=b"key", enforce=True)
    supervisor = MarineSafetySupervisor(integrity=integrity, clock=lambda: 0.0)
    signed = integrity.sign(_msg("a1"))
    assert supervisor.check_message(signed) is True
    assert supervisor.check_message(_msg("a2")) is False
    assert any("integrity:a1" in r.action and r.outcome == "OK" for r in supervisor.audit_log())
    assert any("integrity:a2" in r.action and r.outcome == "FAILED" for r in supervisor.audit_log())
