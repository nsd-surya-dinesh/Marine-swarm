# MARINE ARCHITECTURE — SS DroneOS + AeroMesh

**Status:** Software / simulation implementation, **NOT physically validated**.
**Source of truth:** `ss_droneos/domains/marine/` and `ss_droneos/integration_marine.py`.

---

## 1. Contract strategy (frozen schema 1.0)

`ss_droneos/sdk/contracts.py` (SHA-256 `F512938298103F2AB215D41E05FACBB50F28330498C8DB10122320E06EAF253B`) is frozen and has **no `MARINE` or `WATER` `DomainKind`/`DomainMode`**. The Marine Domain therefore:

- implements the frozen `DomainPlugin` and `CommandHandler` protocols without editing `contracts.py`;
- declares `manifest.domain = DomainKind.SIMULATION` (accepted by `PluginManager` and `PluginPolicyConfig` defaults);
- names capabilities `marine.*` with `simulated=True`;
- declares `supported_vehicle_types = ("USV", "ROV", "AUV")`;
- carries marine state in `TelemetryEnvelope.vehicle_mode` and constrained `TelemetryEnvelope.payload` (all frozen fields validated with `extra="forbid"`);
- emits `source=TelemetrySource.SIMULATED` and `operating_mode=DomainMode.UNKNOWN` on every envelope.

A future `DomainKind.MARINE` requires a reviewed schema 1.1 bump; see `MARINE_KNOWN_LIMITATIONS.md`.

## 2. Module layout

```
ss_droneos/domains/marine/
  types.py          vocabulary, capability profiles, config, faults, audit records
  environment.py    WaterEnvironment (all physical values None/UNKNOWN by default)
  sensors.py        MarineSensor protocol, SensorBus, plausibility/isolation, SimulatedSensor
  actuators.py      ActuatorBus, ThrusterAllocation (config-driven), ActuatorCommand/Ack
  navigation.py     MarinePose6DOF, SurfaceNavigator, UnderwaterNavigator, obstacle/AIS/radar protocols
  communication.py  AeroMesh-pattern MarineMeshTransport, transport profiles, integrity, link monitor
  safety.py         authentication/authorization interfaces, config/input validation, watchdog, supervisor
  mission.py        MarineMissionManager over canonical MissionService
  vehicle.py        MarineVehicle base + USV, ROV, AUV
  plugin.py         MarineDomainPlugin / MarinePlugin (DomainPlugin + CommandHandler)
  gcs.py            MarineGCSView, MarineGCSDataSource
  simulation.py     deterministic ScenarioRunner and 24 scenarios
ss_droneos/integration_marine.py   additive composition root
tests/marine/                      87 regression tests
```

## 3. Shared services and per-vehicle profiles

All three vehicle classes share `WaterEnvironment`, `MarineMeshTransport`, `MarineMessageIntegrity`, `SensorBus` pattern, `ActuatorBus` pattern, `MarineSafetySupervisor` pattern and `MissionService`. Their capability profiles are distinct (`CAPABILITY_PROFILES` in `types.py`):

| Vehicle | Distinct capabilities (examples) |
|---|---|
| USV | `marine.surface_navigation`, `marine.gnss_position_heading`, `marine.waypoint_navigation`, `marine.route_planning`, `marine.geofence`, `marine.return_to_home`, `marine.obstacle_detection_interface`, `marine.ais_interface`, `marine.radar_interface`, `marine.current_wave_disturbance`, `marine.surface_rf`, `marine.surface_relay`, `marine.gnss_loss_degraded_state` |
| ROV | `marine.rov_teleoperation`, `marine.six_dof_state`, `marine.thruster_allocation_interface`, `marine.depth_control_interface`, `marine.heading_control_interface`, `marine.attitude_stabilization_interface`, `marine.tethered_control_interface`, `marine.camera_lighting_interface`, `marine.pressure_depth_sensor`, `marine.imu_compass_sensor`, `marine.temperature_leak_detection`, `marine.internal_pressure_monitoring`, `marine.battery_tether_health`, `marine.estop_software_state`, `marine.comm_loss_response`, `marine.recovery_workflow` |
| AUV | `marine.auv_autonomous_navigation`, `marine.imu_dead_reckoning`, `marine.sensor_fusion_interface`, `marine.depth_heading_estimation`, `marine.dvl_interface`, `marine.acoustic_positioning_interface`, `marine.sbl_usbl_interface`, `marine.navigation_uncertainty`, `marine.mission_planning`, `marine.mission_pause_resume_abort`, `marine.battery_reserve_monitoring`, `marine.configured_depth_limit`, `marine.acoustic_modem_adapter`, `marine.mission_recovery_reporting` |

## 4. Composition root and command path

`MarineSSDroneOS` (`integration_marine.py`) wires:
`CoreServices` → `MarineDomainPlugin` → `CommandGateway` → `MarineGCSView` + `GCSService`.

- `CommandGateway` is the single command admission point. `MARINE_COMMAND_KINDS` are registered via the gateway's additive `extra_command_kinds` extension; they inherit expiry, deny-by-default `PermissionPolicy`, ESTOP precedence, telemetry freshness, HMAC-SHA256 `__ssd_approval` stamping and audit events.
- `MarineDomainPlugin.set_approval_verifier(gateway.verify_approval)` makes direct plugin calls fail closed with `UNAUTHORIZED`.
- `_domain_safety_hook` is an additional fail-closed interlock that rejects underwater GNSS usage or commands under a latched software ESTOP.
- `MarineMissionManager` shares the same `MissionService` instance as `GCSService`, keeping mission lifecycle state consistent across core and marine views.

## 5. Telemetry provenance

`MarineVehicle.telemetry()` emits one frozen `TelemetryEnvelope` per vehicle with marine payload fields: `marine_vehicle_type`, `position_kind`, `depth_m`, `attitude`, `battery_pct`, `battery_reserve_pct`, `communication_link_state`, `link_quality`, `sensor_status`, `mission_state`, `mission_phase`, `alarms`, `faults`, `recovery_status`, `estop_software`, `safety_state`, `navigation`, `capabilities`, `underwater_gnss_used=False`, `event_log`. Unavailable numeric fields are `None` (never fabricated).

## 6. AeroMesh reuse

The communication layer follows `ss_droneos.domains.aeromesh.mesh` (`SimulatedMessage`/`SimulatedDelivery`, link-health overlay, in-process routing, explicit `simulated=True`), adding marine transport constraints, priority, delayed telemetry, store-and-forward, surface relay, partition detection and reconnection/sync. No new RF physics or socket transport is introduced. See `MARINE_COMMUNICATION_ARCHITECTURE.md`.
