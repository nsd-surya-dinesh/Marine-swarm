"""Construction and validation helpers for the frozen SDK envelopes.

No envelope shape is redefined here.  Every helper delegates to a concrete
model in ``ss_droneos.sdk.contracts`` and only supplies safe defaults, unique
identifiers and timestamps.
"""

from __future__ import annotations

import time
import uuid
from typing import Any, TypeVar

from pydantic import BaseModel

from ss_droneos.sdk.contracts import (
    SCHEMA_VERSION,
    AckEnvelope,
    AckStatus,
    CommandEnvelope,
    CommandSource,
    DomainKind,
    DomainMode,
    EventEnvelope,
    HealthEnvelope,
    HealthStatus,
    TelemetryEnvelope,
    TelemetrySource,
)

M = TypeVar("M", bound=BaseModel)


def new_event_id() -> str:
    """Generate a unique, opaque event identifier."""
    return uuid.uuid4().hex


def ensure_schema(envelope: BaseModel) -> None:
    """Reject any envelope whose ``schema_version`` is not the frozen one."""
    version = getattr(envelope, "schema_version", None)
    if version != SCHEMA_VERSION:
        raise ValueError(
            f"unsupported schema_version {version!r}; expected {SCHEMA_VERSION!r}"
        )


def from_dict(model: type[M], data: dict[str, Any]) -> M:
    """Validate a mapping into a frozen envelope and check its schema."""
    if not isinstance(data, dict):
        raise ValueError("envelope payload must be a mapping")
    envelope = model.model_validate(data)
    ensure_schema(envelope)
    return envelope


def make_event(
    kind: str,
    detail: str = "",
    *,
    severity: str = "INFO",
    source: str = "SYSTEM",
    event_id: str | None = None,
    at_s: float | None = None,
) -> EventEnvelope:
    return EventEnvelope(
        event_id=event_id or new_event_id(),
        at_s=time.time() if at_s is None else at_s,
        kind=str(kind),
        severity=str(severity),
        detail=str(detail),
        source=str(source),
    )


def make_health(
    component: str,
    status: HealthStatus = HealthStatus.OK,
    *,
    detail: str = "",
    at_s: float | None = None,
) -> HealthEnvelope:
    return HealthEnvelope(
        component=str(component),
        status=status,
        at_s=time.time() if at_s is None else at_s,
        detail=str(detail),
    )


def make_command(
    command_id: str,
    kind: str,
    source: CommandSource = CommandSource.SYSTEM,
    *,
    target_vehicle_id: str = "",
    target_domain: DomainKind = DomainKind.UNKNOWN,
    payload: dict[str, Any] | None = None,
    issued_at: float | None = None,
    expires_at: float = 0.0,
) -> CommandEnvelope:
    return CommandEnvelope(
        command_id=str(command_id),
        kind=str(kind),
        source=source,
        target_vehicle_id=str(target_vehicle_id),
        target_domain=target_domain,
        issued_at=time.time() if issued_at is None else issued_at,
        expires_at=expires_at,
        payload=dict(payload or {}),
    )


def make_ack(
    command_id: str,
    status: AckStatus,
    *,
    accepted: bool | None = None,
    reason: str = "",
    source: CommandSource = CommandSource.SYSTEM,
    at_s: float | None = None,
) -> AckEnvelope:
    if accepted is None:
        accepted = status is AckStatus.ACCEPTED
    return AckEnvelope(
        command_id=str(command_id),
        accepted=accepted,
        status=status,
        at_s=time.time() if at_s is None else at_s,
        reason=str(reason),
        source=source,
    )


def make_telemetry(
    vehicle_id: str,
    domain: DomainKind,
    source: TelemetrySource = TelemetrySource.SIMULATED,
    *,
    operating_mode: DomainMode = DomainMode.UNKNOWN,
    health: HealthStatus = HealthStatus.UNKNOWN,
    timestamp: float | None = None,
    **fields: Any,
) -> TelemetryEnvelope:
    """Build telemetry from named contract fields.

    Unknown keyword arguments are rejected so a typo cannot silently create a
    domain-specific parallel field.  Extra domain data must ride in ``payload``.
    """
    known = set(TelemetryEnvelope.model_fields)
    unexpected = sorted(set(fields) - known)
    if unexpected:
        raise ValueError(f"unknown telemetry fields: {', '.join(unexpected)}")
    reserved = {"vehicle_id", "domain", "source", "operating_mode", "health", "timestamp", "schema_version"}
    collision = sorted(set(fields) & reserved)
    if collision:
        raise ValueError(f"telemetry fields supplied twice: {', '.join(collision)}")

    values: dict[str, Any] = dict(fields)
    values.update(
        {
            "vehicle_id": str(vehicle_id),
            "domain": domain,
            "source": source,
            "operating_mode": operating_mode,
            "health": health,
            "timestamp": time.time() if timestamp is None else timestamp,
        }
    )
    envelope = TelemetryEnvelope.model_validate(values)
    ensure_schema(envelope)
    return envelope
