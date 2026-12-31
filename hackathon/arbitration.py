"""Single command authority (arbitration) for the SS-HD hackathon demo.

This module is the one admission point for every command, whatever the
ingress: browser GCS, MAVLink bridge, local runner or system failsafe. It is a
*software* authority over a simulated vehicle -- there is no hardware, no
Webots runtime and no network I/O in this module.

Invariants (design reference: ``runs/safety_arbitration_A5.md``):

* exactly one owner at a time, holding a bounded, wall-clock lease;
* a stale lease is auto-released before any command is decided;
* a command from a different source is rejected while a lease is active,
  except ``EMERGENCY_STOP`` which is accepted from any source;
* after an emergency stop only LOCAL/SYSTEM may reset the simulation;
* unsupported/unknown commands receive ``Ack(accepted=False, reason=...)``;
* expiry and all state-machine checks stay in the wrapped ``Simulator`` -- this
  module never reads or writes private simulator attributes.

No physical flight, propeller-inhibit or dog-clutch validation is claimed.
The telemetry-derived propulsion gate in ``CommandArbiter`` is a software
interlock only. ``sim.py`` ramps rpm during TRANSITION while
``clutch_state == UNKNOWN`` and has no confirmed NEUTRAL dwell, so a full
"propulsion stopped + clutch neutral" invariant cannot be enforced without
changing ``sim.py``. That limitation is recorded in ``PROPULSION_GATE_NOTE``.

Source gating of the unauthenticated ``POST /link`` endpoint is deliberately
out of scope here: ``server.py`` is frozen and calls ``sim.set_link(state)``
without a source, so ``ArbitratedSimulator.set_link`` remains a plain
delegation.
"""

from __future__ import annotations

import time
from enum import Enum
from typing import Optional

from .contracts import (
    Ack,
    Command,
    CommandKind,
    MotorState,
    OperatingMode,
    Telemetry,
)
from .sim import Simulator

__all__ = [
    "CommandSource",
    "CommandArbiter",
    "ArbitratedSimulator",
    "PROPULSION_GATE_NOTE",
]


class CommandSource(str, Enum):
    """Provenance of a command admitted through the arbiter."""

    CUSTOM_GCS = "CUSTOM_GCS"
    MAVLINK_GCS = "MAVLINK_GCS"
    LOCAL = "LOCAL"
    SYSTEM = "SYSTEM"


PROPULSION_GATE_NOTE = (
    "Software-only propulsion gate: sim.py ramps rpm during TRANSITION with "
    "clutch_state=UNKNOWN and has no confirmed NEUTRAL dwell, so full "
    "propulsion-stopped/clutch-neutral enforcement requires a sim.py change. "
    "No physical propeller-inhibit or dog-clutch validation is claimed."
)

_SUPPORTED_KINDS = frozenset(CommandKind)
_CONTROLLED_KINDS = frozenset(
    {
        CommandKind.ARM,
        CommandKind.DISARM,
        CommandKind.FLIGHT_MODE,
        CommandKind.GROUND_MODE,
    }
)
_RESET_SOURCES = frozenset({CommandSource.LOCAL, CommandSource.SYSTEM})
_PROPULSION_EPS_RPM = 1.0  # matches sim.py's stopped/idle rpm threshold


