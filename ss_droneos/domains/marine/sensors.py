"""Marine sensor abstraction, plausibility checking and fault isolation.

Interfaces are defined for GNSS, IMU, compass, pressure/depth, DVL, sonar,
camera, temperature, leak detection, battery monitoring and acoustic
positioning (plus AIS/radar integration abstractions for USV).  No hardware
driver is included.  Simulated providers produce deterministic values from
explicitly configured inputs only; an unconfigured or failed sensor returns
``None`` rather than a fabricated measurement.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from .environment import WaterEnvironment
from .types import SensorKind


@dataclass(frozen=True)
class SensorSample:
    """One typed sensor reading; ``value=None`` means explicitly unavailable."""

    kind: SensorKind
    value: Any = None
    timestamp_s: float = 0.0
    status: str = "UNKNOWN"  # OK / UNAVAILABLE / IMPLAUSIBLE / ISOLATED
    source: str = "SIMULATED"
    detail: str = ""

    @property
    def available(self) -> bool:
        return self.status == "OK" and self.value is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "value": self.value,
            "timestamp_s": self.timestamp_s,
            "status": self.status,
            "source": self.source,
            "detail": self.detail,
        }


@runtime_checkable
class MarineSensor(Protocol):
    kind: SensorKind

    def read(self, now_s: float) -> SensorSample: ...

    def status(self) -> str: ...


def _finite(value: Any) -> bool:
    if isinstance(value, bool) or value is None:
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


@dataclass
class SensorPlausibilityRules:
    """Configurable plausibility bounds; ``None`` disables that bound."""

    min_depth_m: float | None = 0.0
    max_depth_m: float | None = None
    min_battery_pct: float | None = 0.0
    max_battery_pct: float | None = 100.0
    min_temperature_c: float | None = None
    max_temperature_c: float | None = None
    max_step_per_s: dict[str, float] = field(default_factory=dict)

    def check(self, kind: SensorKind, value: Any, prev: Any = None, dt_s: float = 0.0) -> str:
        """Return ``""`` when plausible, otherwise a reason string."""

        if kind in (
            SensorKind.GNSS,
            SensorKind.IMU,
            SensorKind.COMPASS,
            SensorKind.PRESSURE_DEPTH,
            SensorKind.DVL,
            SensorKind.SONAR,
            SensorKind.TEMPERATURE,
            SensorKind.BATTERY,
            SensorKind.ACOUSTIC_POSITIONING,
            SensorKind.AIS,
            SensorKind.RADAR,
        ):
            if not _finite(value):
                return "non-finite numeric reading"
        if kind is SensorKind.PRESSURE_DEPTH and value is not None:
            depth = float(value)
            if self.min_depth_m is not None and depth < self.min_depth_m:
                return f"depth below configured minimum ({self.min_depth_m})"
            if self.max_depth_m is not None and depth > self.max_depth_m:
                return f"depth above configured maximum ({self.max_depth_m})"
        if kind is SensorKind.BATTERY and value is not None:
            pct = float(value)
            if self.min_battery_pct is not None and pct < self.min_battery_pct:
                return "battery below configured minimum"
            if self.max_battery_pct is not None and pct > self.max_battery_pct:
                return "battery above configured maximum"
        if kind is SensorKind.TEMPERATURE and value is not None:
            temp = float(value)
            if self.min_temperature_c is not None and temp < self.min_temperature_c:
                return "temperature below configured minimum"
            if self.max_temperature_c is not None and temp > self.max_temperature_c:
                return "temperature above configured maximum"
        if kind is SensorKind.COMPASS and value is not None:
            heading = float(value) % 360.0
            if not (0.0 <= heading < 360.0):
                return "heading outside [0, 360)"
        if prev is not None and value is not None and dt_s > 0:
            limit = self.max_step_per_s.get(kind.value)
            if limit is not None and _finite(prev) and _finite(value):
                if abs(float(value) - float(prev)) > float(limit) * dt_s:
                    return f"rate of change exceeds configured {limit}/s"
        return ""


class SensorBus:
    """Registry, plausibility gate and fault isolation for marine sensors.

    A sensor that produces ``status="UNAVAILABLE"`` or an implausible value
    never contaminates the last known good reading; after
    ``isolation_threshold`` consecutive implausible readings it is isolated
    (``status="ISOLATED"``) until explicitly :meth:`reset`.
    """

    def __init__(
        self,
        *,
        rules: SensorPlausibilityRules | None = None,
        isolation_threshold: int = 2,
        environment: WaterEnvironment | None = None,
        seed: int = 0,
    ) -> None:
        self.rules = rules or SensorPlausibilityRules()
        self.isolation_threshold = max(1, int(isolation_threshold))
        self.environment = environment or WaterEnvironment()
        self._rng = random.Random(seed)
        self._sensors: dict[SensorKind, MarineSensor] = {}
        self._last_good: dict[SensorKind, tuple[float, Any]] = {}
        self._consecutive_bad: dict[SensorKind, int] = {}
        self._isolated: set[SensorKind] = set()
        self._latest: dict[SensorKind, SensorSample] = {}

    def register(self, sensor: MarineSensor) -> None:
        self._sensors[SensorKind(sensor.kind)] = sensor

    def unregister(self, kind: SensorKind) -> bool:
        self._isolated.discard(kind)
        self._consecutive_bad.pop(kind, None)
        self._latest.pop(kind, None)
        return self._sensors.pop(SensorKind(kind), None) is not None

    def kinds(self) -> tuple[SensorKind, ...]:
        return tuple(sorted(self._sensors, key=lambda k: k.value))

    def isolated(self) -> tuple[SensorKind, ...]:
        return tuple(sorted(self._isolated, key=lambda k: k.value))

    def isolation_active(self, kind: SensorKind) -> bool:
        return kind in self._isolated

    def reset(self, kind: SensorKind | None = None) -> None:
        targets = (kind,) if kind is not None else tuple(self._sensors)
        for item in targets:
            self._isolated.discard(item)
            self._consecutive_bad.pop(item, None)

    def sample(self, kind: SensorKind, now_s: float) -> SensorSample:
        """Read one sensor through the plausibility and isolation gate."""

        sensor = self._sensors.get(kind)
        if sensor is None:
            result = SensorSample(kind=kind, status="UNAVAILABLE", timestamp_s=now_s,
                                  detail="no sensor registered")
            self._latest[kind] = result
            return result
        if kind in self._isolated:
            result = SensorSample(kind=kind, status="ISOLATED", timestamp_s=now_s,
                                  detail="sensor isolated after repeated implausible readings")
            self._latest[kind] = result
            return result

        raw = sensor.read(now_s)
        if raw.status == "UNAVAILABLE" or raw.value is None:
            self._consecutive_bad[kind] = 0
            result = SensorSample(
                kind=kind, value=None, timestamp_s=now_s, status="UNAVAILABLE",
                source=raw.source, detail=raw.detail or "provider returned no measurement",
            )
            self._latest[kind] = result
            return result

        previous = self._last_good.get(kind)
        dt_s = now_s - previous[0] if previous is not None else 0.0
        reason = self.rules.check(kind, raw.value, previous[1] if previous else None, dt_s)
        if reason:
            count = self._consecutive_bad.get(kind, 0) + 1
            self._consecutive_bad[kind] = count
            if count >= self.isolation_threshold:
                self._isolated.add(kind)
                status = "ISOLATED"
            else:
                status = "IMPLAUSIBLE"
            result = SensorSample(
                kind=kind, value=None, timestamp_s=now_s, status=status,
                source=raw.source, detail=reason,
            )
            self._latest[kind] = result
            return result

        self._consecutive_bad[kind] = 0
        self._last_good[kind] = (now_s, raw.value)
        result = SensorSample(
            kind=kind, value=raw.value, timestamp_s=now_s, status="OK",
            source=raw.source, detail=raw.detail,
        )
        self._latest[kind] = result
        return result

    def sample_all(self, now_s: float) -> dict[SensorKind, SensorSample]:
        return {kind: self.sample(kind, now_s) for kind in self.kinds()}

    def latest(self, kind: SensorKind) -> SensorSample:
        return self._latest.get(kind, SensorSample(kind=kind, status="UNAVAILABLE"))

    def value(self, kind: SensorKind) -> Any:
        sample = self.latest(kind)
        return sample.value if sample.available else None

    def status_map(self) -> dict[str, str]:
        return {kind.value: self.latest(kind).status for kind in self.kinds()}

    def diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "registered": [k.value for k in self.kinds()],
            "isolated": [k.value for k in self.isolated()],
            "status": self.status_map(),
        }


class SimulatedSensor:
    """Deterministic simulated sensor driven by an injected value function.

    ``provider(now_s) -> value | None``; returning ``None`` explicitly marks the
    measurement unavailable.  Configured ``noise_std`` from the environment is
    applied only to numeric values, using a seeded RNG for reproducibility.
    """

    def __init__(
        self,
        kind: SensorKind,
        provider: Any,
        *,
        environment: WaterEnvironment | None = None,
        seed: int = 0,
        source: str = "SIMULATED",
    ) -> None:
        self.kind = SensorKind(kind)
        self._provider = provider
        self._env = environment or WaterEnvironment()
        self._rng = random.Random(seed)
        self._source = source
        self._failed = False
        self._override: Any = None

    def fail(self) -> None:
        self._failed = True

    def set_override(self, value: Any) -> None:
        """Inject a corrupted/implausible simulated reading for fault testing."""

        self._override = value

    def recover(self) -> None:
        self._failed = False
        self._override = None

    def status(self) -> str:
        return "UNAVAILABLE" if self._failed else "OK"

    def read(self, now_s: float) -> SensorSample:
        if self._failed:
            return SensorSample(
                kind=self.kind, timestamp_s=now_s, status="UNAVAILABLE",
                source=self._source, detail="simulated sensor failure injected",
            )
        value = self._override if self._override is not None else (
            self._provider(now_s) if callable(self._provider) else self._provider
        )
        if value is None:
            return SensorSample(
                kind=self.kind, timestamp_s=now_s, status="UNAVAILABLE",
                source=self._source, detail="no configured measurement",
            )
        noise = self._env.noise_std(self.kind.value)
        if noise is not None and isinstance(value, (int, float)) and not isinstance(value, bool):
            value = float(value) + self._rng.gauss(0.0, float(noise))
        return SensorSample(
            kind=self.kind, value=value, timestamp_s=now_s,
            status="OK", source=self._source,
        )


class SensorInterfaceAdapter:
    """Adapter exposing the frozen-protocol compliance of registered sensors."""

    def __init__(self, bus: SensorBus) -> None:
        self.bus = bus

    def conforms(self, kind: SensorKind) -> bool:
        sensor = self.bus._sensors.get(kind)
        return isinstance(sensor, MarineSensor) if sensor is not None else False

    def all_conform(self) -> bool:
        return all(self.conforms(kind) for kind in self.bus.kinds())


__all__ = [
    "MarineSensor",
    "SensorBus",
    "SensorPlausibilityRules",
    "SensorSample",
    "SensorInterfaceAdapter",
    "SimulatedSensor",
]
