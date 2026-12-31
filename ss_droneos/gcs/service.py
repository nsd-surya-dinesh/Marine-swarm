"""Read-only GCS service layer (no HTTP server, no command endpoint).

Everything consumed here is injected and duck-typed: plugin/vehicle registries,
an event bus, a mission service, an optional telemetry source and an optional
safety/status source.  The service only reads fields and calls documented
zero-argument accessors (``manifest()``, ``capabilities()``,
``collect_telemetry()``, ``plugins()``/``all()``, ``get(id)`` ...).  It never
imports a command gateway, a vehicle adapter, FastAPI or the legacy hackathon
server, and it never registers a route.

The snapshot is built fresh on every call and never mutates injected objects.
"""

from __future__ import annotations

import math
import time
from enum import Enum
from typing import Any, Callable

from .model import (
    ConnectionView,
    DomainView,
    GCSSnapshot,
    MissionStatusView,
    PluginView,
    SafetyView,
    SourceView,
    TelemetryView,
    VehicleView,
)

COMMAND_ENDPOINT: None = None
SERVER_REQUIRED: bool = False
HAS_COMMAND_ENDPOINT: bool = False
_CONNECTED_LIFECYCLE = frozenset({"ACTIVE", "DEGRADED", "STARTING", "REGISTERED"})
_CONNECTED_STATES = frozenset({"CONNECTED", "OK", "LINKED", "ONLINE", "UP"})
# Dynamic: every declared plugin domain (other than UNKNOWN) is operator-visible.
# Previously a static whitelist hid newly introduced domains from GCS modes.