class CommandArbiter:
    """The only object allowed to call ``sim.apply``.

    The lease clock is wall time (``time.time``) because ``apply`` carries no
    simulation timestamp. Tests may replace ``_clock`` with a deterministic
    callable; this does not change the frozen public interface.
    """

    def __init__(
        self,
        sim,
        *,
        owner: CommandSource = CommandSource.CUSTOM_GCS,
        lease_s: float = 5.0,
    ) -> None:
        self.sim = sim
        self.lease_s = max(0.0, float(lease_s))
        self._clock = time.time
        self._owner: Optional[CommandSource] = None
        self._lease_until = 0.0
        if owner is not None:
            self._owner = CommandSource(owner)
            self._lease_until = self._now() + self.lease_s

    # -- lease helpers -----------------------------------------------------

    def _now(self) -> float:
        try:
            return float(self._clock())
        except Exception:
            return time.time()

    def _refresh(self) -> None:
        """Auto-release a stale lease (expiry is inclusive)."""
        if self._owner is not None and self._now() >= self._lease_until:
            self._owner = None
            self._lease_until = 0.0

    def _claim(self, source: CommandSource, now: float) -> None:
        self._owner = source
        self._lease_until = now + self.lease_s

    @staticmethod
    def _reject(cmd, reason: str) -> Ack:
        return Ack(
            command_id=getattr(cmd, "command_id", ""),
            accepted=False,
            reason=reason,
        )

    # -- public interface --------------------------------------------------

    def owner(self) -> Optional[CommandSource]:
        """Return the current lease holder, or ``None`` if stale/released."""
        self._refresh()
        return self._owner

    def release(self, source: CommandSource) -> None:
        """Release the lease held by ``source`` (LOCAL/SYSTEM may force it)."""
        self._refresh()
        try:
            src = CommandSource(source)
        except (ValueError, TypeError):
            return
        if src == self._owner or src in _RESET_SOURCES:
            self._owner = None
            self._lease_until = 0.0

    def apply(self, cmd: Command, source: CommandSource) -> Ack:
        """Admit one command from ``source``, returning a contract ``Ack``."""
        self._refresh()

        try:
            src = CommandSource(source)
        except (ValueError, TypeError):
            return self._reject(cmd, f"UNSUPPORTED_SOURCE: {source!r}")

        raw_kind = getattr(cmd, "kind", None)
        try:
            kind = CommandKind(raw_kind)
        except (ValueError, TypeError):
            return self._reject(cmd, f"UNSUPPORTED_COMMAND: {raw_kind!r}")
        if kind not in _SUPPORTED_KINDS:
            return self._reject(cmd, f"UNSUPPORTED_COMMAND: {kind.value}")

        # Absolute precedence: no owner, link or expiry gate in the arbiter;
        # the wrapped simulator still performs its own expiry check.
        if kind is CommandKind.EMERGENCY_STOP:
            return self.sim.apply(cmd)

        # RESET clears an emergency stop, so GCS sources may reset in the
        # normal state but only LOCAL/SYSTEM may reset after an ESTOP.
        if kind is CommandKind.RESET_SIMULATION:
            if src not in _RESET_SOURCES:
                try:
                    snap = self.sim.telemetry(0.0)
                    mode = getattr(snap.operating_mode, "value", snap.operating_mode)
                except Exception:
                    mode = None
                if mode == "EMERGENCY_STOP":
                    return self._reject(
                        cmd,
                        "SOURCE_NOT_AUTHORIZED: only LOCAL/SYSTEM may reset after EMERGENCY_STOP",
                    )
            return self.sim.apply(cmd)

        # Owner-controlled commands: exactly one lease holder at a time.
        if kind in _CONTROLLED_KINDS:
            if self._owner is not None and src != self._owner:
                return self._reject(
                    cmd,
                    f"NOT_CONTROL_OWNER: {self._owner.value} holds the command lease",
                )
            if src is CommandSource.SYSTEM:
                return self._reject(
                    cmd, "UNSUPPORTED_SOURCE: SYSTEM may not issue controlled commands"
                )
            if self._owner is None:
                self._claim(src, self._now())

            reason = self._propulsion_gate_reason(kind)
            if reason is not None:
                return self._reject(cmd, reason)

            ack = self.sim.apply(cmd)
            if ack.accepted:
                self._claim(src, self._now())
            return ack

        # Defensive fallback for future enum members.
        return self._reject(cmd, f"UNSUPPORTED_COMMAND: {kind.value}")

    # -- telemetry-derived software gate -----------------------------------

    def _propulsion_gate_reason(self, kind: CommandKind) -> Optional[str]:
        """Return a rejection reason when propulsion is not stopped, else None.

        Evidence comes only from the wrapped simulator's public telemetry.
        If telemetry is unavailable the gate is skipped and the simulator's
        own state machine decides; no simulator internals are touched.
        """
        telemetry_fn = getattr(self.sim, "telemetry", None)
        if not callable(telemetry_fn):
            return None
        try:
            snap: Telemetry = telemetry_fn(0.0)
            rpms = list(snap.motor_rpms)
            states = list(snap.motor_states)
            mode = snap.operating_mode
        except Exception:
            return None

        if kind is CommandKind.GROUND_MODE:
            if any(rpm > _PROPULSION_EPS_RPM for rpm in rpms):
                return (
                    "PROPULSION_NOT_STOPPED: motors must be stopped before "
                    "GROUND_MODE"
                )
        elif kind is CommandKind.FLIGHT_MODE and mode is OperatingMode.GROUND:
            if any(state not in (MotorState.STOPPED, MotorState.IDLE) for state in states):
                return (
                    "PROPULSION_NOT_STOPPED: motors must be stopped or idle before "
                    "FLIGHT_MODE (" + PROPULSION_GATE_NOTE + ")"
                )
        return None


class ArbitratedSimulator:
    """``Simulator``-shaped wrapper that funnels commands through a CommandArbiter.

    ``DemoServer(sim=ArbitratedSimulator())`` needs no ``server.py`` edit:
    ``/command`` calls ``apply`` and is attributed to ``default_source``
    (CUSTOM_GCS), while a MAVLink bridge uses
    ``apply_from(cmd, CommandSource.MAVLINK_GCS)``. Non-command methods are
    plain delegations to the wrapped simulator.
    """

    def __init__(
        self,
        sim=None,
        *,
        default_source: CommandSource = CommandSource.CUSTOM_GCS,
        arbiter: Optional[CommandArbiter] = None,
    ) -> None:
        self.default_source = CommandSource(default_source)
        if arbiter is not None and sim is None:
            sim = getattr(arbiter, "sim", None)
        if sim is None:
            sim = Simulator()
        if arbiter is None:
            # A fresh wrapper starts owned by its default ingress source.
            arbiter = CommandArbiter(sim, owner=self.default_source)
        self.sim = sim
        self.arbiter = arbiter

    # -- command ingress ---------------------------------------------------

    def apply(self, cmd: Command) -> Ack:
        return self.arbiter.apply(cmd, self.default_source)

    def apply_from(self, cmd: Command, source: CommandSource) -> Ack:
        return self.arbiter.apply(cmd, source)

    # -- delegated simulator surface --------------------------------------

    def step(self, dt_s: float, now_s: float) -> None:
        return self.sim.step(dt_s, now_s)

    def telemetry(self, now_s: float) -> Telemetry:
        return self.sim.telemetry(now_s)

    def set_link(self, state: str) -> None:
        return self.sim.set_link(state)

    def drain_events(self):
        return self.sim.drain_events()

    # -- authority inspection (additive convenience) ----------------------

    def owner(self) -> Optional[CommandSource]:
        return self.arbiter.owner()

    def release(self, source: CommandSource) -> None:
        return self.arbiter.release(source)
