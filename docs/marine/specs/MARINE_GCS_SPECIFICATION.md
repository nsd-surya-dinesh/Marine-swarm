# Marine GCS Specification (2026-12-30)

**Status:** IMPLEMENTED / TESTED / SIMULATED; hardware connection gate **BLOCKED**.

## 1. Components
- `gcs.py::MarineGCSView` — read-only per-vehicle views (identity/type, health, position provenance, depth, heading/attitude, battery, link state, sensor status, mission state, alarms/faults, recovery status, event logs).
- `gcs_service.py::MarineGCSService` — discovery, connection sessions, provenance gate, mission planning/status, command authorization, disconnect/reconnect/heartbeat, event log.
- `integration_marine.py` — exposes `marine`, `marine_gcs_service` and core `GCSService` snapshot.

## 2. Provenance gate (anti-misrepresentation)
`ConnectionProvenance ∈ {SIMULATED, REPLAY, LIVE_HARDWARE, UNKNOWN}`. Calling `connect(..., provenance=LIVE_HARDWARE)` raises `PermissionError(HARDWARE_GATE_REASON)` and emits a `GCS_CONNECTION` ERROR event because no physical transport/device binding exists. Every snapshot carries `simulated_only=True`, `hardware_claim=False`, `is_live_hardware=False`.

## 3. Surface vs underwater position separation
- USV `surface_gnss_fix` populated only for `PositionKind.GNSS_SURFACE_FIX`.
- ROV/AUV `underwater_estimated_position` populated only for `UNDERWATER_ESTIMATE`/`ACOUSTIC_FIX`, with `uncertainty_m` and fusion source.
- Unavailable measurements return `None` / `"UNAVAILABLE"`; `underwater_gnss_used=False` always.

## 4. Sessions and reconnection
`discover_vehicles()` reads `MarineVehicleRegistry`; `connect`, `disconnect`, `reconnect`, `heartbeat` maintain `GCSSession` (provenance, connected, reconnect_count, heartbeat timestamp) with `GCS_CONNECTION` events.

## 5. Mission and authorization
`plan_mission` creates a validated `MarineMissionPlan` via `MarineMissionManager`; `mission_status` returns canonical state + report; `authorize_command(session, permission)` delegates to `MarineSecurityManager.authorize` with RBAC and audit. No command endpoint is exposed by GCS (`command_endpoint="NONE"`).
