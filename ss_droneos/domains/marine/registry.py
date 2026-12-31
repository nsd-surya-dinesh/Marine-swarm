"""Marine vehicle registry and capability discovery.

Separate from the universal ``VehicleRegistry`` so Marine-specific metadata
(underwater flag, surface-relay role, drivers, capability profile) can be
queried without adding water-specific fields to the frozen schema or core.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .events import MarineEventBus, MarineEventKind
from .types import CAPABILITY_PROFILES, MarineVehicleType


@dataclass(frozen=True)
class MarineVehicleDescriptor:
    vehicle_id: str
    vehicle_type: MarineVehicleType
    capabilities: tuple[str, ...]
    underwater: bool
    surface_relay: bool
    driver_ids: tuple[str, ...] = ()
    health: str = "UNKNOWN"
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "vehicle_type", MarineVehicleType(self.vehicle_type))

    def to_dict(self) -> dict[str, Any]:
        return {
            "vehicle_id": self.vehicle_id,
            "vehicle_type": self.vehicle_type.value,
            "capabilities": list(self.capabilities),
            "underwater": self.underwater,
            "surface_relay": self.surface_relay,
            "driver_ids": list(self.driver_ids),
            "health": self.health,
            "metadata": dict(self.metadata),
        }


class MarineVehicleRegistry:
    """Registry for simulated/declared marine vehicles and their capabilities."""

    def __init__(self, bus: MarineEventBus | None = None) -> None:
        self._bus = bus
        self._records: dict[str, MarineVehicleDescriptor] = {}

    def register(
        self,
        vehicle_id: str,
        vehicle_type: MarineVehicleType | str,
        *,
        surface_relay: bool | None = None,
        driver_ids: tuple[str, ...] = (),
        metadata: dict[str, Any] | None = None,
    ) -> MarineVehicleDescriptor:
        vid = str(vehicle_id).strip()
        if not vid:
            raise ValueError("vehicle_id must be non-empty")
        if vid in self._records:
            raise ValueError(f"duplicate marine vehicle id: {vid!r}")
        kind = MarineVehicleType(vehicle_type)
        relay = (kind is MarineVehicleType.USV) if surface_relay is None else bool(surface_relay)
        descriptor = MarineVehicleDescriptor(
            vehicle_id=vid,
            vehicle_type=kind,
            capabilities=CAPABILITY_PROFILES[kind],
            underwater=kind in (MarineVehicleType.ROV, MarineVehicleType.AUV),
            surface_relay=relay,
            driver_ids=tuple(driver_ids),
            health="OK",
            metadata=dict(metadata or {}),
        )
        self._records[vid] = descriptor
        if self._bus is not None:
            self._bus.emit(
                MarineEventKind.VEHICLE_REGISTERED, vehicle_id=vid,
                detail=f"SIMULATED {kind.value} registered",
                payload={"vehicle_type": kind.value, "underwater": descriptor.underwater},
            )
        return descriptor

    def unregister(self, vehicle_id: str) -> bool:
        return self._records.pop(str(vehicle_id), None) is not None

    def get(self, vehicle_id: str) -> MarineVehicleDescriptor | None:
        return self._records.get(str(vehicle_id))

    def list(self) -> tuple[MarineVehicleDescriptor, ...]:
        return tuple(self._records[vid] for vid in sorted(self._records))

    def find_by_type(self, vehicle_type: MarineVehicleType | str) -> tuple[MarineVehicleDescriptor, ...]:
        wanted = MarineVehicleType(vehicle_type)
        return tuple(d for d in self.list() if d.vehicle_type is wanted)

    def find_by_capability(self, capability: str) -> tuple[MarineVehicleDescriptor, ...]:
        return tuple(d for d in self.list() if capability in d.capabilities)

    def find_relays(self) -> tuple[MarineVehicleDescriptor, ...]:
        return tuple(d for d in self.list() if d.surface_relay)

    def update_health(self, vehicle_id: str, health: str) -> MarineVehicleDescriptor:
        old = self._records.get(str(vehicle_id))
        if old is None:
            raise KeyError(f"unknown marine vehicle: {vehicle_id!r}")
        updated = MarineVehicleDescriptor(
            vehicle_id=old.vehicle_id, vehicle_type=old.vehicle_type,
            capabilities=old.capabilities, underwater=old.underwater,
            surface_relay=old.surface_relay, driver_ids=old.driver_ids,
            health=str(health), metadata=dict(old.metadata),
        )
        self._records[vehicle_id] = updated
        return updated

    def discover_capabilities(self) -> dict[str, tuple[str, ...]]:
        """Capability → vehicle IDs map across registered vehicles."""

        result: dict[str, tuple[str, ...]] = {}
        for descriptor in self.list():
            for capability in descriptor.capabilities:
                result.setdefault(capability, ())
                result[capability] = tuple(sorted((*result[capability], descriptor.vehicle_id)))
        return result

    def diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "count": len(self._records),
            "vehicles": [d.to_dict() for d in self.list()],
            "capability_count": len(self.discover_capabilities()),
        }


__all__ = ["MarineVehicleDescriptor", "MarineVehicleRegistry"]
