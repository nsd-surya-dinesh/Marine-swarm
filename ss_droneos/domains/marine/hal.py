"""Marine Hardware Abstraction Layer and driver lifecycle (interfaces + simulated drivers).

This module defines the boundary a real hardware driver must implement.  It
does **not** claim compatibility with any physical device, bus, firmware or
protocol.  ``hardware_verified=False`` and ``simulated=True`` on every
interface specification until a real driver is supplied and independently
qualified on target hardware.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Protocol, runtime_checkable

from ss_droneos.sdk.contracts import HealthEnvelope, HealthStatus

from .events import MarineEventBus, MarineEventKind
from .types import MarineVehicleType


class DriverState(str, Enum):
    DISCOVERED = "DISCOVERED"
    INITIALIZED = "INITIALIZED"
    STARTED = "STARTED"
    DEGRADED = "DEGRADED"
    STOPPED = "STOPPED"
    FAILED = "FAILED"


class DriverKind(str, Enum):
    SENSOR = "SENSOR"
    ACTUATOR = "ACTUATOR"
    TRANSPORT = "TRANSPORT"
    NAVIGATION = "NAVIGATION"
    POWER = "POWER"
    SECURITY = "SECURITY"
    DIAGNOSTICS = "DIAGNOSTICS"


@dataclass(frozen=True)
class DriverSpec:
    driver_id: str
    name: str
    kind: DriverKind
    interface_version: str = "1.0"
    supported_vehicle_types: tuple[MarineVehicleType, ...] = (
        MarineVehicleType.USV, MarineVehicleType.ROV, MarineVehicleType.AUV
    )
    required_config: tuple[str, ...] = ()
    hardware_verified: bool = False
    simulated: bool = True
    notes: str = "Software interface only; no physical hardware compatibility claimed."

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", DriverKind(self.kind))
        object.__setattr__(
            self, "supported_vehicle_types",
            tuple(MarineVehicleType(t) for t in self.supported_vehicle_types),
        )
        if self.hardware_verified and self.simulated:
            raise ValueError("a hardware-verified driver cannot be marked simulated")


@runtime_checkable
class MarineDriver(Protocol):
    spec: DriverSpec

    def validate(self, config: dict[str, Any]) -> None: ...

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def health(self) -> HealthEnvelope: ...

    def diagnostics(self) -> dict[str, Any]: ...


class SimulatedDriver:
    """Deterministic driver implementing the MarineDriver lifecycle."""

    def __init__(
        self,
        spec: DriverSpec,
        *,
        on_start: Callable[[], None] | None = None,
        on_stop: Callable[[], None] | None = None,
        provider: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        if not spec.simulated:
            raise ValueError("SimulatedDriver requires a simulated DriverSpec")
        self.spec = spec
        self.state = DriverState.DISCOVERED
        self.error: str = ""
        self._on_start = on_start
        self._on_stop = on_stop
        self._provider = provider
        self._config: dict[str, Any] = {}

    def validate(self, config: dict[str, Any]) -> None:
        missing = [key for key in self.spec.required_config if key not in config]
        if missing:
            self.state = DriverState.FAILED
            self.error = f"missing required config: {', '.join(missing)}"
            raise ValueError(self.error)
        self._config = dict(config)
        self.state = DriverState.INITIALIZED
        self.error = ""

    def start(self) -> None:
        if self.state is not DriverState.INITIALIZED:
            raise RuntimeError(f"cannot start driver from {self.state.value}")
        if self._on_start is not None:
            self._on_start()
        self.state = DriverState.STARTED

    def stop(self) -> None:
        if self.state not in (DriverState.STARTED, DriverState.DEGRADED):
            raise RuntimeError(f"cannot stop driver from {self.state.value}")
        if self._on_stop is not None:
            self._on_stop()
        self.state = DriverState.STOPPED

    def mark_degraded(self, reason: str = "") -> None:
        self.state = DriverState.DEGRADED
        self.error = reason

    def fail(self, reason: str = "") -> None:
        self.state = DriverState.FAILED
        self.error = reason

    def health(self) -> HealthEnvelope:
        status = {
            DriverState.STARTED: HealthStatus.OK,
            DriverState.DEGRADED: HealthStatus.DEGRADED,
            DriverState.FAILED: HealthStatus.FAULT,
        }.get(self.state, HealthStatus.UNKNOWN)
        return HealthEnvelope(
            component=f"marine.driver.{self.spec.driver_id}",
            status=status,
            detail=f"SIMULATED driver {self.spec.name} state={self.state.value} {self.error}".strip(),
        )

    def diagnostics(self) -> dict[str, Any]:
        data = {
            "simulated": True,
            "driver_id": self.spec.driver_id,
            "kind": self.spec.kind.value,
            "state": self.state.value,
            "error": self.error,
            "hardware_verified": self.spec.hardware_verified,
            "interface_version": self.spec.interface_version,
        }
        if self._provider is not None:
            try:
                data["reading"] = self._provider()
            except Exception as exc:  # noqa: BLE001 - fault isolation
                data["reading_error"] = f"{type(exc).__name__}: {exc}"
        return data


class DriverManager:
    """Registers and supervises marine drivers with fault isolation."""

    def __init__(self, bus: MarineEventBus | None = None) -> None:
        self._bus = bus
        self._drivers: dict[str, MarineDriver] = {}

    def register(
        self,
        driver: MarineDriver,
        config: dict[str, Any] | None = None,
        *,
        vehicle_type: MarineVehicleType | None = None,
    ) -> DriverState:
        spec = driver.spec
        if spec.driver_id in self._drivers:
            raise ValueError(f"duplicate marine driver id: {spec.driver_id!r}")
        if vehicle_type is not None and vehicle_type not in spec.supported_vehicle_types:
            raise ValueError(
                f"driver {spec.driver_id!r} does not support {MarineVehicleType(vehicle_type).value}"
            )
        try:
            driver.validate(dict(config or {}))
        except Exception as exc:  # noqa: BLE001 - isolated validation failure
            self._emit(spec.driver_id, "FAILED", str(exc), severity="ERROR")
            return DriverState.FAILED
        self._drivers[spec.driver_id] = driver
        self._emit(spec.driver_id, DriverState.INITIALIZED.value, "driver validated")
        return DriverState.INITIALIZED

    def start(self, driver_id: str) -> DriverState:
        driver = self._drivers.get(driver_id)
        if driver is None:
            raise KeyError(f"unknown marine driver: {driver_id!r}")
        try:
            driver.start()
        except Exception as exc:  # noqa: BLE001 - isolate driver fault
            if isinstance(driver, SimulatedDriver):
                driver.fail(str(exc))
            self._emit(driver_id, "FAILED", str(exc), severity="ERROR")
            return DriverState.FAILED
        state = getattr(driver, "state", DriverState.STARTED)
        self._emit(driver_id, state.value if isinstance(state, DriverState) else "STARTED", "driver started")
        return state if isinstance(state, DriverState) else DriverState.STARTED

    def start_all(self) -> dict[str, DriverState]:
        return {did: self.start(did) for did in sorted(self._drivers)}

    def stop(self, driver_id: str) -> DriverState:
        driver = self._drivers.get(driver_id)
        if driver is None:
            raise KeyError(f"unknown marine driver: {driver_id!r}")
        try:
            driver.stop()
        except Exception as exc:  # noqa: BLE001 - isolate stop fault
            if isinstance(driver, SimulatedDriver):
                driver.fail(str(exc))
            self._emit(driver_id, "FAILED", str(exc), severity="ERROR")
            return DriverState.FAILED
        self._emit(driver_id, "STOPPED", "driver stopped")
        return DriverState.STOPPED

    def stop_all(self) -> dict[str, DriverState]:
        return {did: self.stop(did) for did in sorted(self._drivers)}

    def get(self, driver_id: str) -> MarineDriver | None:
        return self._drivers.get(driver_id)

    def find_by_kind(self, kind: DriverKind) -> tuple[MarineDriver, ...]:
        wanted = DriverKind(kind)
        return tuple(d for did in sorted(self._drivers) if (d := self._drivers[did]).spec.kind is wanted)

    def health_summary(self) -> dict[str, str]:
        return {
            did: getattr(driver, "state", "UNKNOWN").value
            if isinstance(getattr(driver, "state", None), DriverState)
            else str(getattr(driver, "state", "UNKNOWN"))
            for did, driver in sorted(self._drivers.items())
        }

    def diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "hardware_verified": False,
            "drivers": {did: d.diagnostics() for did, d in sorted(self._drivers.items())},
            "states": self.health_summary(),
        }

    def _emit(self, driver_id: str, state: str, detail: str, *, severity: str = "INFO") -> None:
        if self._bus is not None:
            self._bus.emit(
                MarineEventKind.DRIVER_LIFECYCLE,
                detail=f"{driver_id}: {state} ({detail})",
                severity=severity,
                payload={"driver_id": driver_id, "state": state},
            )


__all__ = [
    "DriverKind",
    "DriverManager",
    "DriverSpec",
    "DriverState",
    "MarineDriver",
    "SimulatedDriver",
]
