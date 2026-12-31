# MARINE KNOWN LIMITATIONS & EXTERNAL BLOCKERS

## 1. Frozen contract limitation

`ss_droneos/sdk/contracts.py` (SHA-256 `F512938298103F2AB215D41E05FACBB50F28330498C8DB10122320E06EAF253B`, schema 1.0) has no `MARINE`/`WATER` `DomainKind` or underwater `DomainMode`. The Marine Domain uses `DomainKind.SIMULATION` with `marine.*` capabilities, `supported_vehicle_types`, `vehicle_mode` and `payload` fields. A dedicated `DomainKind.MARINE` requires an A0-reviewed schema 1.1 contract bump; it was deliberately not performed.

## 2. No hardware or physical validation

- No USV hull, ROV frame, AUV pressure vessel, thruster, tether, acoustic modem, RF radio, GNSS receiver, IMU, DVL, sonar, AIS receiver, radar, camera or leak sensor exists in this repository.
- No marine CAD, BOM, thrust allocation matrix, depth rating, tether specification, sensor accuracy, battery specification or operating envelope exists.
- All physical/environment parameters default to `None` (`UNKNOWN`). All telemetry is `source=SIMULATED`.
- **NOT TESTED:** physical validation, underwater qualification, water-tank or sea trials, hardware-in-the-loop, real acoustic/RF/tether links, real GNSS fixes.

## 3. Software-only safety and cybersecurity

- Software ESTOP is a state flag that gates `ActuatorBus` software commands; it is **not** a physical power isolation system, certified emergency stop or hardware interlock.
- `MarineWatchdog` is a Python heartbeat check; no RTOS or hard real-time deadline guarantee exists.
- `MarineMessageIntegrity` provides HMAC-SHA256 integrity only. Encryption, TLS, mutual authentication, PKI, peer identity and production-grade mesh security are `NOT_IMPLEMENTED` / `NOT_CLAIMED`.
- `StaticTokenAuthenticator` uses a shared symmetric secret for simulated session tokens; no secure key storage, hardware root of trust or credential rotation is implemented.
- `ThrusterAllocation` rejects commands as `NOT_CONFIGURED` unless a matrix and output limits are supplied; no default thrust values are invented.

## 4. Physical communication and navigation constraints

- Underwater RF, Wi-Fi and GNSS are explicitly rejected as dependable underwater communication/positioning methods.
- Acoustic latency, bandwidth, packet loss and attenuation are configurable simulation abstractions, not measured channel behaviour.
- Surface relay routing is simulated in-process over `MarineLinkMonitor`; no real multi-hop radio or acoustic network is established.
- Underwater navigation starts from an explicitly configured estimate or acoustic fix; dead reckoning cannot fabricate an absolute position from `UNKNOWN`.
- Underwater uncertainty growth is a configurable linear surrogate, not a certified INS error model.

## 5. Simulation scope

- 24 deterministic software scenarios cover the requested USV, ROV, AUV and AeroMesh conditions; all results are labelled `SIMULATED`.
- Wave disturbance uses a sinusoidal surrogate, not CFD or seakeeping analysis.
- No Gazebo or Webots marine world, ROS 2 marine nodes, or live 3-process marine network exists; the existing Gazebo/Webots evidence covers the SS-HD air/land vehicle only.

## 6. External blockers (software work continued)

| Blocker | Impact | Status |
|---|---|---|
| Absence of marine hardware, test tank and sea-trial access | No physical validation or underwater qualification possible | EXTERNAL BLOCKER |
| Frozen schema 1.0 contract (A0 review required for schema 1.1) | No native `DomainKind.MARINE` / underwater `DomainMode` | OPEN / REQUIRES APPROVAL |
| No validated marine physics parameters (density, currents, waves, acoustic channel, thruster dynamics) | All environment values remain configurable/UNKNOWN | OPEN |
| No production mesh cryptography / PKI / secure key storage | No production-grade security claim | NOT_IMPLEMENTED |
| No marine CAD or propulsion specification in `SS_HYBRID_DRONE` | No hardware interface or allocation matrix can be derived | EXTERNAL BLOCKER |
| Live 3-process simulation test `tests/os_e2e/test_gazebo_live_mesh.py::...` opt-in flag | 1 test skipped in full suite (pre-existing) | SKIPPED (opt-in) |
