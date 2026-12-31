# Marine Mission & Safety Specification (2026-12-30)

**Status:** IMPLEMENTED / TESTED / SIMULATED. Software ESTOP ≠ physical power isolation.

## 1. Mission lifecycle
`MarineMissionManager` wraps canonical `MissionService` (9-state transition table) with `MarineMissionPlan`/`MissionStep`, pause/resume/abort/complete, battery reserve, configured depth limit, `abort_on_comm_loss`, recovery start/finish and `MissionReport` generation.

## 2. Vehicle modes (`policies.py::VehicleModeManager`)
Per-vehicle validated transition tables:
- USV: `IDLE`, `SURFACE_TRANSIT`, `SURFACE_HOLD`, `GNSS_DENIED_SAFE`, `SAFE_MODE`, `SOFTWARE_ESTOP`.
- ROV: `IDLE`, `ROV_TETHERED`, `ROV_DEPTH_HOLD`, `ROV_RECOVERY`, `SAFE_MODE`, `SOFTWARE_ESTOP`.
- AUV: `IDLE`, `AUV_MISSION`, `AUV_DEAD_RECKONING`, `AUV_ACOUSTIC_UPDATE`, `AUV_ABORT`, `AUV_SURFACE_RECOVERY`, `SAFE_MODE`, `SOFTWARE_ESTOP`.
Software ESTOP absolute precedence: blocks all non-IDLE transitions while latched.

## 3. Safety policies (`SAFETY_POLICIES`)
All thresholds `None` by default (no invented limits):
- USV: `rth_on_gnss_loss=True`, `rth_on_geofence_breach=True`; comm loss holds safe surface state.
- ROV: leak or depth-limit breach aborts with `TETHER_RECOVERY`; tether/link interruption triggers recovery workflow.
- AUV: configured depth limit, battery reserve and optional `max_uncertainty_m` govern abort/recovery; underwater GNSS never used; blackout preserves navigation estimate.

## 4. Emergency recovery (`EmergencyRecoveryPolicy`, `MissionSafetyGate`)
`RecoveryAction ∈ {NONE, RETURN_TO_HOME, HOLD_POSITION, ABORT_MISSION, TETHER_RECOVERY, CONFIGURED_DEPTH_ASCENT, SURFACE_RECOVERY, SOFTWARE_ESTOP_REQUIRED}`. `CONFIGURED_DEPTH_ASCENT` is emitted only when a depth limit is configured — no default ascent depth invented. `MissionSafetyGate.evaluate` cancels active missions on recovery abort and emits `RECOVERY` events.

## 5. Supervision and audit
`MarineSafetySupervisor` evaluates link state, watchdog, battery reserve, configured depth limit, geofence, leak, GNSS availability and sensor isolation; `MarineEventBus` and `AuditRecord` log decisions. `CommandGateway` provides HMAC approval, ESTOP latch, deny-by-default permissions and additive `_domain_safety_hook`.

## 6. Boundary
Software-only safety state: no physical circuit, power isolator, releases, ballast, thruster kill or certified marine safety function exists.
