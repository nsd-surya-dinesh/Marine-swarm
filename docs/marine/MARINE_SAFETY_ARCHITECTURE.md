# MARINE SAFETY & CYBERSECURITY ARCHITECTURE

**Status:** Software-only supervision and simulation. **A software emergency stop is NOT equivalent to physical power isolation.** No hardware arming, motor inhibition, certified safety controller or production mesh cryptography is implemented.

## 1. Layered authority

1. **Core `CommandGateway`** (`ss_droneos/safety/gateway.py`): single admission path. Deny-by-default `PermissionPolicy`, `command_id` dedup, expiry, single bounded lease for controlled core kinds, absolute ESTOP precedence, post-ESTOP LOCAL/SYSTEM reset restriction, fail-closed telemetry freshness, HMAC-SHA256 `__ssd_approval` token and audit events.
2. **Marine command registration**: `MARINE_COMMAND_KINDS` in `integration_marine.py` registers marine command vocabulary via the gateway's additive `extra_command_kinds`. Grants are explicit per principal (`SYSTEM`, `LOCAL`, `CUSTOM_GCS`, `MISSION_AUTONOMY`); `EXTERNAL_GCS` remains denied.
3. **Domain safety hook** (`MarineSSDroneOS._domain_safety_hook`): fail-closed additional check rejecting underwater GNSS usage and commands while software ESTOP is latched.
4. **Handler boundary**: `MarineDomainPlugin.set_approval_verifier(gateway.verify_approval)` rejects any direct unapproved command with `UNAUTHORIZED`.
5. **Vehicle-level supervision**: `MarineSafetySupervisor` and `MarineVehicle.update_safety()` evaluate sensor isolation, link state, watchdog, battery reserve, depth limit, geofence and leak alarm; `ActuatorBus` gates all actuator commands on the software ESTOP flag.

## 2. Authentication, authorization and secure configuration

- `AuthenticatorInterface` protocol + `StaticTokenAuthenticator`: HMAC-signed session tokens (`actor:role:expires_at:hex`) with explicit expiry; secrets injected as `bytes`, never stored in config.
- `AuthorizationPolicy` + `MarineRole`/`MarinePermission`: deny-by-default role grants; `ESTOP_RESET` restricted to `SYSTEM` and `SUPERVISOR`.
- `validate_marine_config()` rejects plaintext secret keys (`secret`, `password`, `token`, `api_key`, `private_key`, `credential`) and non-finite numeric values.
- `validate_command_input()` rejects non-mapping payloads, non-finite numbers, invalid depth/battery values, reserved unknown `__` keys and underwater GNSS position sources; gateway-stamped `__ssd_approval` (64-char hex) is accepted.

## 3. Message integrity and plausibility

- `MarineMessageIntegrity`: optional HMAC-SHA256 over canonical message fields; `enforce=True` rejects unsigned/tampered messages. Encryption, mutual auth and TLS are `NOT_IMPLEMENTED`.
- `SensorBus` plausibility bounds and isolation (see `MARINE_SENSOR_INTERFACE_SPEC.md`).
- Fault detection and isolation: `MarineSafetySupervisor.report_fault`/`clear_faults`, `MarineFault` records (`code`, `severity`, `component`, `detail`, `isolated`, `at_s`), and `SafetyDecision.faults`.

## 4. Watchdog and communication loss

- `MarineWatchdog(timeout_s)`: `heartbeat(now_s)`, `check(now_s)` → `WatchdogStatus.expired`; `timeout_s=None` means UNKNOWN/disabled. Expiry sets `comm_loss=True` in `SafetyDecision` and raises `WATCHDOG_EXPIRED` (CRITICAL fault).
- `MarineVehicle.set_link_state` propagates lost/partitioned/degraded state to `MarineSafetySupervisor` and `MarineMeshTransport`, emits `comm.loss`/`comm.restored` event-log entries, and immediately refreshes `safety_decision`.

## 5. Software emergency stop and safe degraded modes

- `EMERGENCY_STOP` / `ESTOP_SOFTWARE` latches `MarineSafetySupervisor._estop` and sets `MarineSafetyState.ESTOP_SOFTWARE`; `ActuatorBus.set_estop(True)` zeros software demand output.
- `RESET_SIMULATION` / `RESET_ESTOP_SOFTWARE` requires `SYSTEM` or `SUPERVISOR` role.
- Degraded modes: `SAFE_DEGRADED` on USV GNSS loss or geofence breach; `DEGRADED` on link loss, sensor isolation or watchdog expiry; `ABORT`/`RECOVERY` on battery reserve breach during active mission, configured depth-limit breach, geofence breach or leak alarm.
- Every ESTOP envelope and diagnostic carries `SOFTWARE_ESTOP_NOTICE`: *"Software emergency-stop state only; NOT equivalent to physical power isolation."*

## 6. Audit trail and recovery

`MarineSafetySupervisor.audit_log()` returns append-style `AuditRecord` entries (`at_s`, `actor`, `action`, `outcome`, `detail`) covering authentication, authorization, integrity checks, fault reports, ESTOP engage/reset, and comm loss/restore. `MarineVehicle.event_log` and `TelemetryEnvelope.payload["event_log"]` surface recent software events to the GCS. Mission abort/recovery is recorded on the canonical `MissionService` report via `MarineMissionManager.abort`, `start_recovery`, `finish_recovery`.
