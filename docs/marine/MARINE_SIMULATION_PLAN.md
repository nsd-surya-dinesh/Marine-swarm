# MARINE SIMULATION PLAN & SCENARIO RESULTS

**LABEL:** ALL RESULTS BELOW ARE **SIMULATED SOFTWARE SCENARIO RESULTS — NOT PHYSICAL VALIDATION**.
Runner: `ss_droneos.domains.marine.simulation.MarineScenarioRunner`.
Each `ScenarioResult` carries `simulated=True`, `source="SIMULATED"` and `label="SIMULATED SOFTWARE SCENARIO RESULT — NOT PHYSICAL VALIDATION"`. Reproduce with `python -m pytest -q tests/marine/test_simulation_scenarios.py` (24 parametrized cases + catalog/determinism checks).

## 1. USV scenarios (6)

| Scenario | Simulation input / trigger | Explicit criteria | Result |
|---|---|---|---|
| `usv_normal_waypoint` | Simulated GNSS fix + 2-waypoint route | telemetry emitted, GNSS surface fix, waypoint index advances | PASS (simulated) |
| `usv_current_wave_disturbance` | Configured east/north current and wave height/period | configured current applied, wave surrogate present, label present | PASS (simulated) |
| `usv_gnss_loss` | `lose_gnss()` after fix | `SAFE_DEGRADED`, `x/y=None`, `GNSS_UNAVAILABLE` alarm | PASS (simulated) |
| `usv_obstacle_detection` | `SimulatedObstacleSource` contact | contact detected, `HOLD`, no waypoint advance | PASS (simulated) |
| `usv_comm_interruption` | Link `LOST` | `comm_loss`, `COMM_LOSS` alarm, `DEGRADED` | PASS (simulated) |
| `usv_battery_warning` | Configured initial battery, reserve, drain | `BATTERY_RESERVE_WARNING`, battery decreased | PASS (simulated) |

## 2. ROV scenarios (7)

| Scenario | Simulation input / trigger | Explicit criteria | Result |
|---|---|---|---|
| `rov_tethered_operation` | Tether connected, depth/heading setpoints | tether connected, setpoints applied, link connected | PASS (simulated) |
| `rov_depth_control` | Depth setpoint 6 m from 0 m | approaches setpoint, 6-DOF state present | PASS (simulated) |
| `rov_sensor_failure` | Implausible pressure/depth override (-50 m) | sensor isolated, no fabricated value, `SENSOR_ISOLATED` alarm | PASS (simulated) |
| `rov_acoustic_comm_delay` | Acoustic latency 2.0 s, bandwidth 200 bit/s | `DELAYED`, no early delivery, delivered after latency | PASS (simulated) |
| `rov_tether_interruption` | Tether `False` | comm loss, recovery pending, tether health `INTERRUPTED` | PASS (simulated) |
| `rov_leak_alarm` | Leak alarm `True` | `LEAK_ALARM`, recovery and abort recommended | PASS (simulated) |
| `rov_recovery_workflow` | Tether loss → `begin_recovery` → `complete_recovery` | `IN_PROGRESS` → `RECOVERED` | PASS (simulated) |

## 3. AUV scenarios (7)

| Scenario | Simulation input / trigger | Explicit criteria | Result |
|---|---|---|---|
| `auv_autonomous_mission` | Mission + initial acoustic fix + DR velocities | mission `EXECUTING`, no GNSS, DR position advances | PASS (simulated) |
| `auv_dead_reckoning_drift` | Configured `uncertainty_growth_m_per_s=0.5` | uncertainty grows, no GNSS | PASS (simulated) |
| `auv_dvl_unavailable` | `apply_dvl(None, None)` | `dvl_available=False`, fusion source `DVL_UNAVAILABLE` | PASS (simulated) |
| `auv_acoustic_positioning_update` | SBL/USBL fix with uncertainty 1.5 m | `ACOUSTIC_FIX`, uncertainty updated, not GNSS | PASS (simulated) |
| `auv_comm_blackout` | Link `LOST` | comm loss detected, navigation estimate preserved | PASS (simulated) |
| `auv_battery_reserve_warning` | Battery 20 %, reserve 22 %, active mission | reserve warning, abort recommended | PASS (simulated) |
| `auv_mission_abort_recovery` | Abort + recovery workflow | `ABORTED`, `IN_PROGRESS`, `RECOVERED`, report state `ABORTED` | PASS (simulated) |

## 4. AeroMesh marine communication scenarios (4)

| Scenario | Simulation input / trigger | Explicit criteria | Result |
|---|---|---|---|
| `mesh_latency` | Acoustic latency 3.0 s, 100 bit/s, telemetry priority | `DELAYED`, no early delivery, delivered after latency | PASS (simulated) |
| `mesh_packet_loss` | Acoustic `packet_loss_prob=1.0`, 5 messages | all dropped, drop count = 5 | PASS (simulated) |
| `mesh_network_partition` | All AUV links `PARTITIONED` | partition detected, `QUEUED`, delivered on sync | PASS (simulated) |
| `mesh_surface_relay` | Direct AUV→GCS lost; USV relay usable | relay path used, delivered, underwater `SURFACE_RF` rejected | PASS (simulated) |

## 5. Method, scope and limitations

- Deterministic seeded RNG (`seed=42`, sensor bus seeds per vehicle index) and deterministic clock injection; `test_scenarios_deterministic` verifies identical results across two full runs.
- Wave motion is a simple sinusoidal surrogate, not a seakeeping/hydrodynamic model; acoustic latency/bandwidth/loss are configurable abstractions, not channel measurements.
- No Gazebo/Webots marine world, no ROS 2 marine nodes, no hardware-in-the-loop, no physical water tank or sea trial exists. All 24 scenarios are software simulation checks only.
