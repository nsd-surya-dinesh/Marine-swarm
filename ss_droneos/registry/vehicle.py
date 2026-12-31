"""Vehicle identity registry.

One vehicle has exactly one identity (``vehicle_id``) and may expose several
domain modes at once.  Modes are the *existing* frozen ``DomainMode`` enum --
this module deliberately introduces no new mode enum and no water domain.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from ss_droneos.sdk.contracts import DomainMode


def _coerce_mode(mode: DomainMode | str) -> DomainMode:
    if isinstance(mode, DomainMode):
        return mode
    try:
        return DomainMode(str(mode))
    except ValueError as exc:  # pragma: no cover - defensive
        raise ValueError(f"unknown domain mode: {mode!r}") from exc


@dataclass(frozen=True)
class VehicleSnapshot:
    """Immutable view of a registered vehicle."""

    vehicle_id: str
    vehicle_type: str
    modes: frozenset[DomainMode]
    metadata: dict[str, Any]


@dataclass
class VehicleRecord:
    """Mutable internal record; identity is stable across mode additions."""

    vehicle_id: str
    vehicle_type: str = "UNKNOWN"
    modes: set[DomainMode] = field(default_factory=set)
    metadata: dict[str, Any] = field(default_factory=dict)

    def snapshot(self) -> VehicleSnapshot:
        return VehicleSnapshot(
            vehicle_id=self.vehicle_id,
            vehicle_type=self.vehicle_type,
            modes=frozenset(self.modes),
            metadata=dict(self.metadata),
        )


class VehicleRegistry:
    """Register vehicles, attach domain modes, and look them up by id/mode."""

    def __init__(self) -> None:
        self._vehicles: dict[str, VehicleRecord] = {}

    def register(
        self,
        vehicle_id: str,
        vehicle_type: str = "UNKNOWN",
        modes: Iterable[DomainMode | str] = (),
        metadata: dict[str, Any] | None = None,
    ) -> VehicleSnapshot:
        """Register a vehicle or enrich an existing identity.

        Re-registering an existing ``vehicle_id`` never creates a second
        identity; it only adds modes, refines an unknown type and merges
        metadata.
        """
        vid = str(vehicle_id).strip()
        if not vid:
            raise ValueError("vehicle_id must be non-empty")

        record = self._vehicles.get(vid)
        if record is None:
            record = VehicleRecord(vehicle_id=vid, vehicle_type=vehicle_type or "UNKNOWN")
            self._vehicles[vid] = record
        elif vehicle_type and vehicle_type != "UNKNOWN" and record.vehicle_type == "UNKNOWN":
            record.vehicle_type = vehicle_type

        for mode in modes:
            record.modes.add(_coerce_mode(mode))
        if metadata:
            record.metadata.update(dict(metadata))
        return record.snapshot()

    def add_mode(self, vehicle_id: str, mode: DomainMode | str) -> VehicleSnapshot:
        """Attach one domain mode to an existing (or new) vehicle identity."""
        return self.register(vehicle_id, modes=(mode,))

    def unregister(self, vehicle_id: str) -> bool:
        return self._vehicles.pop(str(vehicle_id), None) is not None

    def get(self, vehicle_id: str) -> VehicleSnapshot | None:
        record = self._vehicles.get(str(vehicle_id))
        return None if record is None else record.snapshot()

    def list(self) -> tuple[VehicleSnapshot, ...]:
        return tuple(record.snapshot() for record in self._vehicles.values())

    def find_by_mode(self, mode: DomainMode | str) -> tuple[VehicleSnapshot, ...]:
        wanted = _coerce_mode(mode)
        return tuple(
            record.snapshot()
            for record in self._vehicles.values()
            if wanted in record.modes
        )

    def clear(self) -> None:
        self._vehicles.clear()

    def __len__(self) -> int:
        return len(self._vehicles)
