"""SS Hybrid air-ground transformation state machine (software model only).

This module models the *logical* transformation state and its interlocks. It
does NOT command motors, clutches, servos or any autopilot. A physical dog
clutch may or may not be feasible; see
``docs/unification/MECHANICAL_DESIGN_REPORT.md``. No hardware validation is
claimed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ..unification.models import TransformationState, TransformationStatus


@dataclass(frozen=True)
class TransformationInputs:
    altitude_m: float
    wheels_on_ground: bool
    motor_rotating: bool
    clutch_engaged: bool
    clutch_position_confirmed: bool = True
    interlock_ok: bool = True


class TransformationStateMachine:
    """Fail-closed transformation arbiter producing typed status proposals."""

    ALLOWED = {
        TransformationState.AIR: {
            TransformationState.TRANSITION_TO_GROUND,
            TransformationState.FAULT,
        },
        TransformationState.GROUND: {
            TransformationState.TRANSITION_TO_AIR,
            TransformationState.FAULT,
        },
        TransformationState.TRANSITION_TO_GROUND: {
            TransformationState.GROUND,
            TransformationState.FAULT,
        },
        TransformationState.TRANSITION_TO_AIR: {
            TransformationState.AIR,
            TransformationState.FAULT,
        },
        TransformationState.LOCKED: {TransformationState.FAULT},
        TransformationState.FAULT: set(),
    }

    def __init__(self, uav_id: str, ground_altitude_m: float = 1.0) -> None:
        self._uav_id = uav_id
        self._ground_altitude_m = ground_altitude_m
        self._state = TransformationState.AIR
        self._reason = "initial state"

    @property
    def state(self) -> TransformationState:
        return self._state

    def status(self, at_s: float, inputs: Optional[TransformationInputs] = None) -> TransformationStatus:
        inp = inputs or TransformationInputs(
            altitude_m=0.0,
            wheels_on_ground=False,
            motor_rotating=False,
            clutch_engaged=False,
        )
        air_available = (
            not inp.clutch_engaged
            and not inp.wheels_on_ground
            and inp.altitude_m > self._ground_altitude_m
        )
        ground_available = (
            inp.clutch_engaged
            and inp.wheels_on_ground
            and not inp.motor_rotating
        )
        if self._state == TransformationState.AIR:
            ground_available = ground_available or (
                inp.wheels_on_ground and not inp.motor_rotating
            )
        return TransformationStatus(
            uav_id=self._uav_id,
            state=self._state,
            clutch_engaged=inp.clutch_engaged,
            motor_available_for_ground=ground_available and inp.interlock_ok,
            motor_available_for_air=air_available and inp.interlock_ok,
            interlock_ok=inp.interlock_ok and inp.clutch_position_confirmed,
            at_s=at_s,
            detail=self._reason,
        )

    def request(
        self, target: TransformationState, at_s: float, inputs: TransformationInputs
    ) -> tuple[bool, TransformationStatus]:
        """Request a state transition; returns (accepted, resulting status)."""
        if target not in self.ALLOWED.get(self._state, set()):
            self._reason = f"transition {self._state.value}->{target.value} not allowed"
            return False, self.status(at_s, inputs)

        if not inputs.interlock_ok or not inputs.clutch_position_confirmed:
            self._state = TransformationState.FAULT
            self._reason = "interlock or clutch position check failed"
            return False, self.status(at_s, inputs)

        if target == TransformationState.TRANSITION_TO_GROUND:
            if inputs.altitude_m > self._ground_altitude_m or inputs.motor_rotating:
                self._state = TransformationState.FAULT
                self._reason = "unsafe air-to-ground preconditions"
                return False, self.status(at_s, inputs)
        elif target == TransformationState.TRANSITION_TO_AIR:
            if not inputs.wheels_on_ground or inputs.clutch_engaged:
                self._state = TransformationState.FAULT
                self._reason = "unsafe ground-to-air preconditions"
                return False, self.status(at_s, inputs)
        elif target == TransformationState.FAULT:
            self._reason = "fault declared"
        elif target == TransformationState.LOCKED:
            self._reason = "state locked"

        self._state = target
        self._reason = f"accepted {target.value}"
        return True, self.status(at_s, inputs)
