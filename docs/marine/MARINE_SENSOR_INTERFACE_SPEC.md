# MARINE SENSOR INTERFACE SPECIFICATION

**Status:** Software interfaces and deterministic simulated providers only. No hardware driver, calibration, accuracy figure, depth rating or sensor specification is assumed.

## 1. Common interface

`ss_droneos/domains/marine/sensors.py` defines the runtime-checkable `MarineSensor` protocol:

```python
class MarineSensor(Protocol):
    kind: SensorKind
    def read(self, now_s: float) -> SensorSample: ...
    def status(self) -> str: ...
```

`SensorSample` fields: `kind`, `value` (`Any`; `None` = explicitly unavailable), `timestamp_s`, `status` (`OK` / `UNAVAILABLE` / `IMPLAUSIBLE` / `ISOLATED`), `source` (`SIMULATED`), `detail`. `sample.available` is `True` only when `status == "OK"` and `value is not None`.

`SensorBus` registers sensors by `SensorKind`, applies `SensorPlausibilityRules`, tracks `_last_good` for rate-of-change checks, and isolates a sensor after `isolation_threshold` consecutive implausible readings (`reset()` clears isolation).

## 2. Sensor kinds

| `SensorKind` | Software purpose | Simulated default |
|---|---|---|
| `GNSS` | Surface position/heading fix | Unavailable unless configured; never used underwater |
| `IMU` | Attitude/angular-rate state | Unavailable unless configured |
| `COMPASS` | Heading state `[0, 360)` | Unavailable unless configured |
| `PRESSURE_DEPTH` | Pressure/depth reading | Unavailable unless configured |
| `DVL` | Bottom-lock/velocity observation | Unavailable unless configured |
| `SONAR` | Obstacle/range observation | Unavailable unless configured |
| `CAMERA` | Visual payload interface | Unavailable unless configured |
| `TEMPERATURE` | Water temperature | Unavailable unless configured |
| `LEAK_DETECTION` | Leak alarm state | Unavailable unless configured |
| `BATTERY` | Battery percentage `[0, 100]` | Unavailable unless configured |
| `ACOUSTIC_POSITIONING` | SBL/USBL acoustic position update | Unavailable unless configured |
| `AIS` | USV AIS target-report integration abstraction | Unavailable unless configured |
| `RADAR` | USV radar contact integration abstraction | Unavailable unless configured |

`SimulatedSensor(kind, provider, environment=..., seed=...)` calls `provider(now_s)`; returning `None` marks the measurement unavailable. `fail()` simulates dropout; `set_override(value)` injects an implausible reading for fault-isolation testing; `recover()` clears both.

## 3. Plausibility and fault isolation

`SensorPlausibilityRules` (all bounds configurable, no invented physical limits except mathematically valid domains such as depth `>= 0` and battery `[0, 100]`):
- finite numeric checks for numeric sensor kinds;
- `min_depth_m` / `max_depth_m` (`None` disables bound);
- `min_battery_pct` / `max_battery_pct`;
- `min_temperature_c` / `max_temperature_c`;
- compass heading `[0, 360)`;
- `max_step_per_s[kind]` rate-of-change check against `_last_good`.

An implausible or isolated reading returns `value=None` so it is never displayed as telemetry. Isolated sensors emit `SENSOR_ISOLATED:<KIND>` alarms through `MarineSafetySupervisor.evaluate()`.

## 4. Configurable environment parameters (`WaterEnvironment`)

Every parameter defaults to `None` (`UNKNOWN`) and is returned as `"UNKNOWN"` by `to_dict()`:

`water_temperature_c`, `surface_pressure_pa`, `depth_m`, `salinity_psu`, `density_kg_m3`, `current_east_m_s`, `current_north_m_s`, `wave_height_m`, `wave_period_s`, `wave_direction_deg`, `visibility_m`, `sensor_noise_std` (per-sensor Gaussian sigma), `comm_attenuation_db_per_m`, `navigation_uncertainty_m`.

- `pressure_at_depth_pa(depth_m)` computes `p_surface + rho * 9.80665 * depth` only when `surface_pressure_pa`, `density_kg_m3` and depth are configured; otherwise returns `None`.
- `disturbance_at(t_s)` returns configured current components and a sinusoidal wave surrogate only when wave height and period are configured; unconfigured components are `None`.
- `noise_std(sensor)` returns the configured sigma or `None`; `SimulatedSensor` applies seeded Gaussian noise only when configured.
