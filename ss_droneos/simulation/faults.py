"""Fault-injection interface for the simulation adapter.

Wrappers only: a fault never adds physics.  LINK_OUTAGE is delegated to the
wrapped simulator's own ``set_link``; TELEMETRY_DROP gates envelopes at the
adapter boundary (the wrapped simulator keeps running).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional

__all__ = [
    "FaultKind",
    "FaultSpec",
    "ActiveFault",
    "FaultInjector",
    "LINK_OUTAGE_LINK_STATE",
    "RECOVERED_LINK_STATE",
]

# The wrapped hackathon.sim.Simulator understands these link-state strings.
LINK_OUTAGE_LINK_STATE = "LOST"
RECOVERED_LINK_STATE = "CONNECTED"


class FaultKind(str, Enum):
    LINK_OUTAGE = "LINK_OUTAGE"
    TELEMETRY_DROP = "TELEMETRY_DROP"


@dataclass(frozen=True)
class FaultSpec:
    """Declarative fault request.  ``duration_ticks`` counts collection cycles."""

    kind: FaultKind
    target_vehicle_id: str = ""
    duration_ticks: Optional[int] = None  # None => active until explicitly cleared
    detail: str = ""

    def applies_to(self, vehicle_id: str) -> bool:
        return not self.target_vehicle_id or self.target_vehicle_id == vehicle_id


@dataclass
class ActiveFault:
    spec: FaultSpec
    injected_at_s: float
    remaining_ticks: Optional[int] = None


class FaultInjector:
    """Tracks active faults and applies/delegates their effects."""

    def __init__(self) -> None:
        self._active: list[ActiveFault] = []

    def inject(self, spec: FaultSpec, *, now_s: float) -> ActiveFault:
        if spec.duration_ticks is not None and spec.duration_ticks < 1:
            raise ValueError("duration_ticks must be >= 1 or None")
        if not isinstance(spec.kind, FaultKind):
            spec = FaultSpec(
                kind=FaultKind(str(spec.kind)),
                target_vehicle_id=spec.target_vehicle_id,
                duration_ticks=spec.duration_ticks,
                detail=spec.detail,
            )
        active = ActiveFault(spec=spec, injected_at_s=now_s, remaining_ticks=spec.duration_ticks)
        self._active.append(active)
        return active

    def apply_link_faults(self, simulator: Any) -> tuple[FaultSpec, ...]:
        """Delegate every active link outage to the wrapped simulator."""
        applied: list[FaultSpec] = []
        for active in self._active:
            if active.spec.kind is FaultKind.LINK_OUTAGE:
                simulator.set_link(LINK_OUTAGE_LINK_STATE)
                applied.append(active.spec)
        return tuple(applied)

    def drops_telemetry(self, vehicle_id: str) -> bool:
        return any(
            active.spec.kind is FaultKind.TELEMETRY_DROP
            and active.spec.applies_to(vehicle_id)
            for active in self._active
        )

    def decrement(self) -> tuple[ActiveFault, ...]:
        """Consume one telemetry collection cycle; return expired faults."""
        expired: list[ActiveFault] = []
        for active in self._active:
            if active.remaining_ticks is not None:
                active.remaining_ticks -= 1
                if active.remaining_ticks <= 0:
                    expired.append(active)
        for active in expired:
            self._active.remove(active)
        return tuple(expired)

    def active(self) -> tuple[ActiveFault, ...]:
        return tuple(self._active)

    def clear(self, kind: Optional[FaultKind] = None) -> int:
        removed = [a for a in self._active if kind is None or a.spec.kind is kind]
        for active in removed:
            self._active.remove(active)
        return len(removed)

    def reset(self, simulator: Any | None = None) -> None:
        """Clear all faults and, if given, restore the wrapped link state."""
        self.clear()
        if simulator is not None:
            simulator.set_link(RECOVERED_LINK_STATE)
