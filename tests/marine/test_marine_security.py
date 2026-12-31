"""Phase 3 — Marine production security architecture and negative tests."""

from __future__ import annotations

import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, x25519

from ss_droneos.domains.marine.events import MarineEventBus, MarineEventKind
from ss_droneos.domains.marine.mesh import MarineFrame
from ss_droneos.domains.marine.security import (
    AEADFrameChannel,
    InMemoryKeyStore,
    MarineCertificateAuthority,
    MarineSecurityManager,
    SecureKeyStore,
    SecurityFailure,
    TLSTransportPolicy,
)
from ss_droneos.domains.marine.safety import MarinePermission, MarineRole
from ss_droneos.domains.marine.types import TransportKind


class Clock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def _handshake_args(manager, peer_id, role, *, local_ephemeral=None, nonce="n1", ts=1000.0):
    identity, cert_der, peer_key = manager.issue_peer_identity(peer_id, role)
    remote_eph = x25519.X25519PrivateKey.generate()
    statement = f"ssd.marine.sec/1.0|marine.domain|{peer_id}|{nonce}|{ts:.6f}".encode("utf-8")
    proof = peer_key.sign(statement)
    return {
        "local_ephemeral": local_ephemeral or x25519.X25519PrivateKey.generate(),
        "peer_cert_der": cert_der,
        "peer_ephemeral_pub": remote_eph.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        ),
        "nonce": nonce,
        "timestamp_s": ts,
        "proof_signature": proof,
    }


def test_x509_identity_expiry_and_revocation():
    clock = Clock(1000.0)
    ca = MarineCertificateAuthority(clock=clock)
    identity, cert, key = ca.issue_identity("auv-1", MarineRole.MISSION_AUTONOMY, validity_s=100.0)
    result, verified = ca.verify_certificate(cert, now_s=1000.0)
    assert result.ok and verified.peer_id == "auv-1" and verified.role is MarineRole.MISSION_AUTONOMY

    clock.t = 1200.0
    expired, _ = ca.verify_certificate(cert, now_s=clock.t)
    assert expired.failure is SecurityFailure.EXPIRED_CERTIFICATE

    ca.revoke(identity.serial)
    revoked, _ = ca.verify_certificate(cert, now_s=1000.0)
    assert revoked.failure is SecurityFailure.REVOKED_CERTIFICATE

    # Certificate from an untrusted CA fails closed.
    other_ca = MarineCertificateAuthority(clock=clock)
    _, rogue, _ = other_ca.issue_identity("rogue", MarineRole.OPERATOR, validity_s=100.0)
    untrusted, _ = ca.verify_certificate(rogue, now_s=1000.0)
    assert untrusted.failure is SecurityFailure.UNTRUSTED_CERTIFICATE


def test_mutual_auth_handshake_replay_stale_and_bad_proof():
    clock = Clock(1000.0)
    bus = MarineEventBus()
    mgr = MarineSecurityManager(clock=clock, bus=bus)
    args = _handshake_args(mgr, "usv-1", MarineRole.OPERATOR)
    result, session = mgr.authenticate_peer(**args)
    assert result.ok and session is not None and session.peer_id == "usv-1"

    args2 = _handshake_args(mgr, "usv-1", MarineRole.OPERATOR, nonce="n2", ts=1000.0)
    args2["proof_signature"] = b"x" * 64
    bad, _ = mgr.authenticate_peer(**args2)
    assert bad.failure is SecurityFailure.BAD_PROOF

    stale = _handshake_args(mgr, "usv-1", MarineRole.OPERATOR, nonce="n3", ts=990.0)
    stale_result, _ = mgr.authenticate_peer(**stale)
    assert stale_result.failure is SecurityFailure.STALE_MESSAGE

    replay, _ = mgr.authenticate_peer(**args)
    assert replay.failure is SecurityFailure.REPLAY
    assert len(bus.history(MarineEventKind.SECURITY_REJECTED)) >= 3


