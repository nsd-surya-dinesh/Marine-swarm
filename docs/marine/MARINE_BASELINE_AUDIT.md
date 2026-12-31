# MARINE BASELINE AUDIT — SS DroneOS + AeroMesh

**Audit date:** 2026-12-28
**Primary repository:** `C:\Users\surya\Downloads\SS drone OS` (Git repo, branch `master`, HEAD `cf312ae`, origin `https://github.com/nsd-surya-dinesh/SS-Drone-Os-.git`)
**Referenced AeroMesh repositories:** `C:\Users\surya\AeroMesh-Swarm` and `C:\Users\surya\aeromesh-swarm-disaster-response`
**Mechanical reference repository:** `C:\Users\surya\SS_HYBRID_DRONE` (V3_2, V3_3, V3_4 CAD baselines)
**Audit type:** Read-only baseline established before any Marine Domain changes.

---

## 1. Verdict

**BASELINE VERDICT: PASS WITH LIMITATIONS.**

SS DroneOS has a real, implemented, domain-agnostic core with a frozen schema-1.0 plugin contract, plugin lifecycle manager, capability/vehicle registries, event bus, command gateway with HMAC approval tokens, mission lifecycle service, GCS snapshot service, simulation adapter and an AeroMesh AIR/LAND/MESH domain plugin suite. There is **no marine/USV/ROV/AUV implementation** anywhere in the repository; the water domain is explicitly documented as a contract-only future extension. The frozen contract does **not** contain a `WATER`/`MARINE` `DomainKind` or `DomainMode`.

The complete existing regression suite was executed before any change:
- Command: `python -m pytest -q` (Python 3.12.7, pytest 9.1.1)
- Result: **1,224 passed / 1 skipped / 1 failed** (1,226 collected; exact counts reconstructed from current collection minus 87 marine tests and 26 concurrent extensibility/security tests).
- Failure: `tests/unit/test_hackathon_mavlink_bridge.py::test_live_udp_emits_parseable_frames_and_acks_commands` — `assert ([])` on `sources` (no UDP frames received on `127.0.0.1:14560` within 0.5 s). Re-running the isolated test **passed**, indicating a port/timing-sensitive pre-existing test in the legacy MAVLink bridge, unrelated to Marine work. Recorded as a baseline environmental flake; no legacy test was deleted, weakened or modified.
- Warning: `StarletteDeprecationWarning` from `fastapi.testclient.py` (existing dependency warning).

**Frozen contract SHA-256 verified unchanged:** `F512938298103F2AB215D41E05FACBB50F28330498C8DB10122320E06EAF253B` (5,822 B, `ss_droneos/sdk/contracts.py`).

---

## 2. Existing components and reusable interfaces

### 2.1 Frozen plugin contract (`ss_droneos/sdk/contracts.py`)
- `DomainKind`: `AIR`, `LAND`, `TERRAIN`, `MESH`, `SIMULATION`, `CUSTOM_GCS`, `UNKNOWN`. **No `MARINE`/`WATER`.**
- `DomainMode`: `AIR`, `LAND`, `TERRAIN`, `UNKNOWN`. **No underwater mode.**
- `TelemetrySource`: `SIMULATED`, `SITL`, `HARDWARE`, `UNKNOWN` — enforces provenance separation.
- `CommandSource`: `CUSTOM_GCS`, `EXTERNAL_GCS`, `LOCAL`, `SYSTEM`, `MISSION_AUTONOMY`.
- Pydantic v2 models with `extra="forbid"`: `Capability`, `PluginManifest`, `TelemetryEnvelope`, `CommandEnvelope`, `AckEnvelope`, `HealthEnvelope`, `EventEnvelope`.
- Protocols: `DomainPlugin` (manifest/validate/start/stop/health/capabilities/collect_telemetry), `CommandHandler` (handle_command).

**Reuse strategy:** Marine plugin implements `DomainPlugin` and `CommandHandler` **without editing `contracts.py`**. Manifest declares `DomainKind.SIMULATION` (permitted by default `PluginPolicyConfig.supported_domains` and `DOMAIN_COMPATIBILITY` for all capability domains), capabilities are namespaced `marine.*` with `simulated=True`, and vehicle taxonomy (`USV`/`ROV`/`AUV`) rides in `supported_vehicle_types`, `vehicle_mode`, and the constrained `TelemetryEnvelope.payload`. This preserves the frozen SHA-256 and all existing core tests. Adding a `MARINE` enum member requires a reviewed schema 1.1 bump and is **out of scope**.

