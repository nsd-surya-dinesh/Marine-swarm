"""Marine navigation state estimation and autonomy interfaces.

Explicit taxonomy separates **implemented algorithms** (deterministic fusion,
guidance, geofence), **driver interfaces** (sensor/actuator protocols in
``sensors.py``/``actuators.py``/``hal.py``) and **simulation-only** behaviour.
Underwater GNSS and underwater RF are never accepted as localization inputs.
No physical sensor accuracy, speed limit or heading authority is assumed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .navigation import UNDERWATER_GNSS_FORBIDDEN, MarinePose6DOF
from .sensors import SensorBus
from .types import PositionKind, SensorKind


class LocalizationSource(str, Enum):
    GNSS_SURFACE = "GNSS_SURFACE"
    IMU_DEAD_RECKONING = "IMU_DEAD_RECKONING"
    DVL = "DVL"
    ACOUSTIC_SBL_USBL = "ACOUSTIC_SBL_USBL"
    FUSED = "FUSED"
    UNKNOWN = "UNKNOWN"
    NONE = "NONE"


class AlgorithmMaturity(str, Enum):
    IMPLEMENTED_ALGORITHM = "IMPLEMENTED_ALGORITHM"
    DRIVER_INTERFACE_ONLY = "DRIVER_INTERFACE_ONLY"
    SIMULATION_ONLY = "SIMULATION_ONLY"


@dataclass(frozen=True)
class NavObservation:
    source: LocalizationSource
    x_m: float | None = None
    y_m: float | None = None
    depth_m: float | None = None
    heading_deg: float | None = None
    uncertainty_m: float | None = None
    velocity_east_m_s: float | None = None
    velocity_north_m_s: float | None = None
    timestamp_s: float = 0.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "source", LocalizationSource(self.source))
        if self.uncertainty_m is not None and (not math.isfinite(self.uncertainty_m) or self.uncertainty_m < 0):
            raise ValueError("uncertainty_m must be finite and >= 0 or None")


@dataclass
class NavigationEstimate:
    pose: MarinePose6DOF
    horizontal_uncertainty_m: float | None = None
    depth_uncertainty_m: float | None = None
    heading_uncertainty_deg: float | None = None
    source: LocalizationSource = LocalizationSource.NONE
    contributing_sources: tuple[str, ...] = ()
    rejected_sources: tuple[str, ...] = ()
    sensor_health: dict[str, str] = field(default_factory=dict)
    simulated: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "pose": self.pose.to_dict(),
            "horizontal_uncertainty_m": self.horizontal_uncertainty_m,
            "depth_uncertainty_m": self.depth_uncertainty_m,
            "heading_uncertainty_deg": self.heading_uncertainty_deg,
            "source": self.source.value,
            "contributing_sources": list(self.contributing_sources),
            "rejected_sources": list(self.rejected_sources),
            "sensor_health": dict(self.sensor_health),
            "underwater_gnss_used": False,
            "simulated": self.simulated,
        }


class NavigationStateEstimator:
    """Inverse-variance fusion over available, plausible localization sources.

    Configured uncertainty values drive weighting; no default accuracy is
    invented.  DR propagation only occurs when a previous position estimate and
    configured velocity are both available; otherwise uncertainty grows and
    position is not fabricated.
    """

    def __init__(
        self,
        *,
        underwater: bool = False,
        uncertainty_growth_m_per_s: float | None = None,
        sensor_bus: SensorBus | None = None,
    ) -> None:
        self.underwater = bool(underwater)
        self.uncertainty_growth_m_per_s = uncertainty_growth_m_per_s
        self.sensor_bus = sensor_bus
        self.estimate = NavigationEstimate(
            pose=MarinePose6DOF(position_kind=PositionKind.NONE),
            source=LocalizationSource.NONE,
        )
        self._observations: list[NavObservation] = []

    def _source_allowed(self, source: LocalizationSource) -> tuple[bool, str]:
        if self.underwater and source is LocalizationSource.GNSS_SURFACE:
            return False, "GNSS is not available underwater"
        sensor_by_source = {
            LocalizationSource.GNSS_SURFACE: SensorKind.GNSS,
            LocalizationSource.IMU_DEAD_RECKONING: SensorKind.IMU,
            LocalizationSource.DVL: SensorKind.DVL,
            LocalizationSource.ACOUSTIC_SBL_USBL: SensorKind.ACOUSTIC_POSITIONING,
        }
        sensor = sensor_by_source.get(source)
        if self.sensor_bus is not None and sensor is not None:
            if sensor not in self.sensor_bus.kinds():
                return False, f"{sensor.value} sensor not registered"
            if self.sensor_bus.isolation_active(sensor):
                return False, f"{sensor.value} sensor isolated"
        return True, ""

    def dead_reckoning_step(
        self,
        dt_s: float,
        *,
        velocity_east_m_s: float | None = None,
        velocity_north_m_s: float | None = None,
        heave_m_s: float | None = None,
        yaw_deg: float | None = None,
    ) -> NavigationEstimate:
        pose = self.estimate.pose
        can_move = (
            pose.x_m is not None and pose.y_m is not None
            and velocity_east_m_s is not None and velocity_north_m_s is not None
        )
        if can_move and dt_s >= 0:
            pose.x_m += float(velocity_east_m_s) * float(dt_s)
            pose.y_m += float(velocity_north_m_s) * float(dt_s)
            if pose.z_m is not None and heave_m_s is not None:
                pose.z_m += float(heave_m_s) * float(dt_s)
            pose.position_kind = PositionKind.UNDERWATER_ESTIMATE if self.underwater else PositionKind.GNSS_SURFACE_FIX
        if yaw_deg is not None:
            pose.yaw_deg = float(yaw_deg) % 360.0
        pose.timestamp_s += float(dt_s)
        if self.uncertainty_growth_m_per_s is not None:
            base = self.estimate.horizontal_uncertainty_m or 0.0
            self.estimate.horizontal_uncertainty_m = base + float(self.uncertainty_growth_m_per_s) * float(dt_s)
        self.estimate.source = LocalizationSource.IMU_DEAD_RECKONING
        return self.estimate

    def update(self, observation: NavObservation) -> NavigationEstimate:
        """Fuse one configured observation with inverse-variance weighting."""

        ok, reason = self._source_allowed(observation.source)
        if not ok:
            self.estimate.rejected_sources = tuple(sorted(set((*self.estimate.rejected_sources, reason))))
            return self.estimate

        pose = self.estimate.pose
        obs_unc = observation.uncertainty_m
        cur_unc = self.estimate.horizontal_uncertainty_m
        has_position = any(v is not None for v in (observation.x_m, observation.y_m, observation.depth_m))

        if has_position:
            if obs_unc is not None and obs_unc <= 0:
                self.estimate.rejected_sources = tuple(sorted(set((*self.estimate.rejected_sources, "non-positive uncertainty"))))
                return self.estimate
            if cur_unc is None or pose.position_kind is PositionKind.NONE:
                pose.x_m = observation.x_m
                pose.y_m = observation.y_m
                pose.z_m = observation.depth_m if observation.depth_m is not None else pose.z_m
                new_unc = obs_unc
            elif obs_unc is None:
                # Absolute fix without uncertainty overrides DR estimate.
                pose.x_m = observation.x_m
                pose.y_m = observation.y_m
                pose.z_m = observation.depth_m if observation.depth_m is not None else pose.z_m
                new_unc = None
            else:
                w_obs = 1.0 / (obs_unc ** 2)
                w_cur = 1.0 / (max(cur_unc, 1e-9) ** 2)
                total = w_obs + w_cur
                if observation.x_m is not None and pose.x_m is not None:
                    pose.x_m = (w_obs * observation.x_m + w_cur * pose.x_m) / total
                if observation.y_m is not None and pose.y_m is not None:
                    pose.y_m = (w_obs * observation.y_m + w_cur * pose.y_m) / total
                if observation.depth_m is not None:
                    pose.z_m = observation.depth_m
                new_unc = 1.0 / math.sqrt(total)
            self.estimate.horizontal_uncertainty_m = new_unc
            pose.position_kind = {
                LocalizationSource.GNSS_SURFACE: PositionKind.GNSS_SURFACE_FIX,
                LocalizationSource.ACOUSTIC_SBL_USBL: PositionKind.ACOUSTIC_FIX,
            }.get(observation.source, PositionKind.UNDERWATER_ESTIMATE if self.underwater else PositionKind.GNSS_SURFACE_FIX)
        if observation.heading_deg is not None:
            pose.yaw_deg = float(observation.heading_deg) % 360.0
        pose.timestamp_s = max(pose.timestamp_s, float(observation.timestamp_s))
        self._observations.append(observation)
        self.estimate.source = (
            LocalizationSource.FUSED
            if len({o.source for o in self._observations}) > 1
            else observation.source
        )
        self.estimate.contributing_sources = tuple(sorted({o.source.value for o in self._observations}))
        self.estimate.sensor_health = (
            self.sensor_bus.status_map() if self.sensor_bus is not None else {}
        )
        return self.estimate


class GeofencePolicy:
    """Configured mission boundary; unset geofence returns UNKNOWN (not safe)."""

    def __init__(self, geofence: dict[str, Any] | None = None) -> None:
        self.geofence = dict(geofence or {})

    @property
    def configured(self) -> bool:
        return bool(self.geofence)

    def evaluate(self, x_m: float | None, y_m: float | None) -> bool | None:
        if not self.configured or x_m is None or y_m is None:
            return None
        if "center" in self.geofence and "radius_m" in self.geofence:
            cx, cy = self.geofence["center"]
            return math.hypot(float(x_m) - float(cx), float(y_m) - float(cy)) <= float(self.geofence["radius_m"])
        if all(k in self.geofence for k in ("min_x", "max_x", "min_y", "max_y")):
            return (
                float(self.geofence["min_x"]) <= float(x_m) <= float(self.geofence["max_x"])
                and float(self.geofence["min_y"]) <= float(y_m) <= float(self.geofence["max_y"])
            )
        return None

    def to_dict(self) -> dict[str, Any]:
        return {"simulated": True, "configured": self.configured, "geofence": dict(self.geofence)}


class WaypointController:
    """Deterministic waypoint guidance with cross-track error and arrival logic."""

    def __init__(self, *, tolerance_m: float | None = None, commanded_speed_m_s: float | None = None) -> None:
        if tolerance_m is not None and tolerance_m < 0:
            raise ValueError("tolerance_m must be >= 0 or None")
        if commanded_speed_m_s is not None and commanded_speed_m_s < 0:
            raise ValueError("commanded_speed_m_s must be >= 0 or None")
        self.tolerance_m = tolerance_m
        self.commanded_speed_m_s = commanded_speed_m_s
        self.waypoints: list[tuple[float, float]] = []
        self.index = 0

    def set_route(self, waypoints: list[tuple[float, float]]) -> None:
        self.waypoints = [(float(x), float(y)) for x, y in waypoints]
        self.index = 0

    @property
    def current(self) -> tuple[float, float] | None:
        return self.waypoints[self.index] if self.index < len(self.waypoints) else None

    @property
    def complete(self) -> bool:
        return bool(self.waypoints) and self.index >= len(self.waypoints)

    def guide(self, x_m: float | None, y_m: float | None, dt_s: float) -> dict[str, Any]:
        target = self.current
        if target is None or x_m is None or y_m is None:
            return {"arrived": False, "complete": self.complete,
                    "desired_heading_deg": None, "cross_track_error_m": None,
                    "speed_m_s": None, "reason": "position or waypoint UNKNOWN"}
        dx = float(target[0]) - float(x_m)
        dy = float(target[1]) - float(y_m)
        distance = math.hypot(dx, dy)
        tolerance = 0.0 if self.tolerance_m is None else float(self.tolerance_m)
        if distance <= tolerance:
            self.index += 1
            return {"arrived": True, "complete": self.complete,
                    "desired_heading_deg": None, "cross_track_error_m": distance,
                    "speed_m_s": None, "reason": "waypoint reached"}
        desired_heading = (math.degrees(math.atan2(dy, dx)) % 360.0)
        speed = self.commanded_speed_m_s
        if speed is None and dt_s > 0:
            speed = distance / float(dt_s)
        return {"arrived": False, "complete": False,
                "desired_heading_deg": desired_heading,
                "cross_track_error_m": distance,
                "speed_m_s": speed,
                "reason": "guidance computed (SIMULATED)"}


CAPABILITY_MATURITY: dict[str, AlgorithmMaturity] = {
    "navigation_state_estimation": AlgorithmMaturity.IMPLEMENTED_ALGORITHM,
    "inverse_variance_fusion": AlgorithmMaturity.IMPLEMENTED_ALGORITHM,
    "waypoint_guidance": AlgorithmMaturity.IMPLEMENTED_ALGORITHM,
    "geofence_evaluation": AlgorithmMaturity.IMPLEMENTED_ALGORITHM,
    "surface_gnss_driver": AlgorithmMaturity.DRIVER_INTERFACE_ONLY,
    "imu_driver": AlgorithmMaturity.DRIVER_INTERFACE_ONLY,
    "dvl_driver": AlgorithmMaturity.DRIVER_INTERFACE_ONLY,
    "acoustic_positioning_driver": AlgorithmMaturity.DRIVER_INTERFACE_ONLY,
    "sonar_driver": AlgorithmMaturity.DRIVER_INTERFACE_ONLY,
    "underwater_dynamics": AlgorithmMaturity.SIMULATION_ONLY,
    "hydrodynamic_model": AlgorithmMaturity.SIMULATION_ONLY,
}

__all__ = [
    "AlgorithmMaturity",
    "CAPABILITY_MATURITY",
    "GeofencePolicy",
    "LocalizationSource",
    "NavObservation",
    "NavigationEstimate",
    "NavigationStateEstimator",
    "UNDERWATER_GNSS_FORBIDDEN",
    "WaypointController",
]
