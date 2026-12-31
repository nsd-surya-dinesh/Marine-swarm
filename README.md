# SS Marine Swarm

**Modular, production-oriented marine robotics software subsystem for Uncrewed Surface Vehicles (USV), Remotely Operated Vehicles (ROV) and Autonomous Underwater Vehicles (AUV).**

Published from the verified Marine implementation of SS DroneOS (`HEAD cf312aea2ada9f0cdaad056122a024b5dce7d880`, frozen schema 1.0 contract SHA-256 `F512938298103F2AB215D41E05FACBB50F28330498C8DB10122320E06EAF253B`).

> **Evidence boundary:** This repository contains **implemented, tested, simulated software** plus software-only cryptographic security primitives. It does **not** contain marine hardware drivers, physical validation, sea trials, production PKI/HSM integration or certified safety systems. All simulation results are explicitly labelled `SIMULATED`.

## Purpose
Provide a coherent marine robotics software stack with:
- Separate USV, ROV and AUV capability profiles sharing common marine services;
- Transport-independent **MarineMesh** framed networking with routing, QoS, fragmentation, ACK/retry and store-and-forward;
- Production-oriented software security (X.509 peer identity, mutual authentication, AES-256-GCM AEAD, keystore interface, RBAC, revocation, replay and rate limiting);
- Navigation state estimation, geofence/waypoint autonomy, mission lifecycle, per-vehicle safety policies and recovery;
- Integrated Marine GCS with strict simulated-vs-live-hardware provenance gate;
- Deterministic simulation and fault-injection frameworks.

## Architecture
Minimal frozen schema 1.0 universal core (`ss_droneos/sdk`, `core`, `registry`, `plugin_manager`, `communication`, `telemetry`, `mission`, `gcs`, `safety`, `security`) + additive `ss_droneos/domains/marine/` (23 modules) + `ss_droneos/integration_marine.py`.

The frozen contract has no `WATER` `DomainKind`; the Marine plugin declares `DomainKind.SIMULATION` with `marine.*` namespaced capabilities, `supported_vehicle_types=("USV","ROV","AUV")` and `source=TelemetrySource.SIMULATED` envelopes.

Key modules:
| Area | Modules |
|---|---|
| Contract / config / events | `types.py`, `config.py`, `events.py` |
| Registry & HAL | `registry.py`, `hal.py` |
| Sensors / actuators / environment | `sensors.py`, `actuators.py`, `environment.py` |
| Networking | `communication.py`, `mesh.py` |
| Security / safety | `security.py`, `safety.py` |
| Autonomy / navigation | `navigation.py`, `autonomy.py` |
| Mission / modes / recovery | `mission.py`, `policies.py` |
| Vehicles & plugin | `vehicle.py`, `plugin.py`, `integration_marine.py` |
| GCS / simulation / faults | `gcs.py`, `gcs_service.py`, `simulation.py`, `faults.py` |

Full specifications: `docs/marine/specs/` (16 documents), threat model, key management, transport adapter guide, hardware integration guide, API reference, evidence/blocker registers and release readiness report.

## Installation
Requires Python >= 3.11:
```bash
pip install -e .
# or: pip install pydantic>=2.6 PyYAML>=6.0 cryptography pytest>=8
```

## Test execution
```bash
python -m pytest -o addopts="" -q --tb=short tests/marine
python -m pytest -o addopts="" -q --tb=short
```
Historical baseline from source SS OS workspace: **143 Marine tests passed**, **39/39 deterministic simulated scenarios passed** (24 baseline + 15 fault injection), **1,394 non-terrain core regression tests passed**. See `logs/` and `docs/marine/specs/MARINE_TEST_EVIDENCE_REGISTER.md` for exact commands and results.

## Simulation scenarios
- **24 baseline scenarios** (`simulation.MarineScenarioRunner`): USV navigation, current/wave disturbance, GNSS loss, obstacle detection, communication interruption, battery warning; ROV tethered operation, depth control, sensor failure, acoustic delay, tether interruption, leak alarm, recovery; AUV autonomous mission, dead-reckoning drift, DVL unavailable, acoustic positioning, blackout, battery reserve, mission abort/recovery; AeroMesh latency, packet loss, partition, surface relay.
- **15 fault-injection scenarios** (`faults.MarineFaultScenarioRunner`): RF interruption, acoustic high latency, packet loss, duplicate/out-of-order messages, relay failure, store-and-forward recovery, authentication failure, expired certificate, replay attack, sensor failure, low battery, emergency recovery, mission cancellation, vehicle comm loss.

Every result carries `simulated=True`, `source="SIMULATED"` and `label="SIMULATED SOFTWARE SCENARIO RESULT — NOT PHYSICAL VALIDATION"`.

## Security design
`ss_droneos/domains/marine/security.py` implements X.509 Ed25519 peer identities, certificate expiry/revocation, mutual authentication with proof-of-possession, X25519 ECDH + HKDF-SHA256 session keys, AES-256-GCM AEAD with AAD binding/replay cache/freshness, RBAC, TLS-required transport policy, rate limiting and a software keystore interface with key rotation. **HMAC integrity is not encryption or peer authentication.** No HSM/TPM, external PKI, real radio/TLS link or independent security assessment exists. See `docs/marine/specs/MARINE_SECURITY_THREAT_MODEL.md` and `MARINE_KEY_MANAGEMENT_SPEC.md`.

## Hardware integration status
**NOT IMPLEMENTED / NOT TESTED.** HAL driver specs (`hal.DriverSpec`) carry `hardware_verified=False`, `simulated=True`. No device drivers, depth ratings, thrust values, tether specifications, acoustic link budgets or calibrated sensor accuracies are assumed. Software ESTOP is **not** equivalent to independent physical power isolation. See `docs/marine/specs/MARINE_HARDWARE_INTEGRATION_GUIDE.md`.

## Current limitations
- No first-class `WATER` enum under frozen schema 1.0.
- No hardware integration, HIL, tank or sea-trial qualification.
- Software-only keystore; no production PKI, HSM or independently assessed mesh security.
- All transports are in-process simulations; no sockets, radios, modems or serial devices are opened.
