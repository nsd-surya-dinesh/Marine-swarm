"""Unified Ground Control Station status aggregation.

This is a *pure*, read-only status aggregator.  It combines evidence that the
rest of the system has already measured (fleet telemetry, metrics, mesh,
relays, mission progress and visual-intelligence events) into one deterministic,
JSON-serialisable snapshot.  It deliberately:

* issues **no** flight commands and imports no command/HAL-command modules;
* starts no server and opens no network connection;
* does not duplicate the CV dashboard UI -- it reuses that dashboard's
  provenance tag mapping and only emits structured status data.

Every input is optional and duck-typed, so simple fakes work as well as the
real ``FleetState``/``MetricsCollector``/``MeshNetwork``/``RelayManager``/
``MissionController`` objects.  Where evidence does not exist the snapshot
uses ``None`` or an explicit label such as ``NOT IMPLEMENTED`` rather than a
plausible-looking invented value.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional

from ..unification.models import TransformationState
from .cv_dashboard import SOURCE_TAG

SCHEMA_VERSION = "1.0"
NOT_IMPLEMENTED = "NOT IMPLEMENTED"
UNKNOWN_SOURCE = "[UNKNOWN_SOURCE]"

_AIRBORNE_MODES = frozenset({"takeoff", "flying", "hold", "rtl"})
_ACTIVE_MODES = frozenset({"standby", "armed", "takeoff", "flying", "hold", "rtl", "landing"})


# ---------------------------------------------------------------------------
# Small defensive helpers (real objects and simple fakes behave identically)
# ---------------------------------------------------------------------------


def _resolve(obj: Any, name: str, *args: Any, default: Any = None) -> Any:
    """Read a field or call a zero/many-argument method, tolerating fakes."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        value = obj.get(name, default)
    else:
        value = getattr(obj, name, default)
    if callable(value) and not isinstance(value, Enum):
        try:
            return value(*args)
        except Exception:
            return default
    return value


def _enum_value(value: Any) -> Any:
    return value.value if isinstance(value, Enum) else value


def _rounded(value: Any, digits: int = 3) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, digits) if math.isfinite(number) else None


def _count(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _collection(value: Any) -> list[Any]:
    """Return a list from a collection, a pydantic model or a single item."""
    if value is None:
        return []
    if isinstance(value, dict):
        return list(value.values())
    if hasattr(value, "model_dump") or isinstance(value, (str, bytes)):
        return [value]
    try:
        return list(value)
    except TypeError:
        return [value]


def _source_label(source: Any) -> str:
    key = _enum_value(source)
    return SOURCE_TAG.get(str(key), UNKNOWN_SOURCE) if key is not None else UNKNOWN_SOURCE


def _vec_dict(value: Any) -> Optional[dict[str, float]]:
    if value is None:
        return None
    converted = value if isinstance(value, dict) else _resolve(value, "to_dict", default=None)
    if isinstance(converted, dict):
        return {axis: _rounded(converted.get(axis)) for axis in ("e", "n", "u")}
    return None


def _clean(value: Any) -> Any:
    """Normalise for strict canonical JSON: sorted keys, finite floats only."""
    if isinstance(value, Enum):
        return _clean(value.value)
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return round(value, 4) if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (set, frozenset)):
        return [_clean(v) for v in sorted(value, key=str)]
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if hasattr(value, "model_dump"):
        return _clean(value.model_dump(mode="json"))
    if hasattr(value, "to_dict"):
        return _clean(value.to_dict())
    return str(value)


# ---------------------------------------------------------------------------
# Section builders
# ---------------------------------------------------------------------------


