"""Deterministic in-process simulator for the SS-HD hackathon GCS demo.

Every value produced here is explicitly SIMULATED.  There is no hardware
access, no Webots runtime and no network I/O.  The simulator is a small,
bounded state machine with fixed-step kinematics, so identical inputs always
produce identical telemetry.

The public surface used by :mod:`hackathon.server` is intentionally small:

    Simulator().apply(command) -> Ack
    Simulator().step(dt_s, now_s) -> None
    Simulator().telemetry(now_s) -> Telemetry
    Simulator().set_link(state_string) -> None
    Simulator().drain_events() -> list[Event]
"""

from __future__ import annotations

import math
import time
from typing import Optional

from .contracts import (
    Ack,
    ClutchState,
    Command,
    CommandKind,
    ConnectionState,
    Event,
    MotorState,
    OperatingMode,
    SafetyState,
    Telemetry,
    TransformationState,
)

__all__ = ["Simulator"]

# Bounded dynamics constants (no physics claims; purely reproducible motion).
_MAX_DT_S = 1.0
_TRANSITION_S = 1.0
_IDLE_RPM = 600.0
_HOVER_RPM = 3200.0
_RPM_RATE = 9000.0          # rpm/s
_SPEED_RATE = 2.0           # m/s^2
_TURN_RATE = 0.15           # rad/s
_CLIMB_RATE = 3.0           # m/s
_CRUISE_SPEED = 4.0         # m/s
_CRUISE_ALTITUDE = 12.0     # m
_MAX_EVENTS = 200

_LINK_ALIASES = {
    "ONLINE": "CONNECTED",
    "OFFLINE": "DISCONNECTED",
    "OK": "CONNECTED",
}


