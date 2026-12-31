"""Versioned common data contracts for the unified SS Drone OS architecture.

All positions are local ENU metres, timestamps are Unix seconds, energy is
watt-hours, distances are metres and speeds are metres per second. Models are
Pydantic v2 and serialise deterministically with ``model_dump(mode='json')``.

This module imports only from existing core/CV model modules so it introduces
no circular dependency. It contains no commands and no HAL reference.
"""

from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ..core.models import Vec3
from ..cv.models import VisualEvent


class SchemaVersion(str, Enum):
    V1 = "1.0"


class MissionTask(BaseModel):
    model_config = ConfigDict(frozen=True)

    schema_version: SchemaVersion = SchemaVersion.V1
    task_id: str
    poi_id: str
    position_enu: Vec3
    priority: int = Field(ge=1, le=10)
    urgent: bool = False
    required_visits: int = Field(default=1, ge=1)
    created_at_s: float = Field(ge=0)
    source: str = "mission"  # mission | cv | scenario

    @field_validator("created_at_s")
    @classmethod
    def finite_time(cls, v: float) -> float:
        import math

        if not math.isfinite(v):
            raise ValueError("timestamp must be finite")
        return v


class MissionAssignment(BaseModel):
    model_config = ConfigDict(frozen=True)

    schema_version: SchemaVersion = SchemaVersion.V1
    uav_id: str
    task_id: str
    score: float = Field(ge=0.0)
    feasible: bool
    reason: str = ""
    assigned_at_s: float = Field(ge=0)


class LinkState(BaseModel):
    model_config = ConfigDict(frozen=True)

    schema_version: SchemaVersion = SchemaVersion.V1
    node_a: str
    node_b: str
    distance_m: float = Field(ge=0)
    margin_db: float
    success_probability: float = Field(ge=0.0, le=1.0)
    etx: float = Field(gt=0)
    measured_at_s: float = Field(ge=0)


class NetworkTopology(BaseModel):
    model_config = ConfigDict(frozen=True)

    schema_version: SchemaVersion = SchemaVersion.V1
    nodes: tuple[str, ...]
    links: tuple[LinkState, ...]
    connected_components: tuple[tuple[str, ...], ...]
    base_id: str = "base"
    generated_at_s: float = Field(ge=0)

    @property
    def partitioned(self) -> bool:
        return len(self.connected_components) > 1


class SafetyEvent(BaseModel):
    model_config = ConfigDict(frozen=True)

    schema_version: SchemaVersion = SchemaVersion.V1
    event_id: str
    kind: str
    severity: str
    detail: str
    at_s: float = Field(ge=0)
    source: str = "safety-kernel"


class RelayState(BaseModel):
    model_config = ConfigDict(frozen=True)

    schema_version: SchemaVersion = SchemaVersion.V1
    relay_id: str
    phase: str
    target: Optional[Vec3] = None
    disconnected_nodes: tuple[str, ...] = ()
    recovery_time_s: Optional[float] = None
    at_s: float = Field(ge=0)


class TransformationState(str, Enum):
    """SS Hybrid air-ground transformation states (software model only)."""

    AIR = "AIR"
    GROUND = "GROUND"
    TRANSITION_TO_GROUND = "TRANSITION_TO_GROUND"
    TRANSITION_TO_AIR = "TRANSITION_TO_AIR"
    LOCKED = "LOCKED"
    FAULT = "FAULT"


class TransformationStatus(BaseModel):
    model_config = ConfigDict(frozen=True)

    schema_version: SchemaVersion = SchemaVersion.V1
    uav_id: str
    state: TransformationState
    clutch_engaged: bool
    motor_available_for_ground: bool
    motor_available_for_air: bool
    interlock_ok: bool
    at_s: float = Field(ge=0)
    detail: str = ""


class SimulationState(BaseModel):
    model_config = ConfigDict(frozen=True)

    schema_version: SchemaVersion = SchemaVersion.V1
    simulator: str
    running: bool
    time_s: float = Field(ge=0)
    uav_count: int = Field(ge=0)
    failure_injected: bool = False
    note: str = ""


class UnifiedCVEvent(BaseModel):
    """CV event wrapper carrying provenance and integration decision."""

    model_config = ConfigDict(frozen=True)

    schema_version: SchemaVersion = SchemaVersion.V1
    event: VisualEvent
    proposed_task_id: Optional[str] = None
    integration_decision: str = "PENDING"  # PENDING | ACCEPTED | REJECTED
    reason: str = ""
