# SS OS MARINE — GAP AUDIT & IMPLEMENTATION PLAN (2026-12-30)

**Baseline:** HEAD `cf312aea2ada9f0cdaad056122a024b5dce7d880`, branch `main`, frozen schema 1.0 SHA `F512938298103F2AB215D41E05FACBB50F28330498C8DB10122320E06EAF253B` (5,822 B).
**Checkpoint:** `%TEMP%\opencode\ss_os_marine_program_checkpoint_20261230.zip` (2,300 files, 14,994,537 B, SHA `E1BD07728466B9C62A5AD06897836A42B5DC83537D8C30AB9E889B9CE9262505`) + `_manifest.json`.
**Baseline tests:** `tests/marine` **88 passed** (`logs/MARINE_PROGRAM_BASELINE_20261230.log`); full suite **1,339 passed / 1 skipped / 0 failed / 1 warning** (`logs/MARINE_PROGRAM_BASELINE_FULL_20261230.log`).
**Concurrent work preserved:** 116 porcelain lines at start; no reset/clean/commit/push.

## 1. Existing Marine subsystem (audited)
13 modules in `ss_droneos/domains/marine/`: `types`, `environment`, `sensors`, `actuators`, `navigation`, `communication`, `safety`, `mission`, `vehicle`, `plugin`, `gcs`, `simulation`, `__init__` + `ss_droneos/integration_marine.py`.
Strengths: frozen-contract-compatible `DomainPlugin`/`CommandHandler`, 3 distinct capability profiles under `DomainKind.SIMULATION`, configurable UNKNOWN-by-default environment, sensor plausibility/isolation, config-driven thruster allocation, surface/underwater navigation separation (no underwater GNSS), store-and-forward transport with physical constraints, software safety supervisor, 24 deterministic scenarios, 88 tests.
Design reference: `ss_droneos/domains/aeromesh/mesh/{plugin,links,peers,security}.py`, `drone_os/mesh/{routing,rf_model,topology}.py`, `ss_droneos_meshsec/channel.py` (AEAD loopback prototype).

## 2. Gap register (by phase)

| Phase | Gap | Current state | Target module |
|---|---|---|---|
| 1 | Dedicated Marine vehicle registry & capability queries | Only core `VehicleRegistry` + plugin helper | `registry.py` |
| 1 | Hardware abstraction layer, driver lifecycle, plugin registration | No HAL or driver manager | `hal.py` |
| 1 | Domain-specific configuration schema/validation | Ad-hoc dicts + `validate_marine_config` | `config.py` |
| 1 | Unified event/telemetry contract | Envelopes exist; no event taxonomy/dispatcher | `events.py` |
| 2 | Message framing/versioning, adapter lifecycle, route discovery, ACK/retry, bandwidth-aware scheduler, fragmentation/reassembly, link-quality/latency tracking | Basic `MarineMeshTransport`; no framing, ACK policy, fragmentation, dynamic routing | `mesh.py` |
| 3 | Authenticated peer identity, mutual auth, TLS interface, AEAD E2EE, cert/trust management, key storage/provisioning/rotation, replay/nonce, revocation, rate limiting, threat model | HMAC integrity only; unwired AES-GCM prototype | `security.py` + threat-model doc |
| 4 | Navigation state estimator, fusion/covariance, waypoint controller, geofence policy, sensor-health-aware localization, algorithm vs interface vs simulation taxonomy | `SurfaceNavigator`/`UnderwaterNavigator` only | `autonomy.py` |
| 5 | Per-vehicle safety policies, vehicle mode manager, uncertainty thresholds, emergency recovery policy | Generic supervisor; no vehicle-specific policy matrix | `policies.py` |
| 6 | Integrated Marine GCS service with discovery, connection provenance guard, mission planning/authorization, reconnection semantics | Read-only `MarineGCSView` only | `gcs_service.py` |
| 7 | Comprehensive deterministic fault injection (auth failure, expired cert, replay, duplicate/out-of-order, relay failure, store-forward recovery, sensor failure, low battery, etc.) | 24 scenarios; no security/adversarial fault injector | `faults.py` + scenario expansion |
| 8 | Unit/integration/interop/security/mission/simulation/recovery/config tests for all new modules | 88 marine tests | `tests/marine/` expansion |
| 9 | 16 production-oriented specifications & registers | 10 baseline marine docs | `docs/marine/specs/` + docs |

## 3. Implementation order (dependency-driven, with checkpoints)
1. **Phase 1:** `events.py`, `config.py`, `registry.py`, `hal.py` → integrate into `plugin.py` → focused tests.
2. **Phase 2:** `mesh.py` (framing, adapters, route discovery, ACK/retry, QoS scheduler, fragmentation, link quality) → integrate → tests.
3. **Phase 3:** `security.py` (X.509 identities, mutual auth handshake, TLS-capable adapter interface, AES-GCM AEAD, keystore/key rotation, replay/nonce, revocation, rate limiting) → integrate with mesh → negative security tests.
4. **Phase 4:** `autonomy.py` → integrate with vehicle/navigation → tests.
5. **Phase 5:** `policies.py` → integrate with safety/mission/vehicle → tests.
6. **Phase 6:** `gcs_service.py` → integrate with `integration_marine.py` → tests.
7. **Phase 7:** `faults.py` + deterministic scenarios → tests.
8. **Phase 8:** full regression after each major change; final regression + compatibility checks.
9. **Phase 9:** 16 docs + final SHA-256 manifest; Phase 10 separate verdicts.

## 4. Non-negotiable boundaries
- Frozen schema 1.0 untouched; no `WATER` enum; `DomainKind.SIMULATION` + `marine.*` capabilities.
- No invented hardware specs, depth ratings, thrust values, sensor accuracy, acoustic performance or link budgets; all physical values `None`/`UNKNOWN` or caller-configured simulation inputs.
- Cryptography via established `cryptography` library (X.509, AES-GCM, HMAC, hashes) — no custom algorithms.
- Software ESTOP is not physical power isolation; simulation PASS is never physical qualification.
- No hardware compatibility or production-readiness claim without integration and independent assessment.
- No commit/push, no weakening of tests, no OS security bypass.
