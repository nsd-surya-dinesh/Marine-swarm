"""Marine Domain event taxonomy and deterministic event bus.

All events are software events and are bridged to the frozen-contract
``EventEnvelope`` on publication.  No event is presented as a physical sensor
or hardware measurement.
"""

from __future__ import annotations

import uuid
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from ss_droneos.sdk.contracts import EventEnvelope


class MarineEventKind(str, Enum):
    VEHICLE_REGISTERED = "VEHICLE_REGISTERED"
    VEHICLE_STATE = "VEHICLE_STATE"
    DRIVER_LIFECYCLE = "DRIVER_LIFECYCLE"
    SENSOR_FAULT = "SENSOR_FAULT"
    ACTUATOR_REJECTED = "ACTUATOR_REJECTED"
    MISSION_TRANSITION = "MISSION_TRANSITION"
    SAFETY_ALARM = "SAFETY_ALARM"
    LINK_STATE = "LINK_STATE"
    MESSAGE_DELIVERED = "MESSAGE_DELIVERED"
    MESSAGE_DROPPED = "MESSAGE_DROPPED"
    SECURITY_REJECTED = "SECURITY_REJECTED"
    CONFIG_VALIDATED = "CONFIG_VALIDATED"
    GCS_CONNECTION = "GCS_CONNECTION"
    RECOVERY = "RECOVERY"


@dataclass(frozen=True)
class MarineEvent:
    kind: MarineEventKind
    at_s: float = 0.0
    vehicle_id: str = ""
    source: str = "MARINE_DOMAIN"
    severity: str = "INFO"
    detail: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex)

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", MarineEventKind(self.kind))

    def to_frozen_event(self) -> EventEnvelope:
        return EventEnvelope(
            event_id=self.event_id,
            at_s=float(self.at_s),
            kind=f"marine.{self.kind.value.lower()}",
            severity=str(self.severity),
            detail=self.detail or self.kind.value,
            source=self.source,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "kind": self.kind.value,
            "at_s": self.at_s,
            "vehicle_id": self.vehicle_id,
            "source": self.source,
            "severity": self.severity,
            "detail": self.detail,
            "payload": dict(self.payload),
            "simulated": True,
        }


class MarineEventBus:
    """Bounded synchronous event bus with frozen-contract bridge."""

    def __init__(self, *, max_history: int = 512, bridge: Any = None) -> None:
        if max_history < 1:
            raise ValueError("max_history must be >= 1")
        self._history: deque[MarineEvent] = deque(maxlen=max_history)
        self._handlers: dict[MarineEventKind, list[Callable[[MarineEvent], None]]] = {}
        self._bridge = bridge

    def set_bridge(self, bridge: Any) -> None:
        self._bridge = bridge

    def subscribe(
        self, kind: MarineEventKind | str, handler: Callable[[MarineEvent], None]
    ) -> Callable[[MarineEvent], None]:
        key = MarineEventKind(kind)
        if not callable(handler):
            raise ValueError("handler must be callable")
        self._handlers.setdefault(key, []).append(handler)
        return handler

    def publish(self, event: MarineEvent) -> int:
        """Record first, dispatch handlers, then bridge (handler faults isolated)."""

        event = MarineEvent(
            kind=event.kind, at_s=event.at_s, vehicle_id=event.vehicle_id,
            source=event.source, severity=event.severity, detail=event.detail,
            payload=dict(event.payload), event_id=event.event_id,
        )
        self._history.append(event)
        delivered = 0
        for handler in tuple(self._handlers.get(event.kind, ())):
            try:
                handler(event)
                delivered += 1
            except Exception:
                # Handler isolation: never block a safety/mission event.
                pass
        if self._bridge is not None:
            publish = getattr(self._bridge, "publish", None)
            if callable(publish):
                try:
                    publish(f"marine.{event.kind.value.lower()}", event.to_frozen_event())
                except Exception:
                    pass
        return delivered

    def emit(
        self,
        kind: MarineEventKind | str,
        *,
        at_s: float = 0.0,
        vehicle_id: str = "",
        detail: str = "",
        severity: str = "INFO",
        source: str = "MARINE_DOMAIN",
        payload: dict[str, Any] | None = None,
    ) -> MarineEvent:
        event = MarineEvent(
            kind=kind, at_s=at_s, vehicle_id=vehicle_id, source=source,
            severity=severity, detail=detail, payload=dict(payload or {}),
        )
        self.publish(event)
        return event

    def history(self, kind: MarineEventKind | str | None = None) -> tuple[MarineEvent, ...]:
        if kind is None:
            return tuple(self._history)
        wanted = MarineEventKind(kind)
        return tuple(item for item in self._history if item.kind is wanted)

    def clear(self) -> None:
        self._history.clear()
        self._handlers.clear()

    def diagnostics(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        for item in self._history:
            counts[item.kind.value] = counts.get(item.kind.value, 0) + 1
        return {"simulated": True, "history_size": len(self._history), "counts": counts}


__all__ = ["MarineEvent", "MarineEventBus", "MarineEventKind"]