def _fleet_section(fleet: Any, mission: Any, metrics: Any) -> dict[str, Any]:
    uav_map = _resolve(fleet, "uavs", default=None)
    if isinstance(uav_map, dict):
        pairs = sorted(uav_map.items(), key=lambda item: str(item[0]))
    else:
        ids = sorted(str(uid) for uid in _collection(_resolve(fleet, "uav_ids", default=[])))
        pairs = [(uid, _resolve(fleet, "uav", uid, default=None)) for uid in ids]

    rows: list[dict[str, Any]] = []
    for uav_id, uav in pairs:
        mode = _enum_value(_resolve(uav, "mode", default=None))
        battery = _resolve(uav, "battery", default=None)
        pct = _rounded(_resolve(battery, "pct", default=None))
        if pct is None:
            pct = _rounded(_resolve(uav, "battery_pct", default=None))
        link = _rounded(_resolve(uav, "link_quality", default=None))
        route = bool(_resolve(uav, "route_to_base", default=False))
        outage = bool(_resolve(uav, "link_outage", default=False))
        charging = bool(_resolve(uav, "charging", default=False))
        fault = _resolve(uav, "fault_reason", default=None)

        if mode == "fault" or fault:
            health = "FAULT"
        elif outage or not route or (link is not None and link < 0.35):
            health = "DEGRADED"
        elif charging:
            health = "CHARGING"
        else:
            health = "OK"

        rows.append(
            {
                "uav_id": str(uav_id),
                "mode": str(mode) if mode is not None else "UNKNOWN",
                "armed": bool(_resolve(uav, "armed", default=False)),
                "health": health,
                "battery_pct": pct,
                "link_quality": link,
                "route_to_base": route,
                "link_outage": outage,
                "charging": charging,
                "assigned_poi": _resolve(uav, "assigned_poi", default=None),
                "fault_reason": fault,
            }
        )

    assignments = _resolve(mission, "assignments", default=None)
    assignment_rows = (
        {str(uid): poi for uid, poi in sorted(assignments.items(), key=lambda item: str(item[0]))}
        if isinstance(assignments, dict)
        else {row["uav_id"]: row["assigned_poi"] for row in rows if row["assigned_poi"] is not None}
    )

    health_counts: dict[str, int] = {}
    for row in rows:
        health_counts[row["health"]] = health_counts.get(row["health"], 0) + 1

    battery_wh = _rounded(_resolve(fleet, "total_battery_wh", default=None))
    consumed_wh = _rounded(_resolve(metrics, "battery_consumed_wh", default=None))
    if consumed_wh is None:
        consumed_wh = _rounded(_resolve(fleet, "battery_consumed_wh", default=None))

    return {
        "active_uavs": len(rows),
        "airborne_uavs": sum(1 for row in rows if row["mode"] in _AIRBORNE_MODES),
        "health_counts": {k: health_counts[k] for k in sorted(health_counts)},
        "active_count": sum(1 for row in rows if row["mode"] in _ACTIVE_MODES),
        "battery_total_wh": battery_wh,
        "battery_consumed_wh": consumed_wh,
        "assignments": assignment_rows,
        # Keyed by UAV id (like FleetState.snapshot), inserted in sorted order.
        "uavs": {row["uav_id"]: row for row in rows},
    }


def _mission_section(fleet: Any, mission: Any, metrics: Any) -> dict[str, Any]:
    status = _enum_value(_resolve(mission, "status", default=None))
    coverage = _resolve(mission, "coverage_pct", default=None)
    if coverage is None:
        coverage = _resolve(metrics, "coverage_pct", default=None)
    completion = _resolve(mission, "completion_pct", default=None)
    if completion is None:
        completion = _resolve(metrics, "mission_completion_pct", default=None)

    pois = _resolve(fleet, "pois", default=None)
    observed = _resolve(mission, "observed", default=None)
    observations = _resolve(mission, "observation_events", default=None)

    return {
        "status": str(status) if status is not None else "UNKNOWN",
        "mission_id": _resolve(mission, "mission_id", default=_resolve(_resolve(mission, "mission", default=None), "id", default=None)),
        "coverage_pct": _rounded(coverage),
        "completion_pct": _rounded(completion),
        "pois_total": len(pois) if hasattr(pois, "__len__") else None,
        "pois_observed": len(observed) if hasattr(observed, "__len__") else None,
        "observations": len(observations) if hasattr(observations, "__len__") else None,
        "abort_reason": _resolve(mission, "abort_reason", default="") or "",
    }


