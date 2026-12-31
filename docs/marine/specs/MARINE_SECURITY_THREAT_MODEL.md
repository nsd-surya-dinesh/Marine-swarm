# Marine Security Threat Model (2026-12-30)

**Implementation status:** IMPLEMENTED / TESTED in software (simulation-only deployment boundary); production security **NOT DEPLOYED**.

## 1. Assets and trust boundaries
| Asset | Boundary | Protection |
|---|---|---|
| Command authority | `CommandGateway` | HMAC-SHA256 approval token, deny-by-default RBAC, ESTOP precedence, audit |
| Peer identity | X.509 CA (`MarineCertificateAuthority`) | Ed25519 certificates, CN↔peer_id binding, expiry/revocation, proof-of-possession signature |
| Session keys | `MutualAuthenticator` | X25519 ECDH + HKDF-SHA256, session TTL, rekey/rotation |
| Frame payload | `AEADFrameChannel` | AES-256-GCM with AAD (version, session, direction, IDs, seq, timestamp, transport), random 96-bit nonce, sequence replay cache, freshness window |
| Transport link | `TLSTransportPolicy` | TLS required where medium advertises `tls_supported`; fail closed |
| Key material | `SecureKeyStore` / `InMemoryKeyStore` | Software-only versioned keystore; **not hardware-backed** |
| Abuse/DoS | `RateLimiter` | Per-peer token bucket |

## 2. Threats addressed (with test evidence)
| Threat | Mitigation | Test |
|---|---|---|
| Impersonation / forged certificate | CA verification, proof-of-possession, identity mismatch check | `test_x509_identity_expiry_and_revocation`, `test_mutual_auth_handshake_replay_stale_and_bad_proof`, `test_aead_encryption_tamper_replay_and_freshness` |
| Expired/revoked credentials | `not_valid_before/after`, revocation set, CA cert expiry | same |
| Replay (handshake & frames) | Handshake nonce set; monotonic sequence + replay cache | `test_mutual_auth_handshake_replay_stale_and_bad_proof`, `test_aead_encryption_tamper_replay_and_freshness`, `faults/replay_attack` |
| Eavesdropping / tampering | AES-256-GCM AEAD with AAD binding | `test_aead_encryption_tamper_replay_and_freshness` |
| Timestamp manipulation | Clock skew window + frame freshness | same |
| Privilege escalation | `MarineRole`/`MarinePermission` deny-by-default | `test_rbac_tls_policy_rate_limit_and_key_rotation` |
| Flooding/abuse | `RateLimiter` | same |
| Downgrade to unencrypted on TLS-capable transport | `TLSTransportPolicy` fail closed | same |
| Underwater GNSS/RF injection | mesh + gateway + input constraints | `test_marine_mesh.py`, `test_marine_security.py`, `test_marine_communication.py` |

## 3. Residual threats / not yet addressed
- Hardware secure element / HSM / secure boot / attestation: **NOT IMPLEMENTED**.
- External PKI, certificate revocation distribution (CRL/OCSP), trust anchor provisioning across devices: **INTERFACE ONLY / NOT IMPLEMENTED**.
- Real radio/acoustic jamming, side-channel attacks, physical capture: **NOT TESTED**.
- Independent third-party cryptographic review / penetration test: **NOT TESTED**.
- TLS session binding to real sockets/transports: **POLICY ONLY** (no socket opened).

## 4. Honest classification
HMAC integrity (`CommandGateway`, `MarineMessageIntegrity`) is **not** encryption or peer authentication. The unwired `ss_droneos_meshsec` AES-GCM loopback prototype is **not** production security. `ss_droneos/domains/marine/security.py` implements real established cryptographic primitives in software but is **NOT** declared production-ready pending hardware key storage, transport integration and independent assessment.
