"""Marine actuator, propulsion and thruster-allocation abstractions.

No thruster count, thrust value, servo range, lighting power or propulsion
hardware is assumed.  A :class:`ThrusterAllocation` is valid only when its
allocation matrix and limits are explicitly supplied by configuration;
otherwise commands are rejected as ``NOT_CONFIGURED``.  Software emergency
stop gates all commands here, but is **not** equivalent to physical power
isolation.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from .types import MarineVehicleType

SOFTWARE_ESTOP_NOTICE = (
    "Software emergency-stop state only; NOT equivalent to physical power isolation."
)


@dataclass(frozen=True)
class ActuatorCommand:
    """Vehicle-level commanded DOF vector or device setting (SIMULATED)."""

    command_id: str
    surge: float = 0.0
    sway: float = 0.0
    heave: float = 0.0
    roll: float = 0.0
    pitch: float = 0.0
    yaw: float = 0.0
    lighting_level: float | None = None
    camera_trigger: bool = False
    created_at_s: float = 0.0

    def dof_vector(self) -> tuple[float, ...]:
        return (self.surge, self.sway, self.heave, self.roll, self.pitch, self.yaw)


@dataclass(frozen=True)
class ActuatorAck:
    command_id: str
    accepted: bool
    status: str  # ACCEPTED / REJECTED / ESTOP_ACTIVE / NOT_CONFIGURED / INVALID
    reason: str = ""
    applied: bool = False
    simulated: bool = True
    notice: str = SOFTWARE_ESTOP_NOTICE


@runtime_checkable
class PropulsionInterface(Protocol):
    def allocate(self, command: ActuatorCommand) -> tuple[float, ...]: ...

    def channel_count(self) -> int: ...


@dataclass
class ThrusterAllocation:
    """Configuration-driven linear allocation from 6-DOF demand to channels.

    ``matrix`` has shape ``(channel_count, 6)`` with rows ordered
    ``(surge, sway, heave, roll, pitch, yaw)``.  ``min_output`` and
    ``max_output`` are caller-supplied configuration; no default thrust limit
    is invented.  An empty matrix means allocation is UNKNOWN/NOT_CONFIGURED.
    """

    matrix: tuple[tuple[float, ...], ...] = ()
    min_output: float | None = None
    max_output: float | None = None
    channel_names: tuple[str, ...] = ()
    name: str = "UNCONFIGURED"
    simulated: bool = True

    def __post_init__(self) -> None:
        self.matrix = tuple(tuple(float(v) for v in row) for row in self.matrix)
        if self.matrix:
            width = len(self.matrix[0])
            if width != 6 or any(len(row) != 6 for row in self.matrix):
                raise ValueError("allocation matrix rows must each have 6 DOF entries")
            if any(not math.isfinite(v) for row in self.matrix for v in row):
                raise ValueError("allocation matrix entries must be finite")
        if self.min_output is not None and self.max_output is not None:
            if self.min_output >= self.max_output:
                raise ValueError("min_output must be < max_output")
        if self.channel_names and len(self.channel_names) != len(self.matrix):
            raise ValueError("channel_names length must match allocation matrix rows")

    @property
    def configured(self) -> bool:
        return bool(self.matrix) and self.min_output is not None and self.max_output is not None

    def channel_count(self) -> int:
        return len(self.matrix)

    def allocate(self, command: ActuatorCommand) -> tuple[float, ...]:
        """Return channel outputs; raises ValueError when unconfigured."""

        if not self.configured:
            raise ValueError("thruster allocation is NOT_CONFIGURED")
        demand = command.dof_vector()
        outputs = [
            sum(row[i] * demand[i] for i in range(6))
            for row in self.matrix
        ]
        lo = float(self.min_output)  # type: ignore[arg-type]
        hi = float(self.max_output)  # type: ignore[arg-type]
        return tuple(max(lo, min(hi, out)) for out in outputs)


class ActuatorBus:
    """Validates and gates commands to configured marine actuators."""

    def __init__(self, *, vehicle_type: MarineVehicleType) -> None:
        self.vehicle_type = MarineVehicleType(vehicle_type)
        self.allocation = ThrusterAllocation()
        self.sensors_configured: dict[str, bool] = {"camera": False, "lighting": False}
        self._estop = False
        self._last_outputs: tuple[float, ...] = ()
        self._applied_count = 0
        self._rejected_count = 0

    @property
    def estop_active(self) -> bool:
        return self._estop

    def set_estop(self, active: bool) -> None:
        self._estop = bool(active)
        if self._estop:
            # Software state: demand zero output; physical power is untouched.
            self._last_outputs = ()

    def configure_allocation(self, allocation: ThrusterAllocation) -> None:
        self.allocation = allocation

    def configure_device(self, name: str, available: bool) -> None:
        self.sensors_configured[str(name)] = bool(available)

    def apply(self, command: ActuatorCommand) -> ActuatorAck:
        if self._estop:
            self._rejected_count += 1
            return ActuatorAck(command.command_id, False, "ESTOP_ACTIVE",
                               "software ESTOP latch active", notice=SOFTWARE_ESTOP_NOTICE)
        vector = command.dof_vector()
        if any(not math.isfinite(v) for v in vector):
            self._rejected_count += 1
            return ActuatorAck(command.command_id, False, "INVALID",
                               "non-finite DOF command")
        if command.lighting_level is not None:
            if not math.isfinite(command.lighting_level) or not self.sensors_configured.get("lighting"):
                self._rejected_count += 1
                return ActuatorAck(command.command_id, False, "NOT_CONFIGURED",
                                   "lighting interface is UNKNOWN / not configured")
        if command.camera_trigger and not self.sensors_configured.get("camera"):
            self._rejected_count += 1
            return ActuatorAck(command.command_id, False, "NOT_CONFIGURED",
                               "camera interface is UNKNOWN / not configured")
        if any(v != 0.0 for v in vector):
            if not self.allocation.configured:
                self._rejected_count += 1
                return ActuatorAck(command.command_id, False, "NOT_CONFIGURED",
                                   "no validated thruster allocation configured")
            try:
                outputs = self.allocation.allocate(command)
            except (ValueError, OverflowError) as exc:
                self._rejected_count += 1
                return ActuatorAck(command.command_id, False, "INVALID", str(exc))
        else:
            outputs = (0.0,) * self.allocation.channel_count()
        self._last_outputs = outputs
        self._applied_count += 1
        return ActuatorAck(command.command_id, True, "ACCEPTED",
                           "SIMULATED software actuator command applied", applied=True)

    def diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "vehicle_type": self.vehicle_type.value,
            "allocation_configured": self.allocation.configured,
            "channel_count": self.allocation.channel_count(),
            "estop_software": self._estop,
            "applied": self._applied_count,
            "rejected": self._rejected_count,
            "last_outputs": list(self._last_outputs),
            "notice": SOFTWARE_ESTOP_NOTICE,
        }


__all__ = [
    "SOFTWARE_ESTOP_NOTICE",
    "ActuatorAck",
    "ActuatorBus",
    "ActuatorCommand",
    "PropulsionInterface",
    "ThrusterAllocation",
]