class Simulator:
    """Fully simulated SS-HD vehicle with a bounded command/state machine.

    ``seed`` is accepted for API compatibility but is not used: the simulator
    contains no randomness, which keeps replays byte-for-byte reproducible.
    """

    def __init__(self, seed: Optional[int] = None) -> None:
        self._seed = seed  # documented no-op; see class docstring
        self._now_s = 0.0
        self._seq = 0
        self._events: list[Event] = []
        self._reset_state()

    # -- initial state -----------------------------------------------------

    def _reset_state(self) -> None:
        """Restore every simulated field to its initial value."""
        self._connection_state = ConnectionState.CONNECTED
        self._operating_mode = OperatingMode.GROUND
        self._armed = False
        self._x = 0.0
        self._y = 0.0
        self._z = 0.0
        self._heading = 0.0
        self._ground_speed = 0.0
        self._altitude = 0.0
        self._battery = 100.0
        self._rpms = [0.0, 0.0, 0.0, 0.0]
        self._motor_states = [MotorState.STOPPED] * 4
        self._clutch_state = ClutchState.GROUND
        self._transformation_state = TransformationState.GROUND
        self._safety_state = SafetyState.OK
        self._transition_target: Optional[OperatingMode] = None
        self._transition_remaining = 0.0
        self._interlock_blocked = False

    # -- events ------------------------------------------------------------

    def _emit(self, kind: str, severity: str, detail: str) -> Event:
        self._seq += 1
        event = Event(
            event_id=f"sim-{self._seq:06d}",
            at_s=max(0.0, self._now_s),
            kind=kind,
            severity=severity,
            detail=detail,
        )
        self._events.append(event)
        if len(self._events) > _MAX_EVENTS:
            self._events.pop(0)
        return event

    def drain_events(self) -> list[Event]:
        """Return all pending simulated events and clear the queue."""
        drained = self._events
        self._events = []
        return drained

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _clamp_dt(dt_s: float) -> float:
        try:
            dt = float(dt_s)
        except (TypeError, ValueError):
            return 0.0
        if not math.isfinite(dt) or dt <= 0.0:
            return 0.0
        return min(dt, _MAX_DT_S)

    def _ack(self, cmd: Command, accepted: bool, reason: str = "") -> Ack:
        # at_s uses wall time, matching the contract default and the GCS log.
        self._apply_link_safety()
        return Ack(
            command_id=cmd.command_id,
            accepted=accepted,
            reason=reason,
        )

    def _reject(self, cmd: Command, reason: str) -> Ack:
        self._emit("command", "WARN", f"{cmd.kind.value}: {reason}")
        return self._ack(cmd, False, reason)

    def _is_expired(self, cmd: Command) -> bool:
        """Honour expiry on whichever clock the command was authored with.

        GCS commands carry wall-clock (epoch) timestamps, while locally
        authored commands may use the simulation clock exposed by ``step``.
        """
        if cmd.expires_at <= 0:
            return False
        if cmd.issued_at <= self._now_s:
            return cmd.is_expired(self._now_s)
        return cmd.is_expired()

    def _apply_link_safety(self) -> None:
        if self._operating_mode is OperatingMode.EMERGENCY_STOP:
            self._safety_state = SafetyState.FAULT
        elif self._connection_state is ConnectionState.LOST:
            self._safety_state = SafetyState.DEGRADED
        elif self._interlock_blocked:
            self._safety_state = SafetyState.INTERLOCK_BLOCKED
        else:
            self._safety_state = SafetyState.OK

    def _begin_transition(self, target: OperatingMode) -> None:
        self._transition_target = target
        self._transition_remaining = _TRANSITION_S
        self._operating_mode = OperatingMode.TRANSITION
        self._clutch_state = ClutchState.UNKNOWN
        self._transformation_state = (
            TransformationState.TRANSITION_TO_AIR
            if target is OperatingMode.FLIGHT
            else TransformationState.TRANSITION_TO_GROUND
        )
        self._interlock_blocked = False

    def _emergency_stop(self) -> None:
        self._operating_mode = OperatingMode.EMERGENCY_STOP
        self._armed = False
        self._rpms = [0.0, 0.0, 0.0, 0.0]
        self._motor_states = [MotorState.FAULT] * 4
        self._ground_speed = 0.0
        self._transition_target = None
        self._transition_remaining = 0.0
        self._clutch_state = ClutchState.UNKNOWN
        self._transformation_state = TransformationState.FAULT
        self._interlock_blocked = False
        self._apply_link_safety()
        self._emit("emergency_stop", "CRITICAL", "emergency stop engaged; motors stopped")

    def _target_rpm(self) -> list[float]:
        if self._operating_mode is OperatingMode.EMERGENCY_STOP or not self._armed:
            return [0.0] * 4
        if self._operating_mode is OperatingMode.GROUND:
            return [_IDLE_RPM] * 4
        if (
            self._operating_mode is OperatingMode.TRANSITION
            and self._transition_target is OperatingMode.GROUND
        ):
            return [0.0] * 4
        return [_HOVER_RPM + offset for offset in (0.0, -40.0, -40.0, 0.0)]

    def _sync_motor_states(self) -> None:
        if self._operating_mode is OperatingMode.EMERGENCY_STOP:
            self._motor_states = [MotorState.FAULT] * 4
            return
        states: list[MotorState] = []
        for rpm in self._rpms:
            if rpm <= 1.0:
                # Armed on the ground means idle, not stopped.
                if self._operating_mode is OperatingMode.GROUND and self._armed:
                    states.append(MotorState.IDLE)
                else:
                    states.append(MotorState.STOPPED)
            else:
                states.append(MotorState.ACTIVE)
        self._motor_states = states

    # -- command interface -------------------------------------------------

    def apply(self, cmd: Command) -> Ack:
        """Apply one command, always returning an :class:`Ack`."""
        if self._is_expired(cmd):
            return self._reject(cmd, "command expired")

        kind = cmd.kind

        if kind is CommandKind.RESET_SIMULATION:
            self._reset_state()
            self._emit("reset", "INFO", "simulation restored to initial state")
            return self._ack(cmd, True, "simulation reset")

        if kind is CommandKind.EMERGENCY_STOP:
            self._emergency_stop()
            return self._ack(cmd, True, "emergency stop engaged")

        if self._connection_state is ConnectionState.LOST:
            return self._reject(cmd, "link lost; command not applied")

        if kind is CommandKind.ARM:
            if self._operating_mode is OperatingMode.EMERGENCY_STOP:
                return self._reject(cmd, "emergency stop active; reset simulation first")
            if self._armed:
                return self._reject(cmd, "already armed")
            self._armed = True
            self._interlock_blocked = False
            self._sync_motor_states()
            self._emit("arm", "INFO", "vehicle armed (simulated)")
            return self._ack(cmd, True, "armed")

        if kind is CommandKind.DISARM:
            if not self._armed:
                return self._reject(cmd, "not armed")
            if self._operating_mode is OperatingMode.TRANSITION:
                return self._reject(cmd, "cannot disarm during transition")
            self._armed = False
            self._ground_speed = 0.0
            self._rpms = [0.0, 0.0, 0.0, 0.0]
            self._sync_motor_states()
            self._emit("disarm", "WARN", "vehicle disarmed (simulated)")
            return self._ack(cmd, True, "disarmed")

        if kind is CommandKind.FLIGHT_MODE:
            if not self._armed:
                return self._reject(cmd, "must arm before selecting flight mode")
            if self._operating_mode not in (OperatingMode.GROUND, OperatingMode.FLIGHT):
                return self._reject(
                    cmd, f"cannot enter flight mode from {self._operating_mode.value}"
                )
            self._begin_transition(OperatingMode.FLIGHT)
            self._emit("mode", "WARN", "transition to flight started")
            return self._ack(cmd, True, "transitioning to flight")

        if kind is CommandKind.GROUND_MODE:
            if self._armed:
                # Interlock: selecting ground mode while armed/flight is unsafe.
                self._interlock_blocked = True
                return self._reject(
                    cmd, "interlock: cannot select ground mode while armed or in flight"
                )
            if self._operating_mode not in (OperatingMode.FLIGHT, OperatingMode.TRANSITION):
                return self._reject(
                    cmd, f"already in ground mode (mode={self._operating_mode.value})"
                )
            self._begin_transition(OperatingMode.GROUND)
            self._emit("mode", "WARN", "transition to ground started")
            return self._ack(cmd, True, "transitioning to ground")

        return self._reject(cmd, f"unsupported command kind {kind.value}")

    def set_link(self, state: str) -> None:
        """Set the simulated link state (server passes an upper-case string)."""
        text = str(state).upper()
        text = _LINK_ALIASES.get(text, text)
        try:
            new_state = ConnectionState(text)
        except ValueError:
            new_state = ConnectionState.DISCONNECTED
        if new_state is self._connection_state:
            return
        self._connection_state = new_state
        self._apply_link_safety()
        degraded = new_state in (
            ConnectionState.LOST,
            ConnectionState.DISCONNECTED,
            ConnectionState.DEGRADED,
        )
        self._emit("link", "WARN" if degraded else "INFO", f"link set to {new_state.value}")

    # -- simulation stepping -----------------------------------------------

    def _advance_transition(self, dt: float) -> None:
        if (
            self._operating_mode is not OperatingMode.TRANSITION
            or self._transition_target is None
        ):
            return
        self._transition_remaining -= dt
        if self._transition_remaining > 0.0:
            return
        target = self._transition_target
        self._operating_mode = target
        self._transition_target = None
        self._transition_remaining = 0.0
        if target is OperatingMode.FLIGHT:
            self._transformation_state = TransformationState.AIR
            self._clutch_state = ClutchState.FLIGHT
        else:
            self._transformation_state = TransformationState.GROUND
            self._clutch_state = ClutchState.GROUND
            self._ground_speed = 0.0
            self._altitude = 0.0
            self._z = 0.0
        self._emit("mode", "INFO", f"transition to {target.value} complete")

    def _advance_motors(self, dt: float) -> None:
        targets = self._target_rpm()
        rpms: list[float] = []
        for current, target in zip(self._rpms, targets):
            delta = target - current
            bounded = max(-_RPM_RATE * dt, min(_RPM_RATE * dt, delta))
            rpms.append(round(max(0.0, current + bounded), 3))
        self._rpms = rpms

    def _advance_motion(self, dt: float) -> None:
        if self._operating_mode is OperatingMode.EMERGENCY_STOP:
            self._ground_speed = 0.0
            return

        ground_bound = (
            self._operating_mode is OperatingMode.GROUND
            or (
                self._operating_mode is OperatingMode.TRANSITION
                and self._transition_target is OperatingMode.GROUND
            )
        )
        moving = (
            self._operating_mode in (OperatingMode.FLIGHT, OperatingMode.TRANSITION)
            and (self._armed or any(rpm > 1.0 for rpm in self._rpms))
        )

        if ground_bound:
            target_speed, target_alt = 0.0, 0.0
        elif moving:
            factor = 1.0 if self._operating_mode is OperatingMode.FLIGHT else 0.5
            target_speed = _CRUISE_SPEED * factor
            target_alt = _CRUISE_ALTITUDE * factor
        else:
            target_speed, target_alt = 0.0, 0.0

        delta_speed = target_speed - self._ground_speed
        self._ground_speed = max(
            0.0,
            self._ground_speed
            + max(-_SPEED_RATE * dt, min(_SPEED_RATE * dt, delta_speed)),
        )
        if self._ground_speed > 0.1:
            self._heading = (self._heading + _TURN_RATE * dt) % (2.0 * math.pi)

        delta_alt = target_alt - self._altitude
        self._altitude = max(
            0.0,
            self._altitude + max(-_CLIMB_RATE * dt, min(_CLIMB_RATE * dt, delta_alt)),
        )

        self._x += self._ground_speed * math.sin(self._heading) * dt
        self._y += self._ground_speed * math.cos(self._heading) * dt
        self._z = self._altitude

    def _advance_battery(self, dt: float) -> None:
        load = min(1.0, max(0.0, sum(self._rpms) / (4.0 * _HOVER_RPM)))
        drain = (0.003 + 0.06 * load) * dt
        self._battery = min(100.0, max(0.0, self._battery - drain))

    def step(self, dt_s: float, now_s: float) -> None:
        """Advance the simulation by a bounded, deterministic time step."""
        dt = self._clamp_dt(dt_s)
        if isinstance(now_s, (int, float)) and math.isfinite(now_s) and now_s >= 0:
            self._now_s = float(now_s)
        if dt <= 0.0:
            return
        self._advance_transition(dt)
        self._advance_motors(dt)
        self._advance_motion(dt)
        self._advance_battery(dt)
        self._sync_motor_states()
        self._apply_link_safety()

    # -- telemetry ---------------------------------------------------------

    def telemetry(self, now_s: float) -> Telemetry:
        """Build a contract-valid, explicitly SIMULATED telemetry snapshot."""
        try:
            timestamp = float(now_s)
        except (TypeError, ValueError):
            timestamp = self._now_s
        if not math.isfinite(timestamp) or timestamp < 0.0:
            timestamp = self._now_s
        timestamp = max(0.0, timestamp)
        self._apply_link_safety()

        return Telemetry(
            timestamp=timestamp,
            connection_state=self._connection_state,
            vehicle_id="ss-hd-01",
            operating_mode=self._operating_mode,
            armed_state=self._armed,
            x=round(self._x, 6),
            y=round(self._y, 6),
            z=round(self._z, 6),
            heading=round(self._heading, 6),
            ground_speed=round(max(0.0, self._ground_speed), 6),
            altitude=round(max(0.0, self._altitude), 6),
            battery=round(min(100.0, max(0.0, self._battery)), 6),
            motor_1_rpm=round(max(0.0, self._rpms[0]), 6),
            motor_2_rpm=round(max(0.0, self._rpms[1]), 6),
            motor_3_rpm=round(max(0.0, self._rpms[2]), 6),
            motor_4_rpm=round(max(0.0, self._rpms[3]), 6),
            motor_states=list(self._motor_states),
            clutch_state=self._clutch_state,
            transformation_state=self._transformation_state,
            safety_state=self._safety_state,
            source_type="SIMULATED",
        )
