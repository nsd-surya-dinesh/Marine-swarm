"""Marine navigation and localization interfaces.

Surface navigation uses GNSS position and heading when actually available and
enters a safe degraded state on GNSS loss.  Underwater navigation **never**
uses GNSS: it relies on IMU dead reckoning, DVL velocity updates, acoustic
positioning (SBL/USBL abstraction) and an explicit uncertainty estimate.  All
dynamics here are explicitly simulated and configuration-driven.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol, runtime_checkable

from .types import PositionKind

UNDERWATER_GNSS_FORBIDDEN = (
    "GNSS is not an available underwater positioning method; "
    "underwater navigation uses dead reckoning, DVL and acoustic updates only."
)


@dataclass
class MarinePose6DOF:
    """Six-degree-of-freedom software state representation.

    ``x``/``y`` are horizontal coordinates in a configured local frame;
    ``z`` is depth in metres (positive downward) for underwater vehicles or
    vertical offset for surface vehicles.  Every field defaults to ``None``
    (UNKNOWN) so unavailable measurements are never fabricated.
    """

    x_m: float | None = None
    y_m: float | None = None
    z_m: float | None = None
    roll_deg: float | None = None
    pitch_deg: float | None = None
    yaw_deg: float | None = None
    position_kind: PositionKind = PositionKind.NONE
    uncertainty_m: float | None = None
    timestamp_s: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "x_m": self.x_m,
            "y_m": self.y_m,
            "z_m": self.z_m,
            "roll_deg": self.roll_deg,
            "pitch_deg": self.pitch_deg,
            "yaw_deg": self.yaw_deg,
            "position_kind": self.position_kind.value,
            "uncertainty_m": self.uncertainty_m,
            "timestamp_s": self.timestamp_s,
            "gnss_underwater_used": False,
        }


class SurfaceNavState(str, Enum):
    IDLE = "IDLE"
    WAYPOINT = "WAYPOINT"
    RETURN_TO_HOME = "RETURN_TO_HOME"
    SAFE_DEGRADED = "SAFE_DEGRADED"
    HOLD = "HOLD"


@runtime_checkable
class ObstacleDetectionInterface(Protocol):
    """Abstraction for obstacle detection; no radar/camera hardware assumed."""

    def detect(self, now_s: float) -> tuple[dict[str, Any], ...]: ...


@runtime_checkable
class AISInterface(Protocol):
    """AIS target-report integration abstraction (no receiver assumed)."""

    def targets(self, now_s: float) -> tuple[dict[str, Any], ...]: ...


@runtime_checkable
class RadarInterface(Protocol):
    """Radar contact integration abstraction (no radar hardware assumed)."""

    def contacts(self, now_s: float) -> tuple[dict[str, Any], ...]: ...


class SimulatedObstacleSource:
    """Configurable simulated obstacle/contact source; empty by default."""

    def __init__(self, contacts: tuple[dict[str, Any], ...] = ()) -> None:
        self._contacts = contacts

    def detect(self, now_s: float) -> tuple[dict[str, Any], ...]:
        return self._contacts

    def contacts(self, now_s: float) -> tuple[dict[str, Any], ...]:
        return self._contacts

    def targets(self, now_s: float) -> tuple[dict[str, Any], ...]:
        return self._contacts


class SurfaceNavigator:
    """Waypoint, route, geofence, RTH and safe-degraded surface navigation."""

    def __init__(
        self,
        *,
        home_position: tuple[float, float] | None = None,
        geofence: dict[str, Any] | None = None,
        waypoint_tolerance_m: float | None = None,
        obstacle_source: ObstacleDetectionInterface | None = None,
        ais_source: AISInterface | None = None,
        radar_source: RadarInterface | None = None,
    ) -> None:
        self.home = home_position
        self.geofence = dict(geofence or {})
        self.waypoint_tolerance_m = waypoint_tolerance_m
        self.obstacle_source = obstacle_source
        self.ais_source = ais_source
        self.radar_source = radar_source
        self.waypoints: list[tuple[float, float]] = []
        self._index = 0
        self._state = SurfaceNavState.IDLE
        self._gnss_available = False
        self._obstacle_event: dict[str, Any] | None = None
        self._detail = ""

    @property
    def state(self) -> SurfaceNavState:
        return self._state

    @property
    def current_waypoint(self) -> tuple[float, float] | None:
        if self._index < len(self.waypoints):
            return self.waypoints[self._index]
        return None

    @property
    def rth_target(self) -> tuple[float, float] | None:
        return self.home

    @property
    def route_complete(self) -> bool:
        return bool(self.waypoints) and self._index >= len(self.waypoints)

    def set_route(self, waypoints: list[tuple[float, float]]) -> None:
        cleaned = []
        for x, y in waypoints:
            if not (math.isfinite(float(x)) and math.isfinite(float(y))):
                raise ValueError("waypoint coordinates must be finite")
            cleaned.append((float(x), float(y)))
        self.waypoints = cleaned
        self._index = 0
        self._state = SurfaceNavState.WAYPOINT if cleaned else SurfaceNavState.IDLE
        self._detail = "route configured" if cleaned else "empty route"

    def set_gnss_available(self, available: bool) -> None:
        """GNSS availability; loss triggers safe degraded operating state."""

        self._gnss_available = bool(available)
        if not self._gnss_available and self._state is not SurfaceNavState.RETURN_TO_HOME:
            self._state = SurfaceNavState.SAFE_DEGRADED
            self._detail = "GNSS unavailable; safe degraded state (no waypoint advancement)"

    def trigger_rth(self) -> bool:
        if self.home is None:
            self._detail = "RTH unavailable: home position UNKNOWN"
            return False
        self._state = SurfaceNavState.RETURN_TO_HOME
        self._detail = "return-to-home active"
        return True

    def inside_geofence(self, x: float | None, y: float | None) -> bool | None:
        """Evaluate configured geofence; ``None`` means UNKNOWN (not configured)."""

        if x is None or y is None or not self.geofence:
            return None
        if "radius_m" in self.geofence and "center" in self.geofence:
            cx, cy = self.geofence["center"]
            radius = float(self.geofence["radius_m"])
            return math.hypot(float(x) - float(cx), float(y) - float(cy)) <= radius
        if "min_x" in self.geofence and "max_x" in self.geofence and "min_y" in self.geofence and "max_y" in self.geofence:
            return (
                float(self.geofence["min_x"]) <= float(x) <= float(self.geofence["max_x"])
                and float(self.geofence["min_y"]) <= float(y) <= float(self.geofence["max_y"])
            )
        return None

    def check_obstacles(self, now_s: float) -> tuple[dict[str, Any], ...]:
        contacts: list[dict[str, Any]] = []
        for source, label in (
            (self.obstacle_source, "obstacle"),
            (self.ais_source, "ais"),
            (self.radar_source, "radar"),
        ):
            if source is None:
                continue
            items = source.detect(now_s) if label == "obstacle" else (
                source.targets(now_s) if label == "ais" else source.contacts(now_s)
            )
            for item in items:
                contacts.append({"source": label, **dict(item)})
        self._obstacle_event = contacts[0] if contacts else None
        return tuple(contacts)

    def step(
        self,
        pose: MarinePose6DOF,
        dt_s: float,
        *,
        disturbance: dict[str, float | None] | None = None,
    ) -> dict[str, Any]:
        """Advance one simulated navigation step.

        Returns desired velocity, state, geofence status and obstacle events.
        GNSS loss or a geofence breach forces a safe degraded state; waypoint
        index never advances without a valid position fix.
        """

        dist = disturbance or {}
        obstacle_contacts = self.check_obstacles(pose.timestamp_s)
        inside = self.inside_geofence(pose.x_m, pose.y_m)
        if not self._gnss_available or pose.position_kind is not PositionKind.GNSS_SURFACE_FIX:
            self._state = SurfaceNavState.SAFE_DEGRADED
            self._detail = "no valid GNSS surface fix; safe degraded state"
        elif inside is False:
            self._state = SurfaceNavState.SAFE_DEGRADED
            self._detail = "geofence breach; safe degraded state"
        elif obstacle_contacts:
            self._state = SurfaceNavState.HOLD
            self._detail = "obstacle/contact detected; holding"
        elif self._state in (SurfaceNavState.SAFE_DEGRADED, SurfaceNavState.HOLD):
            self._state = SurfaceNavState.WAYPOINT if self.waypoints else SurfaceNavState.IDLE
            self._detail = "navigation resumed"

        target = self.rth_target if self._state is SurfaceNavState.RETURN_TO_HOME else self.current_waypoint
        desired = {"east_m_s": None, "north_m_s": None}
        reached = False
        if (
            self._state not in (SurfaceNavState.SAFE_DEGRADED, SurfaceNavState.HOLD)
            and target is not None
            and pose.x_m is not None
            and pose.y_m is not None
        ):
            dx = float(target[0]) - float(pose.x_m)
            dy = float(target[1]) - float(pose.y_m)
            distance = math.hypot(dx, dy)
            tolerance = 0.0 if self.waypoint_tolerance_m is None else float(self.waypoint_tolerance_m)
            if distance <= tolerance:
                reached = True
            elif dt_s > 0 and distance > 0:
                step = min(distance, distance / float(dt_s) * float(dt_s))
                desired = {"east_m_s": dx / distance * (step / float(dt_s)),
                           "north_m_s": dy / distance * (step / float(dt_s))}
                # Closed-loop simulated motion toward the active waypoint.
                pose.x_m += desired["east_m_s"] * float(dt_s)
                pose.y_m += desired["north_m_s"] * float(dt_s)
                remaining = math.hypot(float(target[0]) - float(pose.x_m),
                                       float(target[1]) - float(pose.y_m))
                reached = remaining <= tolerance
            if reached:
                if self._state is SurfaceNavState.RETURN_TO_HOME:
                    self._state = SurfaceNavState.IDLE
                    self._detail = "RTH complete"
                elif self._index < len(self.waypoints):
                    self._index += 1
                    self._detail = "waypoint reached"

        # Apply configured disturbance to the simulated state estimate.
        east = dist.get("current_east_m_s")
        north = dist.get("current_north_m_s")
        vertical = dist.get("wave_vertical_m")
        if pose.x_m is not None and east is not None:
            pose.x_m += float(east) * float(dt_s)
        if pose.y_m is not None and north is not None:
            pose.y_m += float(north) * float(dt_s)
        if vertical is not None:
            pose.z_m = float(vertical)
        pose.timestamp_s += float(dt_s)

        return {
            "simulated": True,
            "state": self._state.value,
            "detail": self._detail,
            "desired_velocity": desired,
            "inside_geofence": inside,
            "obstacle_contacts": [dict(c) for c in obstacle_contacts],
            "position_kind": pose.position_kind.value,
        }

    def diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "state": self._state.value,
            "detail": self._detail,
            "waypoint_index": self._index,
            "waypoint_count": len(self.waypoints),
            "home_configured": self.home is not None,
            "geofence_configured": bool(self.geofence),
            "gnss_available": self._gnss_available,
            "ais_interface_configured": self.ais_source is not None,
            "radar_interface_configured": self.radar_source is not None,
            "obstacle_interface_configured": self.obstacle_source is not None,
        }


class UnderwaterNavigator:
    """Underwater dead reckoning, sensor fusion and uncertainty estimation.

    Underwater GNSS is explicitly forbidden here.  Configured ``uncertainty_growth_m_per_s``
    models dead-reckoning drift; DVL and acoustic updates reduce uncertainty
    using caller-supplied uncertainty values.
    """

    def __init__(
        self,
        *,
        configured_depth_limit_m: float | None = None,
        initial_pose: MarinePose6DOF | None = None,
        uncertainty_growth_m_per_s: float | None = None,
        acoustic_delay_s: float | None = None,
    ) -> None:
        if configured_depth_limit_m is not None and configured_depth_limit_m <= 0:
            raise ValueError("configured_depth_limit_m must be > 0 or None")
        if uncertainty_growth_m_per_s is not None and uncertainty_growth_m_per_s < 0:
            raise ValueError("uncertainty_growth_m_per_s must be >= 0 or None")
        self.configured_depth_limit_m = configured_depth_limit_m
        self.pose = initial_pose or MarinePose6DOF(position_kind=PositionKind.UNDERWATER_ESTIMATE)
        self.uncertainty_growth_m_per_s = uncertainty_growth_m_per_s
        self.acoustic_delay_s = acoustic_delay_s
        self._dvl_updates = 0
        self._acoustic_updates = 0
        self._depth_limit_breaches = 0
        self._last_fusion_source = "NONE"
        self._pending_acoustic: list[tuple[float, tuple[float, float, float], float | None]] = []

    @property
    def underwater_gnss_used(self) -> bool:
        return False

    @property
    def depth_limit_breached(self) -> bool:
        return (
            self.configured_depth_limit_m is not None
            and self.pose.z_m is not None
            and float(self.pose.z_m) > float(self.configured_depth_limit_m)
        )

    def clamp_depth_command(self, depth_m: float) -> float | None:
        """Return an allowed commanded depth, or ``None`` when UNKNOWN."""

        if not math.isfinite(float(depth_m)):
            return None
        if self.configured_depth_limit_m is None:
            return float(depth_m)
        return min(float(depth_m), float(self.configured_depth_limit_m))

    def dead_reckoning_step(
        self,
        dt_s: float,
        *,
        velocity_east_m_s: float | None = None,
        velocity_north_m_s: float | None = None,
        heave_m_s: float | None = None,
        yaw_deg: float | None = None,
    ) -> MarinePose6DOF:
        """Integrate configured velocities and grow uncertainty; never uses GNSS."""

        dt = float(dt_s)
        if dt < 0:
            raise ValueError("dt_s must be >= 0")
        if velocity_east_m_s is None and velocity_north_m_s is None and heave_m_s is None:
            # No velocity measurement -> position estimate cannot be advanced.
            self.pose.timestamp_s += dt
            if self.uncertainty_growth_m_per_s is not None:
                base = self.pose.uncertainty_m or 0.0
                self.pose.uncertainty_m = base + self.uncertainty_growth_m_per_s * dt
            return self.pose
        if self.pose.x_m is not None and velocity_east_m_s is not None:
            self.pose.x_m += float(velocity_east_m_s) * dt
        if self.pose.y_m is not None and velocity_north_m_s is not None:
            self.pose.y_m += float(velocity_north_m_s) * dt
        if self.pose.z_m is not None and heave_m_s is not None:
            self.pose.z_m += float(heave_m_s) * dt
        if yaw_deg is not None:
            self.pose.yaw_deg = float(yaw_deg) % 360.0
        self.pose.position_kind = PositionKind.UNDERWATER_ESTIMATE
        self.pose.timestamp_s += dt
        if self.uncertainty_growth_m_per_s is not None:
            base = self.pose.uncertainty_m or 0.0
            self.pose.uncertainty_m = base + self.uncertainty_growth_m_per_s * dt
        if self.depth_limit_breached:
            self._depth_limit_breaches += 1
        return self.pose

    def fuse_dvl(
        self,
        velocity_east_m_s: float | None,
        velocity_north_m_s: float | None,
        *,
        uncertainty_m: float | None = None,
        dt_s: float = 0.0,
    ) -> MarinePose6DOF:
        """Integrate a DVL velocity observation when available."""

        if velocity_east_m_s is None or velocity_north_m_s is None:
            self._last_fusion_source = "DVL_UNAVAILABLE"
            return self.pose
        self.dead_reckoning_step(
            dt_s,
            velocity_east_m_s=velocity_east_m_s,
            velocity_north_m_s=velocity_north_m_s,
        )
        if uncertainty_m is not None:
            self.pose.uncertainty_m = max(0.0, float(uncertainty_m))
        self._dvl_updates += 1
        self._last_fusion_source = "DVL"
        return self.pose

    def request_acoustic_fix(
        self,
        position: tuple[float, float, float],
        *,
        uncertainty_m: float | None = None,
        now_s: float | None = None,
    ) -> None:
        """Queue an SBL/USBL acoustic fix with explicit latency."""

        delay = self.acoustic_delay_s
        arrival = (self.pose.timestamp_s if now_s is None else float(now_s)) + (0.0 if delay is None else float(delay))
        self._pending_acoustic.append((arrival, tuple(float(v) for v in position), uncertainty_m))

    def apply_due_acoustic_fixes(self, now_s: float | None = None) -> int:
        """Apply queued acoustic fixes whose simulated latency has elapsed."""

        now = self.pose.timestamp_s if now_s is None else float(now_s)
        due = [entry for entry in self._pending_acoustic if entry[0] <= now]
        self._pending_acoustic = [entry for entry in self._pending_acoustic if entry[0] > now]
        for _, (x, y, z), uncertainty in due:
            self.pose.x_m = x
            self.pose.y_m = y
            self.pose.z_m = z
            self.pose.position_kind = PositionKind.ACOUSTIC_FIX
            if uncertainty is not None:
                self.pose.uncertainty_m = max(0.0, float(uncertainty))
            self._acoustic_updates += 1
            self._last_fusion_source = "ACOUSTIC_SBL_USBL"
        return len(due)

    def diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "underwater_gnss_used": False,
            "configured_depth_limit_m": self.configured_depth_limit_m,
            "depth_limit_breached": self.depth_limit_breached,
            "depth_limit_breach_count": self._depth_limit_breaches,
            "position_kind": self.pose.position_kind.value,
            "uncertainty_m": self.pose.uncertainty_m,
            "uncertainty_growth_configured": self.uncertainty_growth_m_per_s is not None,
            "dvl_updates": self._dvl_updates,
            "acoustic_updates": self._acoustic_updates,
            "last_fusion_source": self._last_fusion_source,
            "pending_acoustic_fixes": len(self._pending_acoustic),
            "notice": UNDERWATER_GNSS_FORBIDDEN,
        }


__all__ = [
    "UNDERWATER_GNSS_FORBIDDEN",
    "AISInterface",
    "MarinePose6DOF",
    "ObstacleDetectionInterface",
    "RadarInterface",
    "SimulatedObstacleSource",
    "SurfaceNavState",
    "SurfaceNavigator",
    "UnderwaterNavigator",
]
