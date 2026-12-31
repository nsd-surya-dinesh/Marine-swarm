# Marine Blocker Register (2026-12-30)

| ID | Status | Blocker / limitation | Exact evidence | Required action |
|---|---|---|---|---|
| MAR-BLK-01 | **BLOCKED** | No first-class `WATER`/`MARINE` enum in frozen schema 1.0 | `contracts.py` SHA `F5129382…F253B`; Marine uses `DomainKind.SIMULATION` + `marine.*` | A0-reviewed schema 1.1 bump if native water domain enum required |
| MAR-BLK-02 | **BLOCKED** | No physical marine hardware, drivers or qualified parameters | `hal.DriverSpec.hardware_verified=False`, `simulated=True`; `WaterEnvironment` defaults `None` | Hardware drivers + measured limits + HIL/tank/sea trials under separate engineering gates |
| MAR-BLK-03 | **BLOCKED** | Production key storage / PKI / secure element absent | `InMemoryKeyStore` reports `hardware_backed=False`, `production_key_storage=False`; `MarineSecurityManager.diagnostics()["production_deployment"]="NOT_CLAIMED"` | HSM/TPM integration, external trust anchors, CRL/OCSP, independent crypto assessment |
| MAR-BLK-04 | **BLOCKED** | Real TLS/radio/acoustic transport integration absent | `TLSTransportPolicy` is policy-only; `SimulatedTransportAdapter` opens no sockets/radios | Integrate certified transports, validate TLS/AEAD over real links |
| MAR-BLK-05 | **FAIL** (production security), **BLOCKED** (external assessment) | Production mesh security not deployed | `mesh/security.py` `NOT_IMPLEMENTED`; `ss_droneos_meshsec/channel.py` unwired loopback prototype; marine `security.py` software-only | Integrate and independently test before any production security claim |
| MAR-BLK-06 | **FAIL** (concurrent, out of scope) | 8 failing terrain-domain tests in full suite | `logs/MARINE_PROGRAM_FINAL_FULL_20261230.log`: all failures in `tests/**/test_terrain_*.py`; concurrent `ss_droneos/domains/terrain/` files modified 30 Dec 17:52–18:30 | Terrain domain owner to resolve; Marine/non-terrain suite = 1,394 passed / 1 skipped / 0 failed |
| MAR-BLK-07 | **BLOCKED** | LIVE_HARDWARE GCS connection prohibited | `HARDWARE_GATE_REASON` in `gcs_service.py`; `connect(...LIVE_HARDWARE)` raises `PermissionError` | Real physical transport binding + independent qualification |
| MAR-BLK-08 | **BLOCKED** | DC-04 SS-HD propulsion mutex coupling remains in universal core | `safety/gateway.py:780-809`; additive `domain_safety_hook` mitigation only | Extract `PropulsionPolicy` protocol into `safety/policy.py` and rerun safety regressions |
| MAR-BLK-09 | **BLOCKED** | Commit/push of uncommitted working tree | HEAD `cf312aea`; 116+ porcelain lines at program start; checkpoint preserved | Owner review and explicit commit authorization |

## Resolved Marine software defects
DEF-MARINE-02 (scheduler priority order), DEF-MARINE-03 (fragmentation/reassembly base64 chunks), DEF-MARINE-04 (Ed25519 signing/audit/direction), DEF-MARINE-05 (driver registration/config defaults), DEF-MARINE-06 (fault injector setup), plus earlier DEF-SOFT-01 (mesh message-ID retry). All covered by passing regression tests.
