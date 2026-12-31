# Marine Key Management Specification (2026-12-30)

**Status:** SOFTWARE INTERFACE + IN-MEMORY IMPLEMENTATION; hardware-backed key storage **NOT IMPLEMENTED**.

## 1. Key hierarchy
1. **CA signing key** (`Ed25519`, generated in `MarineCertificateAuthority`) — trust anchor for peer certificates; currently generated in-process per manager instance, not persisted.
2. **Peer identity key** (`Ed25519`) — proof-of-possession for X.509 certificate; never serialized in telemetry.
3. **Ephemeral ECDH key** (`X25519`) — per-handshake; session keys derived with HKDF-SHA256 over shared secret, salt=nonce, info=`ssd.marine.sec/1.0|session_id`, 64 bytes split into send/recv AES-256 keys.
4. **Session keys** (`AES-256-GCM`) — stored in `SecuritySession` (memory only), expire with `session_ttl_s`, rotated via `MarineSecurityManager.rotate_key()` → `InMemoryKeyStore.rotate`.

## 2. SecureKeyStore contract
`put(key_id, material >= 32 bytes)`, `get`, `delete`, `rotate(key_id, material=None) -> new_key_id`, `key_ids`. `InMemoryKeyStore` reports `backend="IN_MEMORY_SOFTWARE_ONLY"`, `hardware_backed=False`, `production_key_storage=False` and never logs key bytes.

## 3. Lifecycle rules
- **Provisioning:** `MarineSecurityManager.issue_peer_identity(peer_id, role)` issues signed X.509 identity + private proof key to caller; no plaintext secrets written to configuration (`validate_marine_domain_config` rejects `secret`, `password`, `token`, `api_key`, `private_key`, `credential` keys).
- **Rotation:** `rotate_key()` increments key version (`key_id:vN`), preserving old key IDs for controlled handover; re-handshake establishes new ECDH session keys.
- **Revocation:** `revoke_peer(identity)` adds certificate serial to CA revocation set; `verify_certificate` fails closed with `REVOKED_CERTIFICATE`.
- **Expiry:** X.509 validity window and session TTL enforced; fail closed with `EXPIRED_CERTIFICATE` / `NO_SESSION`.
- **Nonce management:** random 96-bit AES-GCM nonce per frame plus AAD-bound monotonic sequence and bounded replay cache (`replay_cache_size`).

## 4. Production gaps (explicit)
No HSM/TPM/secure element, no encrypted persistent key store, no secure provisioning/zeroization, no certificate transport (CRL/OCSP), no multi-device trust anchor distribution, no independent cryptographic audit. Naval deployment requires these before any production security claim.
