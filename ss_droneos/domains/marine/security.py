"""Production-oriented Marine security architecture (software implementation).

Uses established ``cryptography`` primitives (X.509/Ed25519, X25519 ECDH,
HKDF-SHA256, AES-256-GCM, HMAC-SHA256).  No custom cryptographic algorithms.

Implemented capabilities:
* Authenticated peer identity via X.509 certificates signed by a configured CA;
* Mutual authentication handshake with proof-of-possession and ephemeral ECDH;
* AEAD end-to-end frame encryption (AES-256-GCM with AAD binding);
* Certificate/trust management, revocation and expiry checks;
* Secure key storage *interface* plus software in-memory keystore (clearly not
  hardware-backed); key provisioning and rotation;
* Replay protection (monotonic sequence + bounded nonce cache + freshness);
* Role-based authorization, rate limiting and fail-closed behaviour.

TLS is expressed as a transport capability requirement/policy; no socket or
real radio session is opened here.  See ``MARINE_SECURITY_THREAT_MODEL.md`` for
trust boundaries and remaining production requirements (hardware key storage,
external PKI, real transport integration and independent assessment).
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol, runtime_checkable

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import x25519
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.x509.oid import NameOID

from .events import MarineEventBus, MarineEventKind
from .mesh import MARINE_MESH_VERSION, MarineFrame
from .safety import MarinePermission, MarineRole, ROLE_PERMISSIONS
from .types import TransportKind

SECURITY_PROTOCOL_VERSION = "ssd.marine.sec/1.0"


class SecurityFailure(str, Enum):
    NONE = "NONE"
    UNTRUSTED_CERTIFICATE = "UNTRUSTED_CERTIFICATE"
    EXPIRED_CERTIFICATE = "EXPIRED_CERTIFICATE"
    REVOKED_CERTIFICATE = "REVOKED_CERTIFICATE"
    IDENTITY_MISMATCH = "IDENTITY_MISMATCH"
    BAD_PROOF = "BAD_PROOF"
    REPLAY = "REPLAY"
    STALE_MESSAGE = "STALE_MESSAGE"
    DECRYPT_FAILED = "DECRYPT_FAILED"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    RATE_LIMITED = "RATE_LIMITED"
    TLS_REQUIRED = "TLS_REQUIRED"
    NO_SESSION = "NO_SESSION"
    INVALID_SEQUENCE = "INVALID_SEQUENCE"


@dataclass(frozen=True)
class SecurityResult:
    ok: bool
    failure: SecurityFailure = SecurityFailure.NONE
    detail: str = ""
    peer_id: str = ""
    session_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok, "failure": self.failure.value, "detail": self.detail,
            "peer_id": self.peer_id, "session_id": self.session_id,
            "protocol": SECURITY_PROTOCOL_VERSION,
        }


# --- Secure key storage interface -----------------------------------------

@runtime_checkable
class SecureKeyStore(Protocol):
    def put(self, key_id: str, material: bytes) -> None: ...
    def get(self, key_id: str) -> bytes: ...
    def delete(self, key_id: str) -> bool: ...
    def rotate(self, key_id: str, material: bytes | None = None) -> str: ...
    def key_ids(self) -> tuple[str, ...]: ...


class InMemoryKeyStore:
    """Software-only versioned keystore; NOT hardware-backed or production HSM."""

    def __init__(self) -> None:
        self._keys: dict[str, bytes] = {}
        self._versions: dict[str, int] = {}

    @staticmethod
    def _validate(key_id: str, material: bytes) -> None:
        if not key_id.strip():
            raise ValueError("key_id must be non-empty")
        if not isinstance(material, (bytes, bytearray)) or len(material) < 32:
            raise ValueError("key material must be >= 32 bytes")

    def put(self, key_id: str, material: bytes) -> None:
        self._validate(key_id, material)
        self._keys[key_id] = bytes(material)
        self._versions[key_id] = self._versions.get(key_id, 0) + 1

    def get(self, key_id: str) -> bytes:
        if key_id not in self._keys:
            raise KeyError(f"unknown key_id: {key_id!r}")
        return self._keys[key_id]

    def delete(self, key_id: str) -> bool:
        self._versions.pop(key_id, None)
        return self._keys.pop(key_id, None) is not None

    def rotate(self, key_id: str, material: bytes | None = None) -> str:
        new_id = f"{key_id}:v{self._versions.get(key_id, 0) + 1}"
        self.put(new_id, bytes(material) if material is not None else secrets.token_bytes(32))
        return new_id

    def key_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._keys))

    def diagnostics(self) -> dict[str, Any]:
        return {
            "backend": "IN_MEMORY_SOFTWARE_ONLY",
            "hardware_backed": False,
            "production_key_storage": False,
            "key_count": len(self._keys),
            "key_ids": self.key_ids(),
        }


# --- Certificate authority and peer identity -------------------------------

@dataclass(frozen=True)
class PeerIdentity:
    peer_id: str
    role: MarineRole
    certificate_fingerprint: str
    serial: int
    not_before_s: float
    not_after_s: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "role", MarineRole(self.role))

    def to_dict(self) -> dict[str, Any]:
        return {
            "peer_id": self.peer_id, "role": self.role.value,
            "certificate_fingerprint": self.certificate_fingerprint,
            "serial": self.serial,
            "not_before_s": self.not_before_s, "not_after_s": self.not_after_s,
        }


class MarineCertificateAuthority:
    """X.509 Ed25519 CA for simulated/authorized peer identity issuance."""

    def __init__(self, *, common_name: str = "SS-OS Marine Simulation CA",
                 validity_s: float = 86400.0, clock: Any = None) -> None:
        if validity_s <= 0:
            raise ValueError("validity_s must be > 0")
        self._clock = clock or time.time
        self._validity_s = float(validity_s)
        now = int(self._clock())
        from cryptography.hazmat.primitives.asymmetric import ed25519
        self._ca_key = ed25519.Ed25519PrivateKey.generate()
        subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
        self.certificate = (
            x509.CertificateBuilder()
            .subject_name(subject).issuer_name(issuer)
            .public_key(self._ca_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(_utc(now - 60))
            .not_valid_after(_utc(now + int(validity_s)))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .sign(self._ca_key, None)
        )
        self._issued: dict[int, PeerIdentity] = {}
        self._revoked: set[int] = set()

    def issue_identity(
        self,
        peer_id: str,
        role: MarineRole | str,
        *,
        validity_s: float | None = None,
        now_s: float | None = None,
    ) -> tuple[PeerIdentity, x509.Certificate, Any]:
        """Issue a signed X.509 cert + Ed25519 proof-of-possession key."""

        from cryptography.hazmat.primitives.asymmetric import ed25519
        now = self._clock() if now_s is None else float(now_s)
        ttl = float(validity_s) if validity_s is not None else self._validity_s
        key = ed25519.Ed25519PrivateKey.generate()
        serial = x509.random_serial_number()
        cert = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, peer_id)]))
            .issuer_name(self.certificate.subject)
            .public_key(key.public_key())
            .serial_number(serial)
            .not_valid_before(_utc(int(now) - 60))
            .not_valid_after(_utc(int(now + ttl)))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(self._ca_key, None)
        )
        identity = PeerIdentity(
            peer_id=peer_id, role=MarineRole(role),
            certificate_fingerprint=hashlib.sha256(cert.public_bytes(
                serialization.Encoding.DER)).hexdigest(),
            serial=serial, not_before_s=now - 60.0, not_after_s=now + ttl,
        )
        self._issued[serial] = identity
        return identity, cert, key

    def verify_certificate(
        self, cert: x509.Certificate, *, now_s: float | None = None
    ) -> tuple[SecurityResult, PeerIdentity | None]:
        now = self._clock() if now_s is None else float(now_s)
        if cert.serial_number in self._revoked:
            return SecurityResult(False, SecurityFailure.REVOKED_CERTIFICATE,
                                  "certificate serial is revoked"), None
        try:
            cert.verify_directly_issued_by(self.certificate)
        except Exception as exc:  # noqa: BLE001 - validation boundary
            return SecurityResult(False, SecurityFailure.UNTRUSTED_CERTIFICATE,
                                  f"{type(exc).__name__}: {exc}"), None
        try:
            nb = cert.not_valid_before_utc.timestamp()
            na = cert.not_valid_after_utc.timestamp()
        except AttributeError:
            nb = cert.not_valid_before.timestamp()
            na = cert.not_valid_after.timestamp()
        if now < nb or now > na:
            return SecurityResult(False, SecurityFailure.EXPIRED_CERTIFICATE,
                                  "certificate outside validity window"), None
        attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        peer_id = str(attrs[0].value) if attrs else ""
        identity = self._issued.get(cert.serial_number)
        if identity is None or identity.peer_id != peer_id:
            return SecurityResult(False, SecurityFailure.UNTRUSTED_CERTIFICATE,
                                  "certificate not registered by this CA"), None
        return SecurityResult(True, peer_id=peer_id), identity

    def revoke(self, serial: int) -> None:
        self._revoked.add(int(serial))

    def is_revoked(self, serial: int) -> bool:
        return int(serial) in self._revoked

    def diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "algorithm": "Ed25519 X.509",
            "issued": len(self._issued),
            "revoked": len(self._revoked),
            "ca_fingerprint": hashlib.sha256(
                self.certificate.public_bytes(serialization.Encoding.DER)).hexdigest(),
        }


def _utc(epoch_s: int):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch_s, tz=timezone.utc).replace(tzinfo=None)


# --- Rate limiting ---------------------------------------------------------

class RateLimiter:
    """Per-peer token bucket for abuse protection."""

    def __init__(self, *, rate_per_s: float = 10.0, burst: int = 20) -> None:
        if rate_per_s <= 0 or burst < 1:
            raise ValueError("rate_per_s must be > 0 and burst >= 1")
        self.rate = float(rate_per_s)
        self.burst = int(burst)
        self._tokens: dict[str, float] = {}
        self._last: dict[str, float] = {}

    def allow(self, peer_id: str, *, now_s: float) -> bool:
        tokens = self._tokens.get(peer_id, float(self.burst))
        last = self._last.get(peer_id, float(now_s))
        elapsed = max(0.0, float(now_s) - last)
        tokens = min(float(self.burst), tokens + elapsed * self.rate)
        if tokens < 1.0:
            self._tokens[peer_id] = tokens
            self._last[peer_id] = float(now_s)
            return False
        self._tokens[peer_id] = tokens - 1.0
        self._last[peer_id] = float(now_s)
        return True


# --- Mutual authentication and session keys -------------------------------

@dataclass
class SecuritySession:
    session_id: str
    local_id: str
    peer_id: str
    peer_role: MarineRole
    send_key: bytes
    recv_key: bytes
    created_at_s: float
    expires_at_s: float
    next_send_seq: int = 0
    recv_seqs: dict[str, int] = field(default_factory=dict)
    replay_cache: deque[str] = field(default_factory=lambda: deque(maxlen=1024))

    def __post_init__(self) -> None:
        object.__setattr__(self, "peer_role", MarineRole(self.peer_role))


class MutualAuthenticator:
    """Certificate + proof-of-possession mutual authentication with X25519 HKDF."""

    def __init__(
        self,
        ca: MarineCertificateAuthority,
        *,
        max_clock_skew_s: float = 2.0,
        session_ttl_s: float = 3600.0,
        replay_cache_size: int = 1024,
        bus: MarineEventBus | None = None,
        clock: Any = None,
    ) -> None:
        self.ca = ca
        self.max_clock_skew_s = float(max_clock_skew_s)
        self.session_ttl_s = float(session_ttl_s)
        self.replay_cache_size = int(replay_cache_size)
        self.bus = bus
        self._clock = clock or time.time
        self._sessions: dict[str, SecuritySession] = {}
        self._seen_handshakes: set[str] = set()

    def _now(self) -> float:
        return float(self._clock())

    def authenticate(
        self,
        *,
        local_id: str,
        local_ephemeral: Any,
        peer_cert_der: bytes,
        peer_ephemeral_pub: bytes,
        nonce: str,
        timestamp_s: float,
        proof_signature: bytes,
        now_s: float | None = None,
    ) -> tuple[SecurityResult, SecuritySession | None]:
        now = self._now() if now_s is None else float(now_s)
        if abs(now - float(timestamp_s)) > self.max_clock_skew_s:
            return self._fail(SecurityFailure.STALE_MESSAGE, local_id, "handshake timestamp outside skew"), None
        if nonce in self._seen_handshakes:
            return self._fail(SecurityFailure.REPLAY, local_id, "handshake nonce replayed"), None
        self._seen_handshakes.add(nonce)
        try:
            cert = x509.load_der_x509_certificate(peer_cert_der)
        except Exception as exc:  # noqa: BLE001
            return self._fail(SecurityFailure.UNTRUSTED_CERTIFICATE, local_id, str(exc)), None
        result, identity = self.ca.verify_certificate(cert, now_s=now)
        if not result.ok or identity is None:
            return self._fail(result.failure, local_id, result.detail), None
        # Proof of possession over canonical handshake statement.
        statement = f"{SECURITY_PROTOCOL_VERSION}|{local_id}|{identity.peer_id}|{nonce}|{timestamp_s:.6f}".encode("utf-8")
        try:
            cert.public_key().verify(proof_signature, statement)
        except Exception:  # noqa: BLE001 - fail closed
            return self._fail(SecurityFailure.BAD_PROOF, local_id,
                              "certificate proof-of-possession signature invalid"), None
        try:
            peer_public = x25519.X25519PublicKey.from_public_bytes(peer_ephemeral_pub)
            shared = local_ephemeral.exchange(peer_public)
        except Exception as exc:  # noqa: BLE001
            return self._fail(SecurityFailure.NO_SESSION, local_id, f"ECDH failed: {exc}"), None
        session_id = hashlib.sha256(
            f"{local_id}|{identity.peer_id}|{nonce}".encode("utf-8")).hexdigest()[:32]
        material = HKDF(
            algorithm=hashes.SHA256(), length=64, salt=nonce.encode("utf-8"),
            info=f"{SECURITY_PROTOCOL_VERSION}|{session_id}".encode("utf-8"),
        ).derive(shared)
        session = SecuritySession(
            session_id=session_id, local_id=local_id, peer_id=identity.peer_id,
            peer_role=identity.role, send_key=material[:32], recv_key=material[32:],
            created_at_s=now, expires_at_s=now + self.session_ttl_s,
            replay_cache=deque(maxlen=self.replay_cache_size),
        )
        self._sessions[session_id] = session
        return SecurityResult(True, peer_id=identity.peer_id, session_id=session_id), session

    def session(self, session_id: str) -> SecuritySession | None:
        session = self._sessions.get(session_id)
        if session is not None and self._clock() > session.expires_at_s:
            self._sessions.pop(session_id, None)
            return None
        return session

    def _fail(self, failure: SecurityFailure, local_id: str, detail: str) -> SecurityResult:
        if self.bus is not None:
            self.bus.emit(MarineEventKind.SECURITY_REJECTED, detail=detail,
                          severity="WARN", payload={"failure": failure.value, "local_id": local_id})
        return SecurityResult(False, failure, detail)


# --- AEAD end-to-end frame protection -------------------------------------

class AEADFrameChannel:
    """AES-256-GCM AEAD protection for MarineFrame payloads with AAD binding."""

    def __init__(self, *, max_clock_skew_s: float = 2.0, bus: MarineEventBus | None = None) -> None:
        self.max_clock_skew_s = float(max_clock_skew_s)
        self.bus = bus

    @staticmethod
    def _aad(frame: MarineFrame, session_id: str, direction: str) -> bytes:
        return (
            f"{SECURITY_PROTOCOL_VERSION}|{MARINE_MESH_VERSION}|{session_id}|{direction}|"
            f"{frame.message_id}|{frame.src}|{frame.dst}|{frame.sequence}|"
            f"{frame.created_at_s:.6f}|{frame.transport.value}"
        ).encode("utf-8")

    def protect(self, frame: MarineFrame, session: SecuritySession, *, now_s: float) -> tuple[SecurityResult, MarineFrame | None]:
        if self._clock_now(now_s) > session.expires_at_s:
            return self._reject(SecurityFailure.NO_SESSION, "session expired"), None
        seq = session.next_send_seq
        nonce = secrets.token_bytes(12)  # 96-bit random nonce, bound via AAD + seq
        plaintext = __import__("json").dumps(
            frame.payload, sort_keys=True, separators=(",", ":"), default=str
        ).encode("utf-8")
        aad = self._aad(frame, session.session_id, "tx")
        ciphertext = AESGCM(session.send_key).encrypt(nonce, plaintext, aad)
        session.next_send_seq += 1
        protected = MarineFrame.build(
            message_id=frame.message_id, src=frame.src, dst=frame.dst,
            kind=frame.kind,
            payload={
                "sec": {
                    "v": SECURITY_PROTOCOL_VERSION,
                    "sid": session.session_id,
                    "seq": seq,
                    "nonce": nonce.hex(),
                    "ct": ciphertext.hex(),
                }
            },
            priority=frame.priority, created_at_s=frame.created_at_s,
            ttl=frame.ttl, transport=frame.transport, sequence=seq,
            integrity=hashlib.sha256(ciphertext).hexdigest(),
        )
        return SecurityResult(True, peer_id=session.peer_id, session_id=session.session_id), protected

    def unprotect(
        self,
        frame: MarineFrame,
        session: SecuritySession,
        *,
        now_s: float,
        direction: str = "inbound",
    ) -> tuple[SecurityResult, MarineFrame | None]:
        if self._clock_now(now_s) > session.expires_at_s:
            return self._reject(SecurityFailure.NO_SESSION, "session expired"), None
        if abs(float(now_s) - frame.created_at_s) > self.max_clock_skew_s:
            return self._reject(SecurityFailure.STALE_MESSAGE, "frame outside freshness window"), None
        sec = frame.payload.get("sec")
        if not isinstance(sec, dict):
            return self._reject(SecurityFailure.DECRYPT_FAILED, "missing AEAD envelope"), None
        seq = sec.get("seq")
        nonce_hex = sec.get("nonce")
        ct_hex = sec.get("ct")
        if not isinstance(seq, int) or not isinstance(nonce_hex, str) or not isinstance(ct_hex, str):
            return self._reject(SecurityFailure.DECRYPT_FAILED, "malformed AEAD envelope"), None
        replay_key = f"{session.session_id}:{seq}"
        if seq <= session.recv_seqs.get("aead", -1) or replay_key in session.replay_cache:
            return self._reject(SecurityFailure.REPLAY, f"replayed sequence {seq}"), None
        aad = self._aad(frame, session.session_id, "tx")
        try:
            key = session.send_key if direction == "outbound" else session.recv_key
            plaintext = AESGCM(key).decrypt(bytes.fromhex(nonce_hex), bytes.fromhex(ct_hex), aad)
            payload = __import__("json").loads(plaintext.decode("utf-8"))
        except Exception:  # noqa: BLE001 - fail closed
            return self._reject(SecurityFailure.DECRYPT_FAILED, "AEAD authentication failed"), None
        session.recv_seqs["aead"] = seq
        session.replay_cache.append(replay_key)
        restored = MarineFrame.build(
            message_id=frame.message_id, src=frame.src, dst=frame.dst,
            kind=frame.kind, payload=dict(payload), priority=frame.priority,
            created_at_s=frame.created_at_s, ttl=frame.ttl,
            transport=frame.transport, sequence=frame.sequence,
            integrity=frame.integrity,
        )
        return SecurityResult(True, peer_id=session.peer_id, session_id=session.session_id), restored

    @staticmethod
    def _clock_now(now_s: float) -> float:
        return float(now_s)

    def _reject(self, failure: SecurityFailure, detail: str) -> SecurityResult:
        if self.bus is not None:
            self.bus.emit(MarineEventKind.SECURITY_REJECTED, detail=detail,
                          severity="WARN", payload={"failure": failure.value})
        return SecurityResult(False, failure, detail)


# --- TLS transport policy -------------------------------------------------

class TLSTransportPolicy:
    """Declares which transports require TLS when the medium supports it."""

    @staticmethod
    def required_for(transport: TransportKind, *, tls_supported: bool) -> bool:
        if transport in (TransportKind.TETHER_ETHERNET, TransportKind.SURFACE_RF):
            return tls_supported
        return False

    @staticmethod
    def check(transport: TransportKind, *, tls_supported: bool, tls_active: bool) -> SecurityResult:
        if TLSTransportPolicy.required_for(transport, tls_supported=tls_supported) and not tls_active:
            return SecurityResult(False, SecurityFailure.TLS_REQUIRED,
                                  f"TLS required on {transport.value} but not active")
        return SecurityResult(True)


# --- Top-level security manager -------------------------------------------

class MarineSecurityManager:
    """Composes identity, mutual auth, AEAD, RBAC, revocation, rate limiting."""

    def __init__(
        self,
        *,
        local_id: str = "marine.domain",
        ca: MarineCertificateAuthority | None = None,
        key_store: SecureKeyStore | None = None,
        clock: Any = None,
        bus: MarineEventBus | None = None,
        max_messages_per_s: float = 20.0,
        burst: int = 40,
        max_clock_skew_s: float = 2.0,
    ) -> None:
        self.local_id = local_id
        self._clock = clock or time.time
        self.bus = bus
        self.ca = ca or MarineCertificateAuthority(clock=self._clock)
        self.key_store = key_store or InMemoryKeyStore()
        self.authenticator = MutualAuthenticator(
            self.ca, max_clock_skew_s=max_clock_skew_s, bus=bus, clock=self._clock
        )
        self.aead = AEADFrameChannel(max_clock_skew_s=max_clock_skew_s, bus=bus)
        self.rate_limiter = RateLimiter(rate_per_s=max_messages_per_s, burst=burst)
        self._roles: dict[str, MarineRole] = {}
        self._audit_log: list[dict[str, Any]] = []

    def _now(self) -> float:
        return float(self._clock())

    def _audit(self, ok: bool, failure: SecurityFailure, detail: str, peer_id: str = "") -> None:
        self._audit_log.append({
            "at_s": self._now(), "ok": ok, "failure": failure.value,
            "detail": detail, "peer_id": peer_id, "simulated": True,
        })
        if not ok and self.bus is not None:
            self.bus.emit(MarineEventKind.SECURITY_REJECTED, detail=detail,
                          severity="WARN", payload={"failure": failure.value, "peer_id": peer_id})

    def issue_peer_identity(
        self, peer_id: str, role: MarineRole | str, *, validity_s: float | None = None
    ) -> tuple[PeerIdentity, bytes, Any]:
        identity, cert, key = self.ca.issue_identity(peer_id, role, validity_s=validity_s)
        self._roles[peer_id] = identity.role
        return identity, cert.public_bytes(serialization.Encoding.DER), key

    def revoke_peer(self, identity: PeerIdentity) -> None:
        self.ca.revoke(identity.serial)
        self._audit(True, SecurityFailure.NONE, f"revoked {identity.peer_id}", identity.peer_id)

    def rotate_key(self, key_id: str = "marine.session.key") -> str:
        new_id = self.key_store.rotate(key_id)
        self._audit(True, SecurityFailure.NONE, f"rotated {key_id} -> {new_id}")
        return new_id

    def authenticate_peer(
        self,
        *,
        local_ephemeral: Any,
        peer_cert_der: bytes,
        peer_ephemeral_pub: bytes,
        nonce: str,
        timestamp_s: float,
        proof_signature: bytes,
    ) -> tuple[SecurityResult, SecuritySession | None]:
        result, session = self.authenticator.authenticate(
            local_id=self.local_id, local_ephemeral=local_ephemeral,
            peer_cert_der=peer_cert_der, peer_ephemeral_pub=peer_ephemeral_pub,
            nonce=nonce, timestamp_s=timestamp_s, proof_signature=proof_signature,
        )
        self._audit(result.ok, result.failure, result.detail or "authenticated", result.peer_id)
        return result, session

    def authorize(self, session: SecuritySession | None, permission: MarinePermission) -> SecurityResult:
        if session is None:
            return SecurityResult(False, SecurityFailure.NO_SESSION, "no authenticated session")
        role = self._roles.get(session.peer_id, session.peer_role)
        allowed = permission in ROLE_PERMISSIONS.get(role, frozenset())
        result = SecurityResult(
            allowed,
            SecurityFailure.NONE if allowed else SecurityFailure.PERMISSION_DENIED,
            "authorized" if allowed else f"role {role.value} lacks {permission.value}",
            peer_id=session.peer_id, session_id=session.session_id,
        )
        self._audit(allowed, result.failure, result.detail, session.peer_id)
        return result

    def protect_frame(self, frame: MarineFrame, session: SecuritySession | None,
                      *, transport: TransportKind = TransportKind.SURFACE_RF,
                      tls_supported: bool = False, tls_active: bool = False) -> tuple[SecurityResult, MarineFrame | None]:
        tls_check = TLSTransportPolicy.check(transport, tls_supported=tls_supported, tls_active=tls_active)
        if not tls_check.ok:
            self._audit(False, tls_check.failure, tls_check.detail)
            return tls_check, None
        if session is None:
            return self._audit_result(SecurityFailure.NO_SESSION, "no authenticated session"), None
        if not self.rate_limiter.allow(session.peer_id, now_s=self._now()):
            return self._audit_result(SecurityFailure.RATE_LIMITED, "peer exceeded rate limit", session.peer_id), None
        result, protected = self.aead.protect(frame, session, now_s=self._now())
        self._audit(result.ok, result.failure, result.detail or "frame protected", session.peer_id)
        return result, protected

    def unprotect_frame(
        self,
        frame: MarineFrame,
        session: SecuritySession | None,
        *,
        direction: str = "inbound",
    ) -> tuple[SecurityResult, MarineFrame | None]:
        if session is None:
            return self._audit_result(SecurityFailure.NO_SESSION, "no authenticated session"), None
        expected_src = session.peer_id if direction == "inbound" else session.local_id
        if frame.src != expected_src:
            return self._audit_result(SecurityFailure.IDENTITY_MISMATCH,
                                      f"frame src does not match authenticated {direction} endpoint",
                                      session.peer_id), None
        result, restored = self.aead.unprotect(frame, session, now_s=self._now(), direction=direction)
        self._audit(result.ok, result.failure, result.detail or "frame authenticated", session.peer_id)
        return result, restored

    def _audit_result(self, failure: SecurityFailure, detail: str, peer_id: str = "") -> SecurityResult:
        self._audit(False, failure, detail, peer_id)
        return SecurityResult(False, failure, detail, peer_id=peer_id)

    def diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "protocol": SECURITY_PROTOCOL_VERSION,
            "ca": self.ca.diagnostics(),
            "key_store": self.key_store.diagnostics(),
            "active_sessions": len(self.authenticator._sessions),
            "audit_entries": len(self._audit_log),
            "tls_policy": "required when transport advertises tls_supported",
            "production_deployment": "NOT_CLAIMED: requires external PKI, hardware key storage and independent assessment",
        }


__all__ = [
    "AEADFrameChannel",
    "InMemoryKeyStore",
    "MarineCertificateAuthority",
    "MarineSecurityManager",
    "MutualAuthenticator",
    "PeerIdentity",
    "RateLimiter",
    "SECURITY_PROTOCOL_VERSION",
    "SecureKeyStore",
    "SecurityFailure",
    "SecurityResult",
    "SecuritySession",
    "TLSTransportPolicy",
]