def _route_quality(bottleneck: Optional[float], reachable: bool) -> str:
    if not reachable:
        return "UNREACHABLE"
    if bottleneck is None:
        return "UNKNOWN"
    if bottleneck >= 0.7:
        return "GOOD"
    if bottleneck >= 0.35:
        return "FAIR"
    return "POOR"


def _mesh_section(mesh: Any, fleet: Any, metrics: Any) -> dict[str, Any]:
    summary = _resolve(mesh, "summary", default=None)
    if not isinstance(summary, dict):
        summary = {}

    base_id = str(_resolve(mesh, "base_id", default="base"))
    uav_map = _resolve(fleet, "uavs", default=None)
    uav_ids = sorted(str(uid) for uid in (uav_map if isinstance(uav_map, dict) else {}))

    routes: list[dict[str, Any]] = []
    for uid in uav_ids:
        connected = _resolve(mesh, "connected", uid, default=None)
        route = _resolve(mesh, "route", uid, base_id, default=None)
        reachable = bool(_resolve(route, "reachable", default=False))
        bottleneck = _rounded(_resolve(route, "bottleneck_p", default=None))
        path = _collection(_resolve(route, "path", default=None))
        routes.append(
            {
                "uav_id": uid,
                "connected": bool(connected) if connected is not None else reachable,
                "reachable": reachable,
                "quality": _route_quality(bottleneck, reachable),
                "bottleneck_p": bottleneck,
                "etx": _rounded(_resolve(route, "etx", default=None)),
                "hops": _count(_resolve(route, "hops", default=0)),
                "path": [str(node) for node in path],
            }
        )

    latency = summary.get("latency")
    if not isinstance(latency, dict):
        latency = {}
    pdr = summary.get("pdr")
    if pdr is None:
        pdr = _resolve(metrics, "packet_delivery_ratio", default=None)

    return {
        "nodes": _count(summary.get("nodes", 0)),
        "healthy_nodes": _count(summary.get("healthy_nodes", 0)),
        "base_id": base_id,
        "connected_uavs": sum(1 for route in routes if route["connected"]),
        "total_uavs": len(routes),
        "pdr": _rounded(pdr, 4),
        "latency_mean_s": _rounded(latency.get("mean_s")),
        "latency_p95_s": _rounded(latency.get("p95_s")),
        "queued_packets": _count(summary.get("queued_packets", 0)),
        "dropped_packets": _count(summary.get("ttl_drops", 0))
        + _count(summary.get("no_route_drops", 0)),
        "routes": routes,
    }


def _relay_section(relays: Any) -> dict[str, Any]:
    summary = _resolve(relays, "summary", default=None)
    if not isinstance(summary, dict):
        summary = {}
    handoff = summary.get("handoff")
    if not isinstance(handoff, dict):
        handoff = {}
    recovery = _collection(summary.get("recovery_times_s", []))

    target = _vec_dict(handoff.get("target")) if handoff else None
    return {
        "relay_ids": sorted(str(r) for r in _collection(_resolve(relays, "relay_ids", default=[]))),
        "has_handoff": bool(handoff) or bool(_resolve(relays, "has_handoff", default=False)),
        "phase": str(handoff.get("phase", "IDLE")) if handoff else "IDLE",
        "active_relay": handoff.get("relay_id"),
        "backup_relay": handoff.get("backup"),
        "target": target,
        "mean_recovery_s": _rounded(summary.get("mean_recovery_s")),
        "recovery_count": len(recovery),
    }


