# Marine Test Evidence Register (2026-12-30)

Baseline before program: `tests/marine` **88 passed** (`logs/MARINE_PROGRAM_BASELINE_20261230.log`), full suite **1,339 passed / 1 skipped / 0 failed / 1 warning** (`logs/MARINE_PROGRAM_BASELINE_FULL_20261230.log`).

Final execution:
| Suite | Command | Result | Log |
|---|---|---|---|
| Marine | `python -m pytest -o addopts="" -q --tb=short tests/marine` | **143 passed / 0 failed** | `logs/MARINE_PROGRAM_FINAL_MARINE_20261230.log` |
| Full suite (incl. concurrent terrain) | `python -m pytest -o addopts="" -q --tb=short` | **1,459 passed / 1 skipped / 8 failed / 1 warning** — all 8 failures in concurrent `tests/**/test_terrain_*.py` | `logs/MARINE_PROGRAM_FINAL_FULL_20261230.log` |
| Full suite excluding concurrent terrain | `python -m pytest -o addopts="" -q --tb=short --ignore=tests/integration/test_terrain_integration.py --ignore-glob='tests/os_unit/test_terrain_*.py'` | **1,394 passed / 1 skipped / 0 failed / 1 warning** | `logs/MARINE_PROGRAM_FINAL_NONTERRAIN_20261230.log` |

| Area | Tests (new + existing) | Evidence |
|---|---|---|
| Phase 1 architecture (events/config/registry/HAL) | `test_phase1_architecture.py` (5) | `events.py`, `config.py`, `registry.py`, `hal.py`, `plugin.py` |
| Phase 2 MarineMesh | `test_marine_mesh.py` (8) + integration | `mesh.py`; framing, route discovery, QoS, fragmentation, ACK, dedup, store-forward |
| Phase 3 security | `test_marine_security.py` (5) + `test_message_integrity.py` | `security.py`; X.509, mutual auth, AEAD, RBAC, TLS policy, rate limit, key rotation |
| Phase 4 autonomy | `test_autonomy.py` (4) + `test_navigation.py` | `autonomy.py`; inverse-variance fusion, geofence, waypoint, UNKNOWN taxonomy |
| Phase 5 mission/safety | `test_policies.py` (4) + `test_mission_lifecycle.py`, `test_safety_state_transitions.py` | `policies.py`; modes, recovery, mission abort, audit |
| Phase 6 GCS | `test_gcs_service.py` (3) + `test_gcs_telemetry.py` | `gcs_service.py`; provenance gate, sessions, mission planning, authorization |
| Phase 7 simulation/faults | `test_fault_injection.py` (17) + `test_simulation_scenarios.py` (26) | 15 fault + 24 baseline scenarios; all labelled `SIMULATED` |
| Phase 8 integration/interop | `test_integration_interop.py` (7) + `test_integration_marine.py`, `test_backward_compatibility.py` | CoreServices, CommandGateway, GCS, transport interop, config compatibility, frozen SHA |

## Defects found and fixed during this program
1. **DEF-MARINE-02 (Phase 2):** `BandwidthScheduler.due()` returned ready frames in heap-array order instead of priority order → fixed by sorting ready entries by `(rank, ready_at, seq)`; regression `test_bandwidth_scheduler_priority_and_timing`.
2. **DEF-MARINE-03 (Phase 2):** `Fragmenter` mixed partial-JSON and base64 chunks causing `JSONDecodeError` in `Reassembler` → fixed by uniform byte-safe base64 chunking; regressions `test_fragmentation_and_out_of_order_reassembly`, `faults/out_of_order_message`.
3. **DEF-MARINE-04 (Phase 3):** Ed25519 X.509 signing required `algorithm=None`; `_audit` name collision; `unprotect_frame` direction/key selection → fixed; 5 security tests cover negative cases.
4. **DEF-MARINE-05 (Phase 1):** `DriverManager.register` retained failed drivers blocking re-registration; `MarineVehicleProfileConfig` rejected underwater AUV with default surface RF → fixed with isolated registration + vehicle-aware defaults.
5. **DEF-MARINE-06 (Phase 7):** fault injector scenarios for out-of-order, store-forward, sensor alarm and low battery had setup defects → fixed injector; 15/15 fault scenarios pass.

## Status separation
- **PASS:** 143 Marine tests; 1,394 non-terrain regression tests; 39 deterministic `SIMULATED` scenarios.
- **FAIL:** 8 concurrent terrain-domain tests (outside Marine scope; actively changing during this program).
- **BLOCKED:** LIVE_HARDWARE GCS provenance gate, production deployment/secure key storage.
- **NOT TESTED:** physical hardware, sea trials, acoustic/RF hardware, independent security assessment.
