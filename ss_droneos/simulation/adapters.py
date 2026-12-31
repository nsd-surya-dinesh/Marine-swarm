"""A4 SimulationAdapter: thin bridge over the existing deterministic simulator.

The only simulator driven here is ``hackathon.sim.Simulator``.  No new physics,
no second dynamics model and no Webots runtime are introduced.  Every envelope
emitted by the adapter is explicitly labelled ``source=SIMULATED`` and carries
an explicit clock source in its payload, preserving source separation from
SITL / HARDWARE / UNKNOWN.
"""

from __future__ import annotations

import math
import time
from enum import Enum
from typing import Any

from hackathon.contracts import (
    Command as HackathonCommand,
)
from hackathon.contracts import (
    CommandKind as HackathonCommandKind,
)
from hackathon.contracts import (
    OperatingMode as HackathonOperatingMode,
)
from hackathon.contracts import (
    SafetyState as HackathonSafetyState,
)
from hackathon.contracts import Telemetry as HackathonTelemetry
from hackathon.sim import Simulator

from ss_droneos.sdk.contracts import (
    AckEnvelope,
    AckStatus,
    CommandEnvelope,
    CommandSource,
    DomainKind,
    DomainMode,
    HealthStatus,
    TelemetryEnvelope,
    TelemetrySource,
)

from .faults import FaultInjector, FaultKind, FaultSpec, RECOVERED_LINK_STATE

__all__ = [
    "ClockSource",
    "SimulationAdapter",
    "map_telemetry_to_envelope",
]


class ClockSource(str, Enum):
    """Where the timestamp on emitted envelopes comes from (never implicit)."""

    SIMULATION = "SIMULATION"  # deterministic sim clock supplied to tick()
    EXTERNAL = "EXTERNAL"  # caller must supply now_s on every tick
    WALL = "WALL"  # explicit opt-in to wall clock (not replay-deterministic)


_OPERATING_MODE_MAP: dict[HackathonOperatingMode, DomainMode] = {
    HackathonOperatingMode.FLIGHT: DomainMode.AIR,
    HackathonOperatingMode.GROUND: DomainMode.LAND,
    HackathonOperatingMode.TRANSITION: DomainMode.UNKNOWN,
    HackathonOperatingMode.EMERGENCY_STOP: DomainMode.UNKNOWN,
    HackathonOperatingMode.RESET: DomainMode.UNKNOWN,
}

_HEALTH_MAP: dict[HackathonSafetyState, HealthStatus] = {
    HackathonSafetyState.OK: HealthStatus.OK,
    HackathonSafetyState.DEGRADED: HealthStatus.DEGRADED,
    HackathonSafetyState.INTERLOCK_BLOCKED: HealthStatus.DEGRADED,
    HackathonSafetyState.FAULT: HealthStatus.FAULT,
}

_COMMAND_KINDS: dict[str, HackathonCommandKind] = {k.value: k for k in HackathonCommandKind}


def map_telemetry_to_envelope(
    telemetry: HackathonTelemetry,
    *,
    source: TelemetrySource,
    clock_source: ClockSource,
    domain: DomainKind = DomainKind.AIR,
) -> TelemetryEnvelope:
    """Map one wrapped-simulator snapshot into the frozen SDK envelope."""
    return TelemetryEnvelope(
        timestamp=telemetry.timestamp,
        source=source,
        domain=domain,
        vehicle_id=telemetry.vehicle_id,
        operating_mode=_OPERATING_MODE_MAP.get(telemetry.operating_mode, DomainMode.UNKNOWN),
        vehicle_mode=telemetry.operating_mode.value,
        health=_HEALTH_MAP.get(telemetry.safety_state, HealthStatus.UNKNOWN),
        connection_state=telemetry.connection_state.value,
        x=telemetry.x,
        y=telemetry.y,
        z=telemetry.z,
        heading=telemetry.heading,
        ground_speed=telemetry.ground_speed,
        altitude=telemetry.altitude,
        battery_pct=telemetry.battery,
        motor_rpms=tuple(telemetry.motor_rpms),
        motor_states=tuple(state.value for state in telemetry.motor_states),
        clutch_state=telemetry.clutch_state.value,
        transformation_state=telemetry.transformation_state.value,
        safety_state=telemetry.safety_state.value,
        payload={
            "armed": telemetry.armed_state,
            "clock_source": clock_source.value,
            "simulator": "hackathon.sim.Simulator",
            "simulator_source_type": telemetry.source_type,
        },
    )


