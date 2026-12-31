# AUV Software Specification (2026-12-30)

**Status:** IMPLEMENTED / TESTED / SIMULATED. Underwater GNSS is explicitly forbidden; no DVL/acoustic hardware or accuracy assumed.

## 1. Capability profile
`marine.auv_autonomous_navigation`, `marine.imu_dead_reckoning`, `marine.sensor_fusion_interface`, `marine.depth_heading_estimation`, `marine.dvl_interface`, `marine.acoustic_positioning_interface`, `marine.sbl_usbl_interface`, `marine.navigation_uncertainty`, `marine.mission_planning`, `marine.mission_pause_resume_abort`, `marine.battery_reserve_monitoring`, `marine.configured_depth_limit`, `marine.comm_loss_handling`, `marine.acoustic_modem_adapter`, `marine.mission_recovery_reporting` + common services.

## 2. Implemented algorithms (`navigation.py`, `autonomy.py`, `vehicle.py`, `mission.py`)
- `UnderwaterNavigator`: IMU dead reckoning with configured velocity & uncertainty growth; DVL fusion (`fuse_dvl`); queued acoustic SBL/USBL fixes with configured latency (`request_acoustic_fix`/`apply_due_acoustic_fixes`); configured depth-limit enforcement/clamping.
- `NavigationStateEstimator`: inverse-variance fusion over configured `NavObservation` sources; sensor-health gate excludes isolated sensors; refuses `GNSS_SURFACE` when underwater.
- `AUV` mission planning via `MarineMissionManager` over canonical `MissionService` (pause/resume/abort/recovery/report), battery reserve monitoring, comm-blackout handling.

## 3. Driver interfaces
IMU, compass, pressure/depth, DVL, sonar, acoustic positioning (SBL/USBL), battery; ACOUSTIC_MODEM transport. Registered simulated drivers: `marine-auv-01.{sensors,actuators,transport,navigation}`.

## 4. Commands (via CommandGateway)
`SET_VELOCITIES`, `ACOUSTIC_FIX`, `SEND_MESSAGE`, `EMERGENCY_STOP`, `RESET_SIMULATION`; mission lifecycle via `MarineMissionManager`.

## 5. Safety behaviour (AUV-specific)
No GNSS underwater; DR cannot fabricate an absolute position from `UNKNOWN`; configured depth limit, battery reserve and optional uncertainty threshold govern abort/recovery; acoustic blackout does not halt navigation estimate. Software ESTOP ≠ physical power isolation.

## 6. Telemetry/provenance
`vehicle_mode="AUV"`, `position_kind=UNDERWATER_ESTIMATE|ACOUSTIC_FIX`, explicit `uncertainty_m`, `underwater_gnss_used=False`, `surface_gnss_fix=UNAVAILABLE`, `source=SIMULATED`.
