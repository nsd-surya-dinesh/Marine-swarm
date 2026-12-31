# Marine API Reference (2026-12-30)

All classes are in `ss_droneos.domains.marine` unless otherwise noted. Frozen-contract types remain in `ss_droneos.sdk.contracts`.

## Plugin & composition
- `MarineDomainPlugin(configs=None, *, environment=None, integrity=None, auth_secret=None, clock=None, vehicle_registry=None, capability_registry=None, event_bus=None, approval_verifier=None, mission_service=None, config=None)` — `DomainPlugin` + `CommandHandler`; exposes `manifest`, `validate`, `start`, `stop`, `health`, `capabilities`, `collect_telemetry`, `handle_command`, `register_vehicle`, `vehicle`, `vehicles`, `tick`, `mesh_send`, `issue_peer_identity`, `protect_frame`, `diagnostics`.
- `MarineSSDroneOS` / `build_marine_os` (`ss_droneos.integration_marine`) — composition root; `tick`, `command`, `snapshot`, `shutdown`, `marine`, `marine_gcs`, `marine_gcs_service`, `gateway`, `gcs`, `missions`, `core`.
- `MARINE_COMMAND_KINDS` — marine command vocabulary registered via gateway `extra_command_kinds`.

## Configuration & events
- `MarineDomainConfig`, `MarineVehicleProfileConfig`, `MarineTransportConfig`, `MarineSensorConfig`, `MarineSecurityConfig`, `load_marine_config`, `validate_marine_domain_config`, `redacted_config`.
- `MarineEventKind`, `MarineEvent`, `MarineEventBus` (`publish`, `emit`, `subscribe`, `history`, `diagnostics`, `to_frozen_event`).

## Registry & HAL
- `MarineVehicleRegistry` (`register`, `unregister`, `get`, `list`, `find_by_type`, `find_by_capability`, `find_relays`, `update_health`, `discover_capabilities`).
- `DriverSpec`, `DriverState`, `DriverKind`, `MarineDriver`, `SimulatedDriver`, `DriverManager` (`register`, `start`, `start_all`, `stop`, `stop_all`, `get`, `find_by_kind`, `health_summary`, `diagnostics`).

## Communication
- Legacy: `MarineMeshTransport`, `MarineMessage`, `MarineDelivery`, `MarineLinkMonitor`, `MarineMessageIntegrity`, `TransportProfile`.
- MarineMesh: `MarineFrame` (`build`, `to_dict`, `to_json`, `from_dict`, `from_json`), `TransportCapabilities`, `default_capabilities`, `TransportAdapter`, `SimulatedTransportAdapter`, `LinkQualityTracker`, `RouteDiscovery`, `BandwidthScheduler`, `Fragmenter`, `Reassembler`, `AckPolicy`, `MarineMeshNode` (`add_adapter`, `register_peer`, `set_link`, `send`, `drain`, `receive`, `recover_all`, `diagnostics`), `MeshSendResult`.

## Security & safety
- `MarineCertificateAuthority`, `PeerIdentity`, `SecureKeyStore`, `InMemoryKeyStore`, `RateLimiter`, `MutualAuthenticator`, `AEADFrameChannel`, `TLSTransportPolicy`, `MarineSecurityManager`, `SecurityResult`, `SecurityFailure`, `SecuritySession`.
- `SensorBus`, `SimulatedSensor`, `SensorPlausibilityRules`, `ThrusterAllocation`, `ActuatorBus`, `MarineSafetySupervisor`, `MarineWatchdog`, `StaticTokenAuthenticator`, `validate_marine_config`, `validate_command_input`.

## Autonomy, navigation, mission, policies
- `MarinePose6DOF`, `SurfaceNavigator`, `UnderwaterNavigator`, `NavigationStateEstimator`, `NavObservation`, `NavigationEstimate`, `LocalizationSource`, `AlgorithmMaturity`, `GeofencePolicy`, `WaypointController`.
- `MarineMissionManager`, `MarineMissionPlan`, `MissionStep`, `MissionState` (core), `VehicleMode`, `VehicleModeManager`, `VehicleSafetyPolicy`, `EmergencyRecoveryPolicy`, `MissionSafetyGate`, `RecoveryAction`, `RecoveryDecision`.

## Vehicles, GCS, simulation & faults
- `USV`, `ROV`, `AUV`, `MarineVehicle`, `build_marine_vehicle`, `WaterEnvironment`.
- `MarineGCSView`, `MarineGCSDataSource`, `MarineGCSService`, `ConnectionProvenance`, `GCSSession`, `HARDWARE_GATE_REASON`.
- `MarineScenarioRunner`, `ScenarioResult`, `MarineFaultInjector`, `MarineFaultKind`, `MarineFaultScenarioRunner`.
