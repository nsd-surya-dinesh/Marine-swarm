# Marine Hardware Integration Guide (2026-12-30)

**Status:** INTERFACE GUIDE ONLY — no hardware driver, device, bus or physical compatibility tested.

## 1. Required integration steps (future work, not performed)
1. Implement `hal.MarineDriver` for each physical sensor/actuator/transport with `DriverSpec(simulated=False, hardware_verified=False)` initially; set `hardware_verified=True` only after controlled qualification on target hardware.
2. Provide domain-specific `MarineVehicleConfig` + `MarineDomainConfig` with **measured** limits (depth rating, battery reserve, thruster allocation matrix, acoustic channel profile, geofence) — never copy simulation defaults as physical limits.
3. Register drivers via `DriverManager.register` with required config keys and start/stop lifecycle; rely on fault isolation and `DRIVER_LIFECYCLE` events.
4. Bind real transport adapter implementing `mesh.TransportAdapter` with accurate `TransportCapabilities`; enforce `TLSTransportPolicy` where TLS is supported and `MarineSecurityManager` AEAD for end-to-end protection.
5. Integrate a hardware-backed `SecureKeyStore` (HSM/TPM/secure element), external PKI/trust anchors, certificate revocation distribution and secure provisioning/zeroization.
6. Connect an independent physical power isolation / emergency-stop system; the software ESTOP latch must never be represented as that system.
7. Execute hardware-in-the-loop, tank, acoustic-range, RF-range, environmental and sea-trial qualification with independent QA before `PHYSICALLY_VALIDATED` or `HARDWARE-INTEGRATION-READY` may be claimed.

## 2. Frozen contract constraints
Schema 1.0 has no `WATER` `DomainKind`/`DomainMode`; if a first-class water domain enum is required, obtain A0 approval for schema 1.1. Current plugin remains `DomainKind.SIMULATION` with `marine.*` capabilities.

## 3. Prohibited shortcuts
No inventing depth ratings, thrust values, sensor accuracy, tether specifications or link budgets; no HW compatibility claim from simulated drivers; no WDAC/OS security bypass; no software-ESTOP-as-physical-isolation claim.
