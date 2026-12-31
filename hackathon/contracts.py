"""Shared typed message contract for the SS-HD hackathon demo.

A0 frozen interface, 2026-12-19. All modules must import these models instead
of defining parallel telemetry/command shapes. Every command receives an Ack.
"""

from __future__ import annotations

import time
from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ConnectionState(str, Enum):
    DISCONNECTED = "DISCONNECTED"
    CONNECTING = "CONNECTING"
    CONNECTED = "CONNECTED"
    DEGRADED = "DEGRADED"
    LOST = "LOST"


class OperatingMode(str, Enum):
    GROUND = "GROUND"
    FLIGHT = "FLIGHT"
    TRANSITION = "TRANSITION"
    EMERGENCY_STOP = "EMERGENCY_STOP"
    RESET = "RESET"


class MotorState(str, Enum):
    STOPPED = "STOPPED"
    IDLE = "IDLE"
    ACTIVE = "ACTIVE"
    FAULT = "FAULT"


class ClutchState(str, Enum):
    NEUTRAL = "NEUTRAL"
    GROUND = "GROUND"
    FLIGHT = "FLIGHT"
    UNKNOWN = "UNKNOWN"


class TransformationState(str, Enum):
    AIR = "AIR"
    GROUND = "GROUND"
    TRANSITION_TO_GROUND = "TRANSITION_TO_GROUND"
    TRANSITION_TO_AIR = "TRANSITION_TO_AIR"
    LOCKED = "LOCKED"
    FAULT = "FAULT"


class SafetyState(str, Enum):
    OK = "OK"
    DEGRADED = "DEGRADED"
    INTERLOCK_BLOCKED = "INTERLOCK_BLOCKED"
    FAULT = "FAULT"


class CommandKind(str, Enum):
    ARM = "ARM"
    DISARM = "DISARM"
    GROUND_MODE = "GROUND_MODE"
    FLIGHT_MODE = "FLIGHT_MODE"
    EMERGENCY_STOP = "EMERGENCY_STOP"
    RESET_SIMULATION = "RESET_SIMULATION"


class Telemetry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timestamp: float = Field(ge=0)
    connection_state: ConnectionState
    vehicle_id: str = "ss-hd-01"
    operating_mode: OperatingMode
    armed_state: bool
    x: float
    y: float
    z: float
    heading: float
    ground_speed: float = Field(ge=0)
    altitude: float = Field(ge=0)
    battery: float = Field(ge=0, le=100)
    motor_1_rpm: float = Field(ge=0)
    motor_2_rpm: float = Field(ge=0)
    motor_3_rpm: float = Field(ge=0)
    motor_4_rpm: float = Field(ge=0)
    motor_states: list[MotorState] = Field(min_length=4, max_length=4)
    clutch_state: ClutchState
    transformation_state: TransformationState
    safety_state: SafetyState
    source_type: str = "SIMULATED"

    @field_validator("timestamp")
    @classmethod
    def finite_time(cls, v: float) -> float:
        import math

        if not math.isfinite(v):
            raise ValueError("timestamp must be finite")
        return v

    @property
    def motor_rpms(self) -> list[float]:
        return [
            self.motor_1_rpm,
            self.motor_2_rpm,
            self.motor_3_rpm,
            self.motor_4_rpm,
        ]


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command_id: str
    kind: CommandKind
    issued_at: float = Field(default_factory=time.time, ge=0)
    expires_at: float = Field(default=0, ge=0)

    def is_expired(self, now_s: Optional[float] = None) -> bool:
        now = time.time() if now_s is None else now_s
        return self.expires_at > 0 and now > self.expires_at


class Ack(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command_id: str
    accepted: bool
    at_s: float = Field(default_factory=time.time, ge=0)
    reason: str = ""


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str
    at_s: float = Field(ge=0)
    kind: str
    severity: str
    detail: str
