# Marine Architecture Specification (2026-12-30)

**Status:** IMPLEMENTED / TESTED / SIMULATED (software-only; no hardware qualification).

## 1. Contract and placement
- Frozen schema 1.0 `ss_droneos/sdk/contracts.py` SHA `F512938298103F2AB215D41E05FACBB50F28330498C8DB10122320E06EAF253B` **unchanged**; no `WATER` enum.
- All marine logic resides in `ss_droneos/domains/marine/` with `DomainKind.SIMULATION` and `marine.*` namespaced capabilities; `ss_droneos/integration_marine.py` is the additive composition root. Universal core remains domain-agnostic (0 concrete-domain imports).

## 2. Module map (21 modules)
| Layer | Modules | Responsibility |
|---|---|---|
| Contract/config | `types.py`, `config.py`, `events.py` | Capability profiles, strict domain config + secret rejection, event taxonomy + frozen bridge |
| Registry/HAL | `registry.py`, `hal.py` | Marine vehicle registry/capability discovery, `DriverSpec`/`DriverState`/`SimulatedDriver`/`DriverManager` |
| Physical interfaces | `sensors.py`, `actuators.py`, `environment.py` | 13 sensor kinds, plausibility/isolation, config-driven thruster allocation, UNKNOWN-by-default environment |
| Communication | `communication.py`, `mesh.py` | Legacy facade + full MarineMesh framed stack (adapters, route discovery, QoS, fragmentation, ACK/retry) |
| Security | `security.py`, `safety.py` | X.509/mutual auth/AEAD/keystore/RBAC/rate limiting; safety supervisor, watchdog, audit |
| Autonomy | `navigation.py`, `autonomy.py` | Surface/underwater navigation, inverse-variance fusion, geofence, waypoint guidance |
| Mission/modes | `mission.py`, `policies.py` | Canonical mission lifecycle, per-vehicle safety policies, mode manager, emergency recovery |
| Vehicles/plugin | `vehicle.py`, `plugin.py` | USV/ROV/AUV models, `DomainPlugin`+`CommandHandler` |
| GCS/simulation/faults | `gcs.py`, `gcs_service.py`, `simulation.py`, `faults.py` | Read-only views, GCS service/provenance gate, 24 deterministic scenarios, 15 fault scenarios |

## 3. Integration flow
`CoreServices` → `MarineDomainPlugin` → `CommandGateway` (`MARINE_COMMAND_KINDS` + `_domain_safety_hook` + `gateway.verify_approval`) → `MarineGCSService` + `GCSService`. Marine events bridge to frozen `EventEnvelope`. `MarineMissionManager` shares `MissionService` with core GCS.

## 4. Explicit boundaries
- No first-class `WATER` enum; simulated telemetry only (`source=SIMULATED`).
- HAL driver specs carry `hardware_verified=False`, `simulated=True`; no hardware compatibility claimed.
- Software ESTOP ≠ physical power isolation; watchdog ≠ RTOS.
- DC-04 SS-HD propulsion mutex remains in universal core (`safety/gateway.py:780-809`), mitigated by additive `domain_safety_hook` — domain independence is PARTIAL, not complete.
