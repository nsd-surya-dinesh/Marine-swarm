# ROV Software Specification (2026-12-30)

**Status:** IMPLEMENTED / TESTED / SIMULATED. No tether specification, thruster count, thrust value, depth rating, camera or lighting hardware assumed.

## 1. Capability profile
`marine.rov_teleoperation`, `marine.six_dof_state`, `marine.thruster_allocation_interface`, `marine.depth_control_interface`, `marine.heading_control_interface`, `marine.attitude_stabilization_interface`, `marine.tethered_control_interface`, `marine.camera_lighting_interface`, `marine.pressure_depth_sensor`, `marine.imu_compass_sensor`, `marine.temperature_leak_detection`, `marine.internal_pressure_monitoring`, `marine.battery_tether_health`, `marine.estop_software_state`, `marine.comm_loss_response`, `marine.recovery_workflow` + common services.

## 2. Implemented algorithms (`vehicle.py`, `actuators.py`, `policies.py`)
- `ROV` 6-DOF `MarinePose6DOF` state (depth positive down), depth/heading setpoint simulation when configured (never fabricates depth from `None`), tether software state, leak/internal-pressure state, camera/lighting device gating.
- `ThrusterAllocation` linear 6-DOF→channel mapping **only** when caller supplies matrix and min/max output; otherwise commands reject `NOT_CONFIGURED`.
- `SAFETY_POLICIES[ROV]`: leak or configured depth-limit breach aborts and triggers `TETHER_RECOVERY`; tether/link interruption triggers recovery workflow.

## 3. Driver interfaces
Sensors: pressure/depth, IMU, compass, temperature, leak detection, battery, camera. Transports: TETHER_ETHERNET / SERIAL (wired abstractions) and ACOUSTIC_MODEM fallback. Registered simulated drivers: `marine-rov-01.{sensors,actuators,transport,navigation}`.

## 4. Commands (via CommandGateway)
`SET_DEPTH`, `SET_HEADING`, `SET_TETHER`, `SET_LEAK`, `RECOVER`, `ACTUATOR_COMMAND`, `SEND_MESSAGE`, `EMERGENCY_STOP`, `RESET_SIMULATION`.

## 5. Safety behaviour (ROV-specific)
Communication/tether loss → comm-loss flag + `RecoveryStatus.PENDING`; leak alarm → `LEAK_ALARM`, abort/recovery recommended; software ESTOP zeros actuator software demand only — **not** physical power isolation; configured depth limit enforced, unset = UNKNOWN.

## 6. Telemetry/provenance
`vehicle_mode="ROV"`, `position_kind=UNDERWATER_ESTIMATE`, `payload.underwater_gnss_used=False`, `surface_gnss_fix=UNAVAILABLE` in GCS view, `source=SIMULATED`.