def _cv_section(cv_events: Any, cv_health: Any) -> dict[str, Any]:
    events = _collection(
        cv_events.events() if callable(getattr(cv_events, "events", None)) else cv_events
    )

    by_type: dict[str, int] = {}
    by_source: dict[str, int] = {}
    by_validation: dict[str, int] = {}
    by_review: dict[str, int] = {}
    recent: list[dict[str, Any]] = []

    def bump(store: dict[str, int], key: Any) -> None:
        label = str(_enum_value(key)) if key is not None else "UNKNOWN"
        store[label] = store.get(label, 0) + 1

    for event in events:
        source = _resolve(event, "source_type", default=None)
        event_type = _enum_value(_resolve(event, "event_type", default=None))
        by_type_data = str(event_type) if event_type is not None else "UNKNOWN"
        by_type[by_type_data] = by_type.get(by_type_data, 0) + 1
        bump(by_source, source)
        bump(by_validation, _resolve(event, "validation_status", default=None))
        bump(by_review, _resolve(event, "operator_review_status", default=None))
        recent.append(
            {
                "event_id": str(_resolve(event, "event_id", default="")),
                "event_type": by_type_data,
                "source_type": str(_enum_value(source)) if source is not None else "UNKNOWN",
                "provenance": _source_label(source),
                "vehicle_id": _resolve(event, "vehicle_id", default=None),
                "confidence": _rounded(_resolve(event, "confidence", default=None)),
                "validation_status": _enum_value(
                    _resolve(event, "validation_status", default=None)
                ),
                "review_status": _enum_value(
                    _resolve(event, "operator_review_status", default=None)
                ),
                "capture_timestamp": _rounded(
                    _resolve(event, "capture_timestamp", default=None)
                ),
            }
        )

    recent.sort(key=lambda row: (row["event_id"], row["source_type"]))

    health_source = _resolve(cv_health, "source_type", default=None)
    health = {
        "available": cv_health is not None,
        "source_type": str(_enum_value(health_source)) if health_source is not None else None,
        "provenance": _source_label(health_source) if cv_health is not None else "NOT AVAILABLE",
        "camera_ok": bool(_resolve(cv_health, "camera_ok", default=False)),
        "inference_ok": bool(_resolve(cv_health, "inference_ok", default=False)),
        "frames_captured": _count(_resolve(cv_health, "frames_captured", default=0)),
        "frames_processed": _count(_resolve(cv_health, "frames_processed", default=0)),
        "frames_dropped": _count(_resolve(cv_health, "frames_dropped", default=0)),
        "events_emitted": _count(_resolve(cv_health, "events_emitted", default=0)),
        "model_version": str(_resolve(cv_health, "model_version", default="none")),
    }

    return {
        "event_count": len(recent),
        "by_event_type": {k: by_type[k] for k in sorted(by_type)},
        "by_source_type": {k: by_source[k] for k in sorted(by_source)},
        "provenance": {k: _source_label(k) for k in sorted(by_source)},
        "by_validation_status": {k: by_validation[k] for k in sorted(by_validation)},
        "by_review_status": {k: by_review[k] for k in sorted(by_review)},
        "events": recent,
        "health": health,
    }


def _transformation_section(transformation: Any) -> dict[str, Any]:
    state = _enum_value(_resolve(transformation, "state", default=None))
    if transformation is None or state is None or str(state) in {"", "NONE", NOT_IMPLEMENTED}:
        return {
            "status": NOT_IMPLEMENTED,
            "implemented": False,
            "available_states": sorted(item.value for item in TransformationState),
            "detail": (
                "Hybrid air-ground transformation is a software model only; "
                "no live transformation controller is integrated."
            ),
        }
    return {
        "status": str(state),
        "implemented": True,
        "uav_id": _resolve(transformation, "uav_id", default=None),
        "clutch_engaged": bool(_resolve(transformation, "clutch_engaged", default=False)),
        "motor_available_for_ground": bool(
            _resolve(transformation, "motor_available_for_ground", default=False)
        ),
        "motor_available_for_air": bool(
            _resolve(transformation, "motor_available_for_air", default=False)
        ),
        "interlock_ok": bool(_resolve(transformation, "interlock_ok", default=False)),
        "at_s": _rounded(_resolve(transformation, "at_s", default=None)),
        "detail": str(_resolve(transformation, "detail", default="") or ""),
    }


