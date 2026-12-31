# MARINE FEATURE MATRIX

**Legend:**
- `SIMULATED` — implemented deterministic software/simulation behaviour, labelled `source=SIMULATED`.
- `INTERFACE_ONLY` — typed abstraction/protocol with no hardware driver; simulated defaults return `None`/`UNKNOWN` unless configured.
- `NOT_IMPLEMENTED` — deliberately absent; no claim made.
- `NOT_TESTED` — cannot be tested without external hardware/runtime.

No row in this matrix represents physical validation or hardware qualification.

| Area | Required capability | Implementation evidence | Test evidence | Status |
|---|---|---|---|---|
| Plugin | Vehicle type registration (USV/ROV/AUV) | `plugin.py`, `types.py`, `vehicle.py` | `test_plugin_registration.py`, `test_backward_compatibility.py` | SIMULATED |
| Plugin | Capability discovery, separate profiles | `CAPABILITY_PROFILES`, `capability_profile()`, `CoreServices.install_plugin` | `test_plugin_registration.py` | SIMULATED |
| Plugin | Frozen `DomainPlugin`/`CommandHandler` surface | `plugin.py` (SHA unchanged) | `test_plugin_registration.py` | SIMULATED |
| USV | Surface navigation, waypoints, route | `navigation.py::SurfaceNavigator`, `vehicle.py::USV` | `test_usv_capabilities.py`, `test_navigation.py` | SIMULATED |
| USV | GNSS position and heading abstraction | `sensors.py::SimulatedSensor(GNSS)`, `USV.set_gnss_fix` | `test_usv_capabilities.py`, `test_sensors.py` | INTERFACE_ONLY / SIMULATED |
| USV | Geofence, return-to-home | `SurfaceNavigator.inside_geofence`, `trigger_rth` | `test_usv_capabilities.py`, `test_navigation.py` | SIMULATED |
| USV | Obstacle detection interface | `ObstacleDetectionInterface`, `SimulatedObstacleSource` | `test_usv_capabilities.py` | INTERFACE_ONLY / SIMULATED |
| USV | AIS / radar integration abstractions | `AISInterface`, `RadarInterface` | `test_usv_capabilities.py` | INTERFACE_ONLY |
| USV | Current and wave disturbance simulation | `WaterEnvironment.disturbance_at` | `test_usv_capabilities.py`, scenario `usv_current_wave_disturbance` | SIMULATED |
| USV | Battery/vehicle health, comm-loss, GNSS-loss degraded state | `USV.step`, `MarineSafetySupervisor.evaluate` | `test_usv_capabilities.py`, 3 USV scenarios | SIMULATED |
| ROV | Teleoperation, 6-DOF state | `ROV`, `MarinePose6DOF` | `test_rov_capabilities.py` | SIMULATED |
| ROV | Thruster allocation abstraction | `ThrusterAllocation`, `ActuatorBus` | `test_rov_capabilities.py` | INTERFACE_ONLY |
| ROV | Depth/heading/attitude control interfaces | `ROV.set_depth/heading`, `ActuatorCommand` | `test_rov_capabilities.py`, 2 ROV scenarios | SIMULATED |
| ROV | Tether control and tether health | `ROV.set_tether`, `tether_diagnostics` | `test_rov_capabilities.py`, `rov_tether_interruption` | SIMULATED |
| ROV | Camera/lighting interfaces | `ActuatorBus.configure_device`, `ROV` metadata | `test_rov_capabilities.py` | INTERFACE_ONLY |
| ROV | Pressure/depth, IMU/compass, temp/leak, internal pressure | `SensorKind` + `SensorBus` + ROV state | `test_sensors.py`, `test_rov_capabilities.py` | INTERFACE_ONLY / SIMULATED |
| ROV | Emergency-stop software state, comm-loss response, recovery workflow | `ROV.set_leak`, `begin_recovery`, `complete_recovery`, `MarineSafetySupervisor` | `test_rov_capabilities.py`, 4 ROV scenarios | SIMULATED |
| AUV | Autonomous underwater navigation, IMU dead reckoning | `UnderwaterNavigator.dead_reckoning_step`, `AUV` | `test_auv_capabilities.py`, `auv_autonomous_mission` | SIMULATED |
| AUV | Sensor fusion abstraction, depth/heading estimation | `AUV.apply_dvl`, `apply_acoustic_fix`, `UnderwaterNavigator` | `test_auv_capabilities.py` | SIMULATED |
| AUV | DVL, acoustic positioning, SBL/USBL abstraction | `SensorKind.DVL`, `ACOUSTIC_POSITIONING`, `request_acoustic_fix` | `test_auv_capabilities.py`, 2 AUV scenarios | INTERFACE_ONLY / SIMULATED |
| AUV | Navigation uncertainty estimation | `pose.uncertainty_m`, `uncertainty_growth_m_per_s` | `test_auv_capabilities.py`, `auv_dead_reckoning_drift` | SIMULATED |
| AUV | Mission planning, pause/resume/abort, battery reserve, depth limit | `MarineMissionManager`, `AUV`, `UnderwaterNavigator.clamp_depth_command` | `test_mission_lifecycle.py`, `test_auv_capabilities.py`, 3 AUV scenarios | SIMULATED |
| AUV | Communication blackout, mission recovery/completion reporting | `AUV.set_link_state`, `MarineMissionManager.finish_recovery`, `report()` | `test_auv_capabilities.py`, `auv_comm_blackout` | SIMULATED |
| AUV | Underwater GNSS | Explicitly forbidden (`UNDERWATER_GNSS_FORBIDDEN`, payload constraint) | `test_auv_capabilities.py`, `test_marine_communication.py` | NOT_IMPLEMENTED (by design) |
| Comm | Surface RF, tethered Ethernet, serial, acoustic modem, surface relay | `TransportKind`, `TransportProfile`, `MarineMeshTransport` | `test_marine_communication.py` | INTERFACE_ONLY / SIMULATED |
| Comm | Store-and-forward, delayed telemetry, prioritization | `MarineMeshTransport.send/drain/_store_forward/_delayed_telemetry` | `test_marine_communication.py`, 4 AeroMesh scenarios | SIMULATED |
| Comm | Link quality, packet loss, partition, reconnection/sync | `MarineLinkMonitor`, `sync_on_reconnect` | `test_marine_communication.py` | SIMULATED |
| Sensors | GNSS, IMU, compass, pressure/depth, DVL, sonar, camera, temp, leak, battery, acoustic positioning | `sensors.py` | `test_sensors.py` | INTERFACE_ONLY / SIMULATED |
| Environment | Temperature, pressure, depth, salinity, density, current, waves, visibility, noise, attenuation, uncertainty | `WaterEnvironment` (all `None` by default) | `test_sensors.py`, `test_usv_capabilities.py` | SIMULATED (configurable) |
| GCS | Separate USV/ROV/AUV views, provenance separation | `MarineGCSView`, `MarineGCSDataSource`, `GCSService` | `test_gcs_telemetry.py`, `test_integration_marine.py` | SIMULATED |
| Safety | Auth/authz, secure config, input validation, integrity, plausibility, FDI, watchdog, comm-loss, software ESTOP, degraded modes, audit, abort/recovery | `safety.py`, `CommandGateway` integration | `test_safety_state_transitions.py`, `test_message_integrity.py`, `test_integration_marine.py` | SIMULATED |
| Security | TLS, mutual auth, encryption, production mesh security | Honestly reported `NOT_IMPLEMENTED` | `test_message_integrity.py` | NOT_IMPLEMENTED |
| Hardware | Real marine sensors, thrusters, tethers, modems, radios, AIS/radar | None | None | NOT_TESTED |
