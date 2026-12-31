"""Configurable marine environment and disturbance simulation.

Every physical parameter defaults to ``None`` (explicitly ``UNKNOWN``).  No
validated operating limit, water density, pressure rating, wave height, current
speed or sensor noise figure is hard-coded.  Simulation scenarios may supply
values; results remain labelled ``SIMULATED`` and are never physical
qualification data.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

UNKNOWN = "UNKNOWN"


@dataclass
class WaterEnvironment:
    """Configurable water/environment parameters; ``None`` means UNKNOWN."""

    water_temperature_c: float | None = None
    surface_pressure_pa: float | None = None
    depth_m: float | None = None
    salinity_psu: float | None = None
    density_kg_m3: float | None = None
    current_east_m_s: float | None = None
    current_north_m_s: float | None = None
    wave_height_m: float | None = None
    wave_period_s: float | None = None
    wave_direction_deg: float | None = None
    visibility_m: float | None = None
    sensor_noise_std: dict[str, float] | None = None
    comm_attenuation_db_per_m: float | None = None
    navigation_uncertainty_m: float | None = None

    def __post_init__(self) -> None:
        if self.depth_m is not None and self.depth_m < 0:
            raise ValueError("depth_m must be >= 0 or None")
        if self.wave_height_m is not None and self.wave_height_m < 0:
            raise ValueError("wave_height_m must be >= 0 or None")
        if self.wave_period_s is not None and self.wave_period_s <= 0:
            raise ValueError("wave_period_s must be > 0 or None")
        if self.visibility_m is not None and self.visibility_m < 0:
            raise ValueError("visibility_m must be >= 0 or None")
        if self.sensor_noise_std is not None:
            for key, value in self.sensor_noise_std.items():
                if not math.isfinite(float(value)) or float(value) < 0:
                    raise ValueError(f"sensor_noise_std[{key!r}] must be finite and >= 0")
        if self.comm_attenuation_db_per_m is not None and self.comm_attenuation_db_per_m < 0:
            raise ValueError("comm_attenuation_db_per_m must be >= 0 or None")
        if self.navigation_uncertainty_m is not None and self.navigation_uncertainty_m < 0:
            raise ValueError("navigation_uncertainty_m must be >= 0 or None")

    def unknown_fields(self) -> tuple[str, ...]:
        """Return every parameter whose value is not configured."""

        return tuple(
            name
            for name, value in asdict(self).items()
            if value is None or value == {}
        )

    def pressure_at_depth_pa(self, depth_m: float | None = None) -> float | None:
        """Hydrostatic pressure from configured density/surface pressure, or UNKNOWN.

        Uses ``p = p_surface + rho * g * depth`` with standard gravity 9.80665
        m/s^2 only when every required input is configured.  No depth rating is
        implied.
        """

        d = self.depth_m if depth_m is None else depth_m
        if d is None or self.density_kg_m3 is None or self.surface_pressure_pa is None:
            return None
        return float(self.surface_pressure_pa) + float(self.density_kg_m3) * 9.80665 * float(d)

    def disturbance_at(self, t_s: float) -> dict[str, float | None]:
        """Deterministic simulated current/wave disturbance at time ``t_s``.

        Returns ``None`` for any disturbance component without configured
        parameters.  A simple sinusoidal wave surrogate is used when wave
        height/period are configured; it is explicitly a simulation surrogate,
        not a validated seakeeping model.
        """

        east: float | None = self.current_east_m_s
        north: float | None = self.current_north_m_s
        wave_vertical: float | None = None
        if self.wave_height_m is not None and self.wave_period_s is not None:
            omega = 2.0 * math.pi / float(self.wave_period_s)
            wave_vertical = 0.5 * float(self.wave_height_m) * math.sin(omega * float(t_s))
        return {
            "current_east_m_s": None if east is None else float(east),
            "current_north_m_s": None if north is None else float(north),
            "wave_vertical_m": wave_vertical,
        }

    def noise_std(self, sensor: str) -> float | None:
        """Configured Gaussian noise standard deviation for one sensor, else None."""

        if not self.sensor_noise_std:
            return None
        value = self.sensor_noise_std.get(str(sensor))
        return None if value is None else float(value)

    def to_dict(self) -> dict[str, Any]:
        """JSON-friendly view with explicit UNKNOWN markers for unset values."""

        data = asdict(self)
        return {
            key: (UNKNOWN if value is None or value == {} else value)
            for key, value in data.items()
        }


def environment_from_config(config: dict[str, Any] | None) -> WaterEnvironment:
    """Build a strictly validated :class:`WaterEnvironment` from a mapping."""

    if not config:
        return WaterEnvironment()
    known = set(WaterEnvironment.__dataclass_fields__)
    unexpected = sorted(set(config) - known)
    if unexpected:
        raise ValueError(f"unknown environment parameters: {', '.join(unexpected)}")
    return WaterEnvironment(**config)


__all__ = ["UNKNOWN", "WaterEnvironment", "environment_from_config"]