class SimulationAdapter:
    """Start/stop/tick/telemetry/fault surface over ``hackathon.sim.Simulator``."""

    def __init__(
        self,
        simulator: Simulator | None = None,
        *,
        vehicle_id: str = "ss-hd-01",
        domain: DomainKind = DomainKind.AIR,
        clock_source: ClockSource = ClockSource.SIMULATION,
        source: TelemetrySource = TelemetrySource.SIMULATED,
    ) -> None:
        if source is not TelemetrySource.SIMULATED:
            raise ValueError("SimulationAdapter can only emit SIMULATED telemetry")
        self._sim = simulator if simulator is not None else Simulator()
        self._vehicle_id = vehicle_id
        self._domain = domain
        self._clock_source = ClockSource(clock_source)
        self._source = source
        self._faults = FaultInjector()
        self._started = False
        self._now_s = 0.0
        self._last_timestamp_s = 0.0
        self._fault_seq = 0

    # -- introspection -----------------------------------------------------

    @property
    def clock_source(self) -> ClockSource:
        return self._clock_source

    @property
    def source(self) -> TelemetrySource:
        return self._source

    @property
    def domain(self) -> DomainKind:
        return self._domain

    @property
    def now_s(self) -> float:
        return self._now_s

    @property
    def is_started(self) -> bool:
        return self._started

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        """Connect (or reconnect) the adapter; idempotent while already started."""
        if self._started:
            return
        self._sim.set_link(RECOVERED_LINK_STATE)
        self._faults.apply_link_faults(self._sim)
        self._started = True

    def stop(self) -> None:
        """Disconnect: no ticks and no telemetry until start() is called again."""
        if not self._started:
            return
        self._started = False
        self._sim.set_link("DISCONNECTED")

    def reset(self) -> None:
        """Restore the wrapped simulator's initial state and clear all faults."""
        self._sim.apply(
            HackathonCommand(
                command_id=f"adapter-reset-{self._fault_seq + 1}",
                kind=HackathonCommandKind.RESET_SIMULATION,
            )
        )
        self._faults.reset(self._sim)
        self._now_s = 0.0
        self._last_timestamp_s = 0.0

    def set_link(self, state: str) -> None:
        """Set the wrapped simulator's link state (delegated, no new logic)."""
        self._sim.set_link(state)

    def _resolve_time(self, dt_s: float, now_s: float | None) -> float:
        if self._clock_source is ClockSource.WALL:
            resolved = time.time()
        elif self._clock_source is ClockSource.EXTERNAL:
            if now_s is None:
                raise ValueError("EXTERNAL clock source requires now_s on tick()")
            resolved = float(now_s)
        else:
            resolved = self._now_s + dt_s if now_s is None else float(now_s)
        if not math.isfinite(resolved) or resolved < 0.0:
            raise ValueError("resolved clock time must be finite and >= 0")
        return resolved

    def tick(self, dt_s: float, *, now_s: float | None = None) -> float:
        """Advance the wrapped simulator one deterministic step; return sim time."""
        if not self._started:
            raise RuntimeError("adapter is not started")
        dt = float(dt_s)
        if not math.isfinite(dt) or dt <= 0.0:
            raise ValueError("dt_s must be finite and > 0")
        resolved = self._resolve_time(dt, now_s)
        self._sim.step(dt, resolved)
        self._now_s = resolved
        self._last_timestamp_s = resolved
        return resolved

    def collect_telemetry(self) -> tuple[TelemetryEnvelope, ...]:
        """Return contract envelopes; telemetry-drop faults hide them for a cycle."""
        if not self._started:
            return ()
        telemetry = self._sim.telemetry(self._last_timestamp_s)
        envelope = map_telemetry_to_envelope(
            telemetry,
            source=self._source,
            clock_source=self._clock_source,
            domain=self._domain,
        )
        visible = () if self._faults.drops_telemetry(envelope.vehicle_id) else (envelope,)
        # One collection cycle == one fault lifetime tick.
        self._faults.decrement()
        return visible

    # -- commands & faults -------------------------------------------------

    def apply_command(self, cmd: CommandEnvelope) -> AckEnvelope:
        """Translate a frozen command envelope into the wrapped simulator's API."""
        if not self._started:
            return AckEnvelope(
                command_id=cmd.command_id,
                accepted=False,
                status=AckStatus.FAILED,
                reason="adapter not started",
                source=cmd.source,
            )
        kind = _COMMAND_KINDS.get(str(cmd.kind).upper())
        if kind is None:
            return AckEnvelope(
                command_id=cmd.command_id,
                accepted=False,
                status=AckStatus.UNSUPPORTED,
                reason=f"unsupported command kind: {cmd.kind}",
                source=cmd.source,
            )
        ack = self._sim.apply(
            HackathonCommand(
                command_id=cmd.command_id,
                kind=kind,
                issued_at=cmd.issued_at,
                expires_at=cmd.expires_at,
            )
        )
        return AckEnvelope(
            command_id=ack.command_id,
            accepted=ack.accepted,
            status=AckStatus.ACCEPTED if ack.accepted else AckStatus.REJECTED,
            at_s=ack.at_s,
            reason=ack.reason,
            source=cmd.source,
        )

    def inject_fault(self, fault: FaultSpec) -> AckEnvelope:
        """Register a fault and delegate link effects to the wrapped simulator."""
        self._fault_seq += 1
        active = self._faults.inject(fault, now_s=self._last_timestamp_s)
        if active.spec.kind is FaultKind.LINK_OUTAGE:
            self._faults.apply_link_faults(self._sim)
        return AckEnvelope(
            command_id=f"fault-{self._fault_seq:06d}",
            accepted=True,
            status=AckStatus.ACCEPTED,
            at_s=self._last_timestamp_s,
            reason=active.spec.detail or active.spec.kind.value,
            source=CommandSource.SYSTEM,
        )

    def clear_faults(self) -> int:
        """Clear active faults and restore the wrapped link state."""
        removed = self._faults.clear()
        if removed:
            self._sim.set_link(RECOVERED_LINK_STATE)
        return removed

    def drain_events(self) -> tuple[Any, ...]:
        """Pass through wrapped-simulator events (still SIMULATED)."""
        return tuple(self._sim.drain_events())