def _backend_label(hal: Any, app: Any = None) -> str:
    """Describe the active backend without importing the CLI module."""
    if bool(_resolve(hal, "is_simulated", default=False)):
        return "SIMULATION (pure Python; not SITL, not hardware)"
    backend = str(_resolve(hal, "backend_name", default="unknown"))
    backend_cfg = _resolve(_resolve(app, "backend", default=None), "mavlink", default=None)
    if bool(_resolve(backend_cfg, "sitl", default=False)):
        return f"{backend.upper()} SITL (virtual autopilot; no hardware)"
    return "HARDWARE LINK (flight disabled; hardware not tested)"


def _simulation_section(
    hal: Any,
    app: Any,
    fleet: Any,
    now_s: float,
    backend_label: Optional[str],
    running: Optional[bool],
) -> dict[str, Any]:
    simulated = bool(_resolve(hal, "is_simulated", default=False))
    uav_map = _resolve(fleet, "uavs", default=None)
    return {
        "label": backend_label or _backend_label(hal, app),
        "backend": str(_resolve(hal, "backend_name", default="unknown")),
        "is_simulated": simulated,
        "running": bool(running) if running is not None else simulated,
        "time_s": _rounded(now_s),
        "uav_count": len(uav_map) if hasattr(uav_map, "__len__") else 0,
    }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UnifiedGCSState:
    """A frozen snapshot; section dictionaries are never mutated after build."""

    schema_version: str
    generated_at_s: float
    fleet: dict[str, Any]
    mission: dict[str, Any]
    mesh: dict[str, Any]
    relays: dict[str, Any]
    cv: dict[str, Any]
    transformation: dict[str, Any]
    simulation: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "generated_at_s": self.generated_at_s,
            "fleet": self.fleet,
            "mission": self.mission,
            "mesh": self.mesh,
            "relays": self.relays,
            "cv": self.cv,
            "transformation": self.transformation,
            "simulation": self.simulation,
        }


def build_unified_state(
    *,
    fleet: Any = None,
    metrics: Any = None,
    mesh: Any = None,
    relays: Any = None,
    mission: Any = None,
    cv_events: Any = None,
    cv_health: Any = None,
    hal: Any = None,
    app: Any = None,
    transformation: Any = None,
    now_s: float = 0.0,
    backend_label: Optional[str] = None,
    simulation_running: Optional[bool] = None,
) -> UnifiedGCSState:
    """Aggregate current status into a single, deterministic snapshot.

    No argument is required.  All values are read-only observations; passing a
    ``MetricsSnapshot`` or its ``to_dict()`` output is equally valid.
    """
    generated = now_s if now_s is not None else _resolve(metrics, "time_s", default=0.0)
    return UnifiedGCSState(
        schema_version=SCHEMA_VERSION,
        generated_at_s=_round_or_zero(generated),
        fleet=_fleet_section(fleet, mission, metrics),
        mission=_mission_section(fleet, mission, metrics),
        mesh=_mesh_section(mesh, fleet, metrics),
        relays=_relay_section(relays),
        cv=_cv_section(cv_events, cv_health),
        transformation=_transformation_section(transformation),
        simulation=_simulation_section(
            hal, app, fleet, generated, backend_label, simulation_running
        ),
    )


def _round_or_zero(value: Any) -> float:
    rounded = _rounded(value)
    return 0.0 if rounded is None else rounded


def to_json(state: UnifiedGCSState, *, indent: Optional[int] = None) -> str:
    """Serialise canonically: sorted keys, compact separators, strict floats."""
    if indent is not None:
        return json.dumps(_clean(state.to_dict()), sort_keys=True, indent=indent, allow_nan=False)
    return json.dumps(
        _clean(state.to_dict()), sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def render_state(state: UnifiedGCSState) -> str:
    """Render the snapshot as canonical JSON (status data only, no UI markup)."""
    return to_json(state)


def render_unified_state(**kwargs: Any) -> str:
    """Convenience entry point: build and render in one call."""
    return render_state(build_unified_state(**kwargs))