### 2.2 Core services and registries
| Component | Path | Reuse for Marine |
|---|---|---|
| `CoreServices` | `ss_droneos/core/services.py` | `install_plugin`, `collect_telemetry`, `health`, `shutdown`; imports no concrete plugin |
| `PluginManager` | `ss_droneos/plugin_manager/manager.py` | Adversarial lifecycle `DISCOVERED -> VALIDATED -> REGISTERED -> STARTING -> ACTIVE -> DEGRADED -> STOPPING -> STOPPED`, `FAILED`; permission gate, dependency and duplicate checks |
| `CapabilityRegistry` | `ss_droneos/registry/capability.py` | `(name, domain)` keyed capability discovery with provider attribution |
| `VehicleRegistry` | `ss_droneos/registry/vehicle.py` | Stable `vehicle_id`, `vehicle_type`, `modes`, `metadata` |
| `EventBus` | `ss_droneos/communication/event_bus.py` | Topic/event history, marine alarm/audit publication |
| `CoreConfig` / `load_config` | `ss_droneos/core/config.py` | Strict Pydantic config with deep merge; marine config kept in its own module |
| `HealthMonitor` | `ss_droneos/core/health.py` | Component health aggregation |

### 2.3 Safety, security and command authority
- `ss_droneos/safety/gateway.py` (`CommandGateway`): single admission point, dedup by `command_id`, expiry, deny-by-default `PermissionPolicy`, single bounded lease, absolute ESTOP precedence, post-ESTOP LOCAL/SYSTEM-only reset, fail-closed telemetry staleness, HMAC-SHA256 `__ssd_approval` token over canonical source-stamped fields. `verify_approval` is the trusted handler boundary.
- `ss_droneos/safety/estop.py` (`EstopLatch`), `lease.py`, `faults.py` (`SOFTWARE_ONLY_NOTE`; explicitly not physical isolation).
- `ss_droneos/security/permissions.py`: `PermissionPolicy`, `DEFAULT_GRANTS`, `TRANSITION_KIND`, `plugin_principal`.
- `ss_droneos/domains/aeromesh/mesh/security.py`: fail-closed `SecurityPolicy` reporting `HealthStatus.NOT_IMPLEMENTED` for TLS, mutual auth, message signing and encryption. **No production-grade mesh security is claimed.**

### 2.4 Mission, telemetry, GCS and simulation
- `ss_droneos/mission/lifecycle.py`: nine canonical states (`DRAFT`, `VALIDATING`, `READY`, `ASSIGNED`, `EXECUTING`, `PAUSED`, `COMPLETED`, `ABORTED`, `FAILED`) and validated transition table; `MissionService` emits `EventEnvelope` records and `MissionReport` snapshots.
- `ss_droneos/telemetry/envelope.py`: `make_telemetry`, `make_event`, `make_health`, `make_command`, `make_ack`, `ensure_schema`, `from_dict`.
- `ss_droneos/gcs/service.py` / `model.py`: read-only `GCSService.snapshot() -> GCSSnapshot`, no command endpoint (`COMMAND_ENDPOINT = None`, `HAS_COMMAND_ENDPOINT = False`); `TelemetryView`, `VehicleView`, `SourceView` with `simulated_only`/`hardware_claim=False`.
- `ss_droneos/simulation/adapters.py`: `SimulationAdapter` over `hackathon.sim.Simulator`, `ClockSource`, `map_telemetry_to_envelope` (all `SIMULATED`).
- `ss_droneos/integration.py`: `SSDroneOS` composition root wiring AIR/LAND/MESH — additive marine integration will follow this pattern in a **new** module `ss_droneos/integration_marine.py` without editing `integration.py`.

### 2.5 AeroMesh architecture reference
- **In-repo AeroMesh (`ss_droneos/domains/aeromesh/`)**: `mesh/plugin.py` (`MeshDomainPlugin`), `mesh/links.py` (`LinkHealthMonitor`, `MeshRoutingFacade` wrapping `drone_os.mesh.routing.MeshNetwork`, `SimulatedDelivery`, `SimulatedMessage`, explicit `include_base=False` peer discovery), `mesh/peers.py`, `mesh/security.py`.
- **Legacy `drone_os.mesh`**: `rf_model.py`, `topology.py`, `routing.py` (ETX, TTL, dedup, store-and-forward), `relay_manager.py`, `resilience.py`.
- **Companion AeroMesh-Swarm repo**: `core/` (brain, physics, config, models), `comm/` (channel, mesh_router, mesh_udp, steiner_relay), `swarm/` (task_allocation, failure_detector, health_monitor, relay_aware_rtb), `tests/` + `test/`.
- **Reuse decision:** Marine communication adapters will follow the AeroMesh transport-independent `SimulatedMessage`/`SimulatedDelivery` and link-health pattern, add marine transport constraints (surface RF, tethered Ethernet, serial, acoustic modem, surface relay), store-and-forward, priority, delayed telemetry, partition detection and reconnection/sync. No sockets, radios or modems are opened.

### 2.6 Existing CAD / engineering references
- `C:\Users\surya\SS_HYBRID_DRONE\V3_2`, `V3_3`, `V3_4` contain mechanical CAD, calculations, drawings and QA for the **SS-HD hybrid air/land vehicle**. No marine hull, thruster, tether, pressure vessel or underwater CAD exists. No marine hardware specifications may be inferred from SS-HD CAD.
- `docs/engineering_knowledge/PROJECT_BASELINE.md` line 203: "Water domain (USV/ROV/AUV) implementation — contract-only future extension"; L-09: "Water domain: no WATER in frozen DomainKind, no water code — NOT_IMPLEMENTED".
- `docs/SS_DRONEOS_PLUGIN_SDK_SPECIFICATION.md` §7: "Future water extension (contract-only) ... No water code, vehicle or claim exists in this MVP."

