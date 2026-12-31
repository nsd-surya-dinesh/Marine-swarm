# USV Software Specification (2026-12-30)

**Status:** IMPLEMENTED / TESTED / SIMULATED. No physical AIS, radar, GNSS, propulsion or hull assumed.

## 1. Capability profile
`marine.surface_navigation`, `marine.gnss_position_heading`, `marine.waypoint_navigation`, `marine.route_planning`, `marine.geofence`, `marine.return_to_home`, `marine.obstacle_detection_interface`, `marine.ais_interface`, `marine.radar_interface`, `marine.current_wave_disturbance`, `marine.surface_rf`, `marine.surface_relay`, `marine.gnss_loss_degraded_state`, `marine.comm_loss_degraded_state` + common marine services.

## 2. Implemented algorithms (`autonomy.py`, `navigation.py`, `vehicle.py`)
- `SurfaceNavigator`: GNSS surface-fix validation, waypoint progression, RTH target, geofence (circle/bounds), obstacle/AIS/radar contact aggregation, `SAFE_DEGRADED`/`HOLD` states.
- `WaypointController`: deterministic guidance with desired heading, cross-track error, configured tolerance/speed.
- `GeofencePolicy`: configured circle/bounds only; unset returns `None` (UNKNOWN), never "safe".
- `USV.set_gnss_fix`, `USV.lose_gnss`: on GNSS loss pose becomes `NONE`, no fabricated position; `GNSS_UNAVAILABLE` alarm; RTH if configured.
- `WaterEnvironment.disturbance_at`: configured current + sinusoidal wave surrogate (simulation only).
- `start_recovery`/`complete_recovery` in `MarineMissionManager`; `SAFETY_POLICIES[USV].rth_on_gnss_loss=True`, `rth_on_geofence_breach=True`.

## 3. Driver interfaces (no hardware assumed)
GNSS, compass, battery, obstacle, AIS, radar via `hal.DriverSpec` / `sensors.MarineSensor` / `navigation.*Interface`. Registered simulated drivers: `marine-usv-01.{sensors,actuators,transport,navigation}`.

## 4. Commands (via CommandGateway)
`SET_WAYPOINTS`, `RETURN_TO_HOME`, `GNSS_LOSS`, `ACTUATOR_COMMAND`, `SEND_MESSAGE`, `EMERGENCY_STOP`, `RESET_SIMULATION`.

## 5. Safety behaviour (USV-specific)
GNSS loss or geofence breach → `SAFE_DEGRADED` / RTH; communication loss → hold last safe surface state, no position fabrication; surface RF allowed only for surface endpoints; USV may be registered as `surface_relay=True` for underwater→GCS paths. Software ESTOP is not physical power isolation.

## 6. Telemetry/provenance
`TelemetryEnvelope.vehicle_mode="USV"`, `position_kind=GNSS_SURFACE_FIX|NONE`, `payload.surface_gnss_fix` in GCS view, `source=SIMULATED`.