def _attr(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _read(obj: Any, name: str, default: Any = None) -> Any:
    """Read a field or invoke a zero-argument accessor, tolerating fakes."""
    value = _attr(obj, name, default)
    if callable(value) and not isinstance(value, (type, Enum)):
        try:
            return value()
        except Exception:
            return default
    return value


def _call(obj: Any, name: str, *args: Any, default: Any = None) -> Any:
    """Invoke ``obj.name(*args)`` defensively (read-only accessor)."""
    value = _attr(obj, name)
    if callable(value) and not isinstance(value, (type, Enum)):
        try:
            return value(*args)
        except Exception:
            return default
    return value if value is not None else default


def _text(value: Any) -> str:
    if isinstance(value, Enum):
        value = value.value
    return str(value).strip() if value is not None else ""


def _number(value: Any, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _rounded(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 3) if math.isfinite(number) else None


def _collection(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, dict):
        return [value[key] for key in sorted(value, key=str)]
    if isinstance(value, (str, bytes)):
        return [value]
    try:
        return list(value)
    except TypeError:
        return [value]


def _entries(source: Any, method_names: tuple[str, ...]) -> list[Any]:
    """Return a deterministic list of registry entries from a duck-typed source."""
    if source is None:
        return []
    if isinstance(source, dict):
        value: Any = source
    elif isinstance(source, (list, tuple, set, frozenset)):
        return _collection(source)
    else:
        value = None
        for name in method_names:
            candidate = _read(source, name)
            if candidate is not None and candidate is not source:
                value = candidate
                if _collection(candidate):
                    break
        if value is None:
            return []
    if isinstance(value, dict) and len(value) == 1:
        only_key = next(iter(value))
        if _text(only_key) in {"plugins", "vehicles", "entries", "items", "all"}:
            value = value[only_key]
    return _collection(value)


def _health(value: Any) -> str:
    if isinstance(value, Enum):
        value = value.value
    if hasattr(value, "status"):
        value = value.status
    if isinstance(value, dict):
        value = value.get("status", value.get("health"))
    return _text(value) or "UNKNOWN"


def _capabilities(raw: Any, fallback_domain: str) -> tuple[tuple[str, ...], list[bool]]:
    """Return capability names and declared simulated flags (no hardware claim)."""
    if raw is None:
        raw = ()
    if isinstance(raw, dict):
        raw = list(raw.values())
    if isinstance(raw, (str, bytes)):
        raw = (raw,)
    try:
        iterator = iter(raw)
    except TypeError:
        iterator = iter((raw,))

    names: list[str] = []
    flags: list[bool] = []
    for item in iterator:
        if hasattr(item, "model_dump"):
            data = item.model_dump()
            name = _text(data.get("name"))
            simulated = data.get("simulated")
            domain = _text(data.get("domain")) or fallback_domain
        elif isinstance(item, dict):
            name = _text(item.get("name"))
            simulated = item.get("simulated")
            domain = _text(item.get("domain")) or fallback_domain
        else:
            name = _text(item)
            simulated = None
            domain = fallback_domain
        if not name:
            continue
        label = name if not domain or domain == "UNKNOWN" else f"{name}@{domain}"
        names.append(label)
        if isinstance(simulated, bool):
            flags.append(simulated)
    return tuple(sorted(set(names))), flags


def _plugin_view(plugin: Any) -> PluginView:
    manifest = _read(plugin, "manifest")
    source = manifest if manifest is not None else plugin
    name = _text(_read(source, "name", default=_read(plugin, "name"))) or "UNKNOWN"
    domain = _text(_read(source, "domain", default=_read(plugin, "domain"))) or "UNKNOWN"
    state = _text(_read(plugin, "state", default=_read(plugin, "lifecycle_state"))) or "UNKNOWN"
    health = _health(_read(plugin, "health"))
    raw_caps = _read(source, "capabilities", default=_read(plugin, "capabilities"))
    capabilities, flags = _capabilities(raw_caps, domain)
    connected_raw = _read(plugin, "connected", default=None)
    connected = bool(connected_raw) if connected_raw is not None else state in _CONNECTED_LIFECYCLE
    simulated: bool | None
    if flags and all(flags):
        simulated = True
    elif flags and not any(flags):
        simulated = False
    else:
        simulated = None
    return PluginView(
        name=name,
        version=_text(_read(source, "version")),
        domain=domain,
        capabilities=capabilities,
        lifecycle_state=state,
        health=health,
        connected=connected,
        simulated=simulated,
        supported_vehicle_types=tuple(
            sorted(set(_names(_read(source, "supported_vehicle_types", default=()))))
        ),
    )


def _names(values: Any) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, dict):
        values = list(values.values())
    if isinstance(values, (str, bytes)):
        return (_text(values),) if _text(values) else ()
    return tuple(label for value in values if (label := _text(value)))


def _telemetry_view(item: Any) -> TelemetryView:
    return TelemetryView(
        timestamp=_number(_read(item, "timestamp", default=_read(item, "at_s"))),
        source=_text(_read(item, "source")) or "UNKNOWN",
        domain=_text(_read(item, "domain")) or "UNKNOWN",
        vehicle_id=_text(_read(item, "vehicle_id", default=_read(item, "uav_id"))),
        operating_mode=_text(_read(item, "operating_mode", default=_read(item, "mode"))) or "UNKNOWN",
        health=_health(_read(item, "health")),
        connection_state=_text(_read(item, "connection_state")) or "UNKNOWN",
        x=_rounded(_read(item, "x")),
        y=_rounded(_read(item, "y")),
        z=_rounded(_read(item, "z")),
        heading=_rounded(_read(item, "heading")),
        ground_speed=_rounded(_read(item, "ground_speed")),
        altitude=_rounded(_read(item, "altitude")),
        battery_pct=_rounded(_read(item, "battery_pct")),
        safety_state=_text(_read(item, "safety_state")) or "UNKNOWN",
        clutch_state=_text(_read(item, "clutch_state")) or "UNKNOWN",
        transformation_state=_text(_read(item, "transformation_state")) or "UNKNOWN",
    )


def _telemetry_from_events(events: Any) -> list[Any]:
    found: list[Any] = []
    for event in _collection(events):
        kind = _text(_read(event, "kind")).casefold()
        payload = _read(event, "payload")
        if "telemetry" in kind and isinstance(payload, dict):
            candidate = payload.get("telemetry", payload)
            if isinstance(candidate, dict) or hasattr(candidate, "model_dump"):
                found.append(candidate)
    return found


def _mission_status(mission_service: Any, mission_id: str | None) -> MissionStatusView:
    if mission_service is None:
        return MissionStatusView()
    record: Any = None
    if mission_id is not None:
        for name in ("get", "get_mission", "mission", "report", "snapshot"):
            record = _call(mission_service, name, mission_id)
            if record is not None:
                break
    else:
        for name in ("current_mission", "active_mission", "current", "snapshot"):
            record = _call(mission_service, name)
            if record is not None:
                break
        if record is None:
            entries = _entries(
                _call(mission_service, "list_missions")
                or _call(mission_service, "missions"),
                (),
            )
            record = entries[0] if entries else None
    if record is None:
        return MissionStatusView()

    events = _read(record, "events", default=_read(record, "timeline"))
    summary = _read(record, "telemetry_summary")
    return MissionStatusView(
        mission_id=_text(_read(record, "id", default=_read(record, "mission_id"))),
        state=_text(_read(record, "state", default=_read(record, "status"))) or "UNKNOWN",
        assigned_vehicle=_text(_read(record, "assigned_vehicle")),
        abort_reason=_text(_read(record, "abort_reason")),
        failure_reason=_text(_read(record, "failure_reason")),
        event_count=len(_collection(events)),
        report_available=(
            _read(record, "report") is not None
            or (mission_id is not None and _call(mission_service, "report", mission_id) is not None)
        ),
        telemetry_summary=dict(summary) if isinstance(summary, dict) else {},
    )


class GCSService:
    """Aggregate read-only status from injected duck-typed dependencies."""

    def __init__(
        self,
        *,
        plugin_registry: Any = None,
        vehicle_registry: Any = None,
        event_bus: Any = None,
        mission_service: Any = None,
        telemetry: Any = None,
        safety: Any = None,
        clock: Callable[[], float] | None = None,
        mission_id: str | None = None,
        collect_from_plugins: bool = True,
    ) -> None:
        self.plugin_registry = plugin_registry
        self.vehicle_registry = vehicle_registry
        self.event_bus = event_bus
        self.mission_service = mission_service
        self.telemetry_source = telemetry
        self.safety_source = safety
        self.clock = clock or time.time
        self.mission_id = mission_id
        self.collect_from_plugins = bool(collect_from_plugins)

    # -- snapshot ----------------------------------------------------------

    def snapshot(self) -> GCSSnapshot:
        """Build a deterministic, side-effect-free status snapshot."""
        bus_events = _call(self.event_bus, "events")
        if bus_events is None:
            bus_events = _call(self.event_bus, "history")
        bus_events = _collection(bus_events)

        plugins = [_plugin_view(p) for p in _entries(
            self.plugin_registry, ("plugins", "all", "list", "entries", "snapshot")
        )]
        plugins.sort(key=lambda p: (p.name, p.domain))
        vehicles_raw = _entries(
            self.vehicle_registry, ("vehicles", "all", "list", "entries", "snapshot")
        )

        telemetry_items: list[Any] = []
        telemetry_items.extend(_entries(self.telemetry_source, ("all", "list", "items", "telemetry")))
        telemetry_items.extend(_telemetry_from_events(bus_events))
        if self.collect_from_plugins:
            for plugin in _entries(
                self.plugin_registry, ("plugins", "all", "list", "entries", "snapshot")
            ):
                telemetry_items.extend(_collection(_call(plugin, "collect_telemetry")))

        telemetry = self._dedupe_telemetry(telemetry_items)
        telemetry_by_vehicle: dict[str, TelemetryView] = {}
        for item in telemetry:
            if item.vehicle_id:
                previous = telemetry_by_vehicle.get(item.vehicle_id)
                if previous is None or item.timestamp >= previous.timestamp:
                    telemetry_by_vehicle[item.vehicle_id] = item

        vehicles = [self._vehicle_view(v, telemetry_by_vehicle) for v in vehicles_raw]
        vehicles.sort(key=lambda v: v.vehicle_id)

        domains = self._domains(plugins, vehicles)
        modes = self._modes(plugins, vehicles)
        source = self._source(telemetry)
        faults = self._faults(telemetry, bus_events)
        safety = self._safety(telemetry, faults)
        connection = self._connection(
            plugins,
            vehicles,
            safety,
            faults,
            bus_available=self.event_bus is not None,
        )
        mission = _mission_status(self.mission_service, self.mission_id)

        return GCSSnapshot(
            schema_version="1.0",
            generated_at_s=round(_number(self.clock()), 3),
            plugins=tuple(plugins),
            vehicles=tuple(vehicles),
            domains=domains,
            modes=modes,
            source=source,
            connection=connection,
            telemetry=telemetry,
            mission=mission,
            faults=tuple(faults),
            safety=safety,
        )

    # Aliases for consumers that prefer explicit names.
    build_snapshot = snapshot
    get_snapshot = snapshot

    # -- section builders --------------------------------------------------

    @staticmethod
    def _dedupe_telemetry(items: Any) -> tuple[TelemetryView, ...]:
        views = [_telemetry_view(item) for item in _collection(items)]
        unique: dict[tuple[str, float, str, str], TelemetryView] = {}
        for view in views:
            key = (view.vehicle_id, view.timestamp, view.source, view.domain)
            unique.setdefault(key, view)
        return tuple(
            unique[key]
            for key in sorted(
                unique, key=lambda k: (k[0], k[1], k[2], k[3])
            )
        )

    @staticmethod
    def _vehicle_view(
        vehicle: Any, telemetry_by_vehicle: dict[str, TelemetryView]
    ) -> VehicleView:
        vid = _text(
            _read(vehicle, "vehicle_id", default=_read(vehicle, "id", default=_read(vehicle, "uav_id")))
        ) or "UNKNOWN"
        modes = _names(
            _read(
                vehicle,
                "domains",
                default=_read(vehicle, "modes", default=_read(vehicle, "supported_modes")),
            )
        )
        operating = _text(_read(vehicle, "operating_mode", default=_read(vehicle, "mode"))) or "UNKNOWN"
        telemetry = telemetry_by_vehicle.get(vid)
        source = _text(_read(vehicle, "source")) or (telemetry.source if telemetry else "UNKNOWN")
        connection_state = (
            telemetry.connection_state
            if telemetry
            else _text(_read(vehicle, "connection_state", default=_read(vehicle, "link_state"))) or "UNKNOWN"
        )
        health = telemetry.health if telemetry else _health(_read(vehicle, "health"))
        connected_raw = _read(vehicle, "connected", default=None)
        connected = (
            bool(connected_raw)
            if connected_raw is not None
            else connection_state.upper() in _CONNECTED_STATES
        )
        if health == "FAULT":
            connection_health = "FAULT"
        elif health == "DEGRADED" or not connected:
            connection_health = "DEGRADED"
        elif connected:
            connection_health = "OK"
        else:
            connection_health = "UNKNOWN"
        return VehicleView(
            vehicle_id=vid,
            modes=tuple(sorted(set(modes))),
            operating_mode=operating,
            source=source,
            connection_health=connection_health,
            connected=connected,
            health=health,
            telemetry=telemetry,
        )

    @staticmethod
    def _domains(plugins: tuple[PluginView, ...], vehicles: tuple[VehicleView, ...]) -> dict[str, DomainView]:
        domains: dict[str, dict[str, set[str]]] = {}

        def bucket(name: str) -> dict[str, set[str]]:
            return domains.setdefault(name, {"capabilities": set(), "plugins": set(), "vehicles": set()})

        for plugin in plugins:
            entry = bucket(plugin.domain)
            entry["capabilities"].update(plugin.capabilities)
            entry["plugins"].add(plugin.name)
        for vehicle in vehicles:
            for mode in set(vehicle.modes) | {vehicle.operating_mode}:
                if mode and mode != "UNKNOWN":
                    bucket(mode)["vehicles"].add(vehicle.vehicle_id)
        return {
            name: DomainView(
                name=name,
                capabilities=tuple(sorted(data["capabilities"])),
                plugins=tuple(sorted(data["plugins"])),
                vehicles=tuple(sorted(data["vehicles"])),
            )
            for name, data in sorted(domains.items())
        }

    @staticmethod
    def _modes(plugins: tuple[PluginView, ...], vehicles: tuple[VehicleView, ...]) -> tuple[str, ...]:
        observed: set[str] = set()
        for plugin in plugins:
            if plugin.domain and plugin.domain != "UNKNOWN":
                observed.add(plugin.domain)
        for vehicle in vehicles:
            observed.update(mode for mode in vehicle.modes if mode and mode != "UNKNOWN")
            if vehicle.operating_mode != "UNKNOWN":
                observed.add(vehicle.operating_mode)
        return tuple(sorted(observed))

    @staticmethod
    def _source(telemetry: tuple[TelemetryView, ...]) -> SourceView:
        sources = tuple(sorted({item.source for item in telemetry}))
        label = "MIXED" if len(sources) > 1 else (sources[0] if sources else "UNKNOWN")
        return SourceView(
            label=label,
            telemetry_sources=sources,
            simulated_only=bool(sources) and all(s == "SIMULATED" for s in sources),
            hardware_claim=False,
        )

    @staticmethod
    def _faults(telemetry: tuple[TelemetryView, ...], bus_events: list[Any]) -> tuple[str, ...]:
        faults: set[str] = set()
        for item in telemetry:
            if item.health == "FAULT":
                faults.add(f"{item.vehicle_id}: telemetry FAULT")
        for event in bus_events:
            if "fault" in _text(_read(event, "kind")).casefold():
                detail = _text(_read(event, "detail"))
                if detail:
                    faults.add(detail)
        return tuple(sorted(faults))

    def _safety(self, telemetry: tuple[TelemetryView, ...], faults: tuple[str, ...]) -> SafetyView:
        source = self.safety_source
        estop = bool(_read(source, "estop", default=_call(source, "is_estop", default=False)))
        state = _text(_read(source, "safety_state", default=_read(source, "state")))
        if not state:
            reported = tuple(item.safety_state for item in telemetry if item.safety_state != "UNKNOWN")
            state = reported[0] if reported else "UNKNOWN"
        extra = _collection(_read(source, "faults"))
        all_faults = set(faults) | {
            text for item in extra if (text := _text(_health(item) if not isinstance(item, str) else item))
        }
        return SafetyView(
            estop=estop,
            safety_state=state,
            faults=tuple(sorted(all_faults)),
        )

    @staticmethod
    def _connection(
        plugins: tuple[PluginView, ...],
        vehicles: tuple[VehicleView, ...],
        safety: SafetyView,
        faults: tuple[str, ...],
        *,
        bus_available: bool = False,
    ) -> ConnectionView:
        pc = sum(1 for p in plugins if p.connected)
        vc = sum(1 for v in vehicles if v.connected)
        total = len(plugins) + len(vehicles)
        degraded = (
            any(p.health in {"DEGRADED", "FAULT"} for p in plugins)
            or any(v.health in {"DEGRADED", "FAULT"} for v in vehicles)
        )
        faulty = (
            safety.estop
            or bool(faults)
            or any(p.health == "FAULT" for p in plugins)
            or any(v.health == "FAULT" for v in vehicles)
        )
        if faulty:
            overall = "FAULT"
        elif total and (pc < len(plugins) or vc < len(vehicles) or degraded):
            overall = "DEGRADED"
        elif total:
            overall = "OK"
        else:
            overall = "UNKNOWN"
        return ConnectionView(
            plugins_connected=pc,
            plugins_total=len(plugins),
            vehicles_connected=vc,
            vehicles_total=len(vehicles),
            bus_available=bus_available,
            overall=overall,
        )


__all__ = [
    "COMMAND_ENDPOINT",
    "HAS_COMMAND_ENDPOINT",
    "SERVER_REQUIRED",
    "GCSService",
]