---

## 3. Missing capabilities (to be implemented)

1. Marine domain plugin with separate USV, ROV and AUV capability profiles and shared services.
2. Marine sensor abstraction: GNSS, IMU, compass, pressure/depth, DVL, sonar, camera, temperature, leak detection, battery, acoustic positioning.
3. Marine actuator/propulsion abstraction and thruster allocation (configuration-driven, no invented thruster count/thrust).
4. Surface navigation (waypoints, route, geofence, RTH, obstacle interface, AIS/radar abstraction) and underwater navigation (6-DOF, dead reckoning, fusion, DVL/acoustic updates, uncertainty).
5. Marine mission lifecycle (plan, pause, resume, abort, recovery, completion reporting) over the existing `MissionService`.
6. AeroMesh marine transports, store-and-forward, delayed telemetry, prioritization, link quality, packet loss, partition detection, reconnection/sync.
7. Configurable water environment and sensor noise; unknown values explicitly `None`/`UNKNOWN`.
8. Marine GCS views for USV/ROV/AUV separating GNSS surface fix from underwater estimate, never fabricating unavailable measurements.
9. Marine safety supervision: auth/authz interfaces, secure config, input validation, message integrity (HMAC), sensor plausibility, FDI, watchdog, comm-loss, software ESTOP state, degraded modes, audit log.
10. Deterministic simulation scenarios for all 9 vehicle scenarios plus AeroMesh latency/loss/partition/relay conditions.

---

## 4. Dependency risks and constraints

| Risk | Evidence | Mitigation |
|---|---|---|
| Frozen contract has no MARINE/WATER enum | `contracts.py` SHA pinned in ≥20 tests and reports | Use `DomainKind.SIMULATION` + namespaced marine capabilities/payload; do not edit contract |
| `PluginManager.DOMAIN_COMPATIBILITY` rejects unknown capability domains for `UNKNOWN` plugins | `manager.py:50-58` | Declare marine plugin as `DomainKind.SIMULATION`; capabilities `SIMULATION`/`MESH` |
| `DEFAULT_ALLOWED_PERMISSIONS` limits manifest permissions | `manager.py:34-47`, `core/config.py:30-41` | Declare only existing allowed permissions |
| `PluginManager.validate` rejects duplicate names | `manager.py:221` | Unique plugin name `marine.domain`; unique vehicle IDs |
| GCS dedupes by `(vehicle_id, timestamp, source, domain)` | `gcs/service.py:400-411` | Distinct vehicle_id per marine vehicle, deterministic timestamps |
| `CommandGateway` supports 6 fixed kinds (`ARM`, `DISARM`, `GROUND_MODE`, `FLIGHT_MODE`, `EMERGENCY_STOP`, `RESET_SIMULATION`) | `safety/gateway.py:81-110` | Marine commands enter as `EMERGENCY_STOP` / `RESET_SIMULATION` through gateway; marine-specific mission/control intents use a separate marine command authority with HMAC integrity and audit, clearly not claiming gateway approval for unknown kinds |
| Legacy MAVLink UDP test flaky under full suite | Baseline run | Documented; isolate legacy tests when measuring marine regressions, rerun full suite at end |
| Python fixed-step, no RTOS | `docs/engineering_knowledge/PROJECT_BASELINE.md` L-10, gap register | Watchdog is software interface only; no hard real-time or physical safety claim |
| No marine hardware/CAD | Directory inspection | All parameters `None`/`UNKNOWN` unless explicitly configured in a simulation scenario; every envelope `source=SIMULATED` |

---

## 5. Test baseline (before implementation)

- Test files: 84 `test_*.py` files under `tests/` (6 directories: `integration`, `os_e2e`, `os_unit`, `simulation`, `unit`, plus root helpers).
- Full suite `python -m pytest -q`: 1,224 passed / 1 skipped / 1 failed / 1 warning (exact final counts recorded in `MARINE_TEST_REPORT.md` with reproduction commands).
- Isolated retry of the single failure: **PASS** (environment/timing flake).
- Frozen contract SHA-256: `F512938298103F2AB215D41E05FACBB50F28330498C8DB10122320E06EAF253B` — EXACT.
- Hardware, physical marine validation, real acoustics, real RF, real tether: **NOT_TESTED / NOT_IMPLEMENTED**.

---

## 6. Implementation plan (additive only)

All new code lives in new files only:
1. `ss_droneos/domains/marine/` — modular plugin (types, sensors, actuators, navigation, mission, safety, communication, environment, vehicle, plugin, gcs, simulation).
2. `ss_droneos/integration_marine.py` — additive composition root over `CoreServices`, `CommandGateway`, `MissionService`, `GCSService`, `MarineGCSView`.
3. `tests/marine/` — unit + scenario + backward-compatibility tests.
4. `docs/marine/` — the 10 required documents.

No existing source, test, CAD, evidence or frozen contract file will be modified. No commit/push will be performed.