def test_aead_encryption_tamper_replay_and_freshness():
    clock = Clock(1000.0)
    mgr = MarineSecurityManager(clock=clock)
    _, session = mgr.authenticate_peer(**_handshake_args(mgr, "rov-1", MarineRole.OPERATOR))
    frame = MarineFrame.build(message_id="m1", src="marine.domain", dst="rov-1",
                              payload={"depth_m": 12.5, "secret": "SURVEY"},
                              created_at_s=1000.0)
    result, protected = mgr.protect_frame(frame, session)
    assert result.ok and protected is not None
    assert "secret" not in str(protected.payload)
    assert protected.payload["sec"]["ct"]

    restored_result, restored = mgr.unprotect_frame(protected, session, direction="outbound")
    assert restored_result.ok and restored is not None
    assert restored.payload == frame.payload

    # Identity mismatch
    forged = MarineFrame.build(
        message_id="m2", src="attacker", dst="rov-1",
        payload=dict(protected.payload), sequence=1, created_at_s=protected.created_at_s,
        transport=protected.transport,
    )
    mismatch, _ = mgr.unprotect_frame(forged, session)
    assert mismatch.failure is SecurityFailure.IDENTITY_MISMATCH

    # Tampered ciphertext fails AEAD auth
    tampered = dict(protected.payload["sec"])
    tampered["seq"] = 1  # fresh sequence to bypass replay check; ciphertext altered
    tampered["ct"] = ("00" if tampered["ct"][:2] != "00" else "ff") + tampered["ct"][2:]
    bad_frame = MarineFrame.build(
        message_id="m2", src=protected.src, dst=protected.dst,
        payload={"sec": tampered}, sequence=1,
        created_at_s=protected.created_at_s, transport=protected.transport,
    )
    failed, _ = mgr.unprotect_frame(bad_frame, session, direction="outbound")
    assert failed.failure is SecurityFailure.DECRYPT_FAILED

    # Replay of the original frame
    replay, _ = mgr.unprotect_frame(protected, session, direction="outbound")
    assert replay.failure is SecurityFailure.REPLAY

    # Stale frame
    clock.t = 1010.0
    stale_frame = MarineFrame.build(
        message_id="m3", src="marine.domain", dst="rov-1",
        payload=dict(protected.payload), sequence=99, created_at_s=1000.0,
    )
    stale, _ = mgr.unprotect_frame(stale_frame, session, direction="outbound")
    assert stale.failure is SecurityFailure.STALE_MESSAGE


def test_rbac_tls_policy_rate_limit_and_key_rotation():
    clock = Clock(1000.0)
    mgr = MarineSecurityManager(clock=clock, max_messages_per_s=1.0, burst=2)
    _, guest_session = mgr.authenticate_peer(**_handshake_args(mgr, "guest", MarineRole.GUEST))
    denied = mgr.authorize(guest_session, MarinePermission.COMMAND_CONTROL)
    assert denied.failure is SecurityFailure.PERMISSION_DENIED
    assert mgr.authorize(None, MarinePermission.TELEMETRY_READ).failure is SecurityFailure.NO_SESSION

    assert TLSTransportPolicy.required_for(TransportKind.TETHER_ETHERNET, tls_supported=True) is True
    tls_check = TLSTransportPolicy.check(TransportKind.TETHER_ETHERNET, tls_supported=True, tls_active=False)
    assert tls_check.failure is SecurityFailure.TLS_REQUIRED
    assert TLSTransportPolicy.required_for(TransportKind.ACOUSTIC_MODEM, tls_supported=False) is False

    assert isinstance(mgr.key_store, SecureKeyStore)
    new_id = mgr.rotate_key()
    assert new_id.endswith(":v1") and len(mgr.key_store.get(new_id)) == 32

    frame = MarineFrame.build(message_id="r1", src="marine.domain", dst="guest", payload={"a": 1})
    ok1, _ = mgr.protect_frame(frame, guest_session)
    ok2, _ = mgr.protect_frame(frame, guest_session)
    ok3, _ = mgr.protect_frame(frame, guest_session)
    assert ok1.ok and ok2.ok and ok3.failure is SecurityFailure.RATE_LIMITED


def test_security_manager_diagnostics_honest():
    mgr = MarineSecurityManager()
    diag = mgr.diagnostics()
    assert diag["simulated"] is True
    assert diag["key_store"]["hardware_backed"] is False
    assert diag["key_store"]["production_key_storage"] is False
    assert "NOT_CLAIMED" in diag["production_deployment"]
