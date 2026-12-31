"""Marine Ground Control Station views (read-only, SIMULATED telemetry only).

Provides separate USV, ROV and AUV views over the same frozen-contract
telemetry envelopes emitted by ``MarineDomainPlugin``.  Surface GNSS fixes and
underwater navigation estimates are explicitly distinguished; a missing or
unavailable measurement is rendered as ``UNAVAILABLE`` / ``None`` and is never
presented as real telemetry.  No command endpoint is exposed here.
"""

from __future__ import annotations

from typing import Any

from ss_droneos.gcs.model import NO_ENDPOINT

from .types import MarineVehicleType, PositionKind

UNAVAILABLE = "UNAVAILABLE"


def _value_or_unavailable(value: Any) -> Any:
    return UNAVAILABLE if value is None else value


class MarineGCSView:
    """Read-only GCS view builder for marine vehicles."""

    def __init__(self, plugin: Any) -> None:
        self._plugin = plugin

    def view(self, vehicle_id: str) -> dict[str, Any]:
        vehicle = self._plugin.vehicle(vehicle_id)
        envelope = vehicle.telemetry()
        payload = dict(envelope.payload)
        position_kind = payload.get("position_kind", PositionKind.NONE.value)
        attitude = dict(payload.get("attitude") or {})

        gnss_fix = (
            {"x_m": envelope.x, "y_m": envelope.y, "heading_deg": envelope.heading}
            if position_kind == PositionKind.GNSS_SURFACE_FIX.value
            and envelope.x is not None and envelope.y is not None
            else None
        )
        underwater_estimate = (
            {
                "x_m": envelope.x,
                "y_m": envelope.y,
                "depth_m": envelope.z,
                "uncertainty_m": (payload.get("navigation") or {}).get("uncertainty_m"),
                "fusion_source": ((payload.get("navigation") or {}).get("auv") or {}).get(
                    "last_fusion_source", UNAVAILABLE
                ),
            }
            if vehicle.underwater
            and position_kind in (
                PositionKind.UNDERWATER_ESTIMATE.value,
                PositionKind.ACOUSTIC_FIX.value,
            )
            and (envelope.x is not None or envelope.y is not None or envelope.z is not None)
            else None
        )

        return {
            "simulated": True,
            "source": envelope.source.value,
            "command_endpoint": NO_ENDPOINT,
            "vehicle_identity": {
                "vehicle_id": envelope.vehicle_id,
                "vehicle_type": payload.get("marine_vehicle_type", vehicle.vehicle_type.value),
                "domain": envelope.domain.value,
                "vehicle_mode": envelope.vehicle_mode,
            },
            "vehicle_health": {
                "health": envelope.health.value,
                "safety_state": payload.get("safety_state", UNAVAILABLE),
                "software_estop": payload.get("estop_software", False),
                "software_estop_notice": (
                    "Software state only; NOT equivalent to physical power isolation."
                ),
            },
            "position": {
                "position_kind": _value_or_unavailable(position_kind if position_kind != "NONE" else None),
                "surface_gnss_fix": gnss_fix if gnss_fix is not None else UNAVAILABLE,
                "underwater_estimated_position": (
                    underwater_estimate if underwater_estimate is not None else UNAVAILABLE
                ),
                "x_m": envelope.x,
                "y_m": envelope.y,
                "depth_m": envelope.z,
                "underwater_gnss_used": False,
                "note": (
                    "Surface GNSS fix and underwater estimated position are distinct provenance classes."
                ),
            },
            "heading_and_attitude": {
                "heading_deg": envelope.heading,
                "roll_deg": attitude.get("roll_deg"),
                "pitch_deg": attitude.get("pitch_deg"),
            },
            "battery": {
                "battery_pct": envelope.battery_pct,
                "battery_reserve_pct": payload.get("battery_reserve_pct"),
            },
            "communication_link_state": {
                "connection_state": envelope.connection_state,
                "link_quality": payload.get("link_quality"),
                "partitions": self._plugin.transport.partitions(),
                "store_forward_count": len(self._plugin.transport._store_forward),
                "delayed_telemetry_count": len(self._plugin.transport._delayed_telemetry),
            },
            "sensor_status": payload.get("sensor_status", {}),
            "mission_state": {
                "mission_state": payload.get("mission_state", UNAVAILABLE),
                "mission_phase": payload.get("mission_phase", UNAVAILABLE),
            },
            "alarms_and_faults": {
                "alarms": list(payload.get("alarms") or []),
                "faults": list(payload.get("faults") or []),
            },
            "recovery_status": payload.get("recovery_status", UNAVAILABLE),
            "event_log": list(payload.get("event_log") or []),
            "capabilities": list(payload.get("capabilities") or []),
            "diagnostics": vehicle.navigation_diagnostics(),
        }

    def usv_view(self, vehicle_id: str | None = None) -> dict[str, Any]:
        vid = vehicle_id or self._first(MarineVehicleType.USV)
        return self.view(vid) if vid else {"simulated": True, "status": UNAVAILABLE}

    def rov_view(self, vehicle_id: str | None = None) -> dict[str, Any]:
        vid = vehicle_id or self._first(MarineVehicleType.ROV)
        return self.view(vid) if vid else {"simulated": True, "status": UNAVAILABLE}

    def auv_view(self, vehicle_id: str | None = None) -> dict[str, Any]:
        vid = vehicle_id or self._first(MarineVehicleType.AUV)
        return self.view(vid) if vid else {"simulated": True, "status": UNAVAILABLE}

    def _first(self, kind: MarineVehicleType) -> str | None:
        vehicles = self._plugin.vehicles(kind)
        return vehicles[0].vehicle_id if vehicles else None

    def snapshot(self) -> dict[str, Any]:
        views = {vid: self.view(vid) for vid in self._plugin.vehicle_ids()}
        return {
            "simulated": True,
            "source": "SIMULATED",
            "hardware_claim": False,
            "command_endpoint": NO_ENDPOINT,
            "usv": self.usv_view(),
            "rov": self.rov_view(),
            "auv": self.auv_view(),
            "vehicles": views,
        }


class MarineGCSDataSource:
    """Duck-typed telemetry source for the existing read-only ``GCSService``."""

    def __init__(self, plugin: Any) -> None:
        self._plugin = plugin

    def all(self) -> tuple[Any, ...]:
        return self._plugin.collect_telemetry()


__all__ = ["UNAVAILABLE", "MarineGCSDataSource", "MarineGCSView"]
