"""AeroMesh SS-HD hybrid adapter: ONE vehicle identity shared by AIR and LAND.

This module is a thin adapter around the existing deterministic simulator
(:class:`hackathon.sim.Simulator`).  It does NOT implement a second physics
loop, does NOT claim any physical dog-clutch or transformation hardware, and
does NOT modify the simulator.  Every produced value is labelled SIMULATED and
positions are local x/y/z from the simulator -- no GPS/geodetic fix is
fabricated.

Command authority (A6): ``ss_droneos.safety.CommandGateway`` is the only object
allowed to authorize a vehicle command.  The plugins in this package only
*translate* an already-approved ``CommandEnvelope`` into the simulator's
command shape and translate the resulting ``Ack`` back into an ``AckEnvelope``.
Nothing here bypasses or replaces the gateway.  When ``approval_verifier`` is
injected (in integration, ``gateway.verify_approval``), every direct adapter /
plugin call is fail-closed before the simulator is touched.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Any, Callable

from hackathon.contracts import (
    Command as HackathonCommand,
    CommandKind as HackathonCommandKind,
    ConnectionState,
    OperatingMode,
    SafetyState,
    Telemetry as HackathonTelemetry,
    TransformationState,
)
from hackathon.sim import Simulator

from ss_droneos.sdk.contracts import (
    SCHEMA_VERSION,
    AckEnvelope,
    AckStatus,
    Capability,
    CommandEnvelope,
    CommandSource,
    DomainKind,
    DomainMode,
    HealthEnvelope,
    HealthStatus,
    LifecycleState,
    PluginManifest,
    TelemetryEnvelope,
    TelemetrySource,
)

AUTHORITY_NOTE = (
    "A6 CommandGateway is the sole command authority; "
    "plugins only translate approved commands (no authority bypass)."
)
UNAUTHORIZED_REASON = "UNAUTHORIZED: gateway approval required"
PHYSICAL_CLAIM = "NONE — SIMULATED STATUS ONLY"
POSITION_FRAME = "LOCAL_XYZ_SIMULATED"

# Core gateway link-loss states (ss_droneos.safety.gateway._LINK_LOSS_STATES);
# the simulator itself blocks ConnectionState.LOST.  The adapter mirrors the
# stricter gateway union so no degraded-link command reaches the simulator.
_LINK_LOSS_STATES = frozenset({"LOST", "DISCONNECTED", "DEGRADED"})

MODE_VALIDATION_RULE = (
    "Adapter _validate_mode mirrors CommandGateway admission gates and "
    "hackathon.sim.Simulator.apply state sequencing: (1) link-loss/degraded/"
    "disconnected and latched EMERGENCY_STOP block all commands except "
    "RESET_SIMULATION and EMERGENCY_STOP; (2) ARM rejects armed or "
    "EMERGENCY_STOP; (3) DISARM rejects not-armed or TRANSITION; "
    "(4) FLIGHT_MODE requires armed and GROUND/FLIGHT; (5) GROUND_MODE "
    "rejects armed (propulsion interlock) but IS accepted from TRANSITION "
    "while disarmed -- both the simulator (GROUND_MODE from FLIGHT or "
    "TRANSITION when disarmed) and the gateway propulsion mutex gate allow "
    "redirecting a disarmed transition back to ground.  The prior blanket "
    "TRANSITION rejection was stricter than both authorities.  "
    "approval_verifier is checked before _validate_mode and before any "
    "simulator access; no physical transformation or dog-clutch is claimed."
)

_COMMAND_KIND_MAP: dict[str, HackathonCommandKind] = {
    "ARM": HackathonCommandKind.ARM,
    "DISARM": HackathonCommandKind.DISARM,
    "GROUND_MODE": HackathonCommandKind.GROUND_MODE,
    "FLIGHT_MODE": HackathonCommandKind.FLIGHT_MODE,
    "EMERGENCY_STOP": HackathonCommandKind.EMERGENCY_STOP,
    "RESET": HackathonCommandKind.RESET_SIMULATION,
    "RESET_SIMULATION": HackathonCommandKind.RESET_SIMULATION,
}


def _operating_domain(t: HackathonTelemetry) -> DomainMode:
    """Map the simulator operating mode onto the frozen DomainMode enum."""
    if t.operating_mode is OperatingMode.FLIGHT:
        return DomainMode.AIR
    if t.operating_mode is OperatingMode.GROUND:
        return DomainMode.LAND
    if t.operating_mode is OperatingMode.TRANSITION:
        airborne_target = t.transformation_state in (
            TransformationState.TRANSITION_TO_AIR,
            TransformationState.AIR,
        )
        return DomainMode.AIR if airborne_target else DomainMode.LAND
    # EMERGENCY_STOP / RESET have no admissible domain mode.
    return DomainMode.UNKNOWN


def _domain_kind(mode: DomainMode) -> DomainKind:
    return {
        DomainMode.AIR: DomainKind.AIR,
        DomainMode.LAND: DomainKind.LAND,
        DomainMode.TERRAIN: DomainKind.TERRAIN,
    }.get(mode, DomainKind.UNKNOWN)


def _health_from(t: HackathonTelemetry) -> HealthStatus:
    if t.safety_state is SafetyState.FAULT or t.connection_state is ConnectionState.LOST:
        return HealthStatus.FAULT
    if t.safety_state in (SafetyState.DEGRADED, SafetyState.INTERLOCK_BLOCKED) or (
        t.connection_state
        in (ConnectionState.DEGRADED, ConnectionState.DISCONNECTED, ConnectionState.CONNECTING)
    ):
        return HealthStatus.DEGRADED
    return HealthStatus.OK


def _propulsion_exclusivity(t: HackathonTelemetry) -> dict[str, Any]:
    """Represent mutual exclusion of ground vs flight propulsion as data."""
    if t.operating_mode is OperatingMode.FLIGHT:
        air_active, ground_active = True, False
    elif t.operating_mode is OperatingMode.GROUND:
        air_active, ground_active = False, True
    elif t.operating_mode is OperatingMode.TRANSITION:
        to_air = t.transformation_state in (
            TransformationState.TRANSITION_TO_AIR,
            TransformationState.AIR,
        )
        air_active, ground_active = to_air, not to_air
    else:  # EMERGENCY_STOP / RESET: no propulsion domain active.
        air_active, ground_active = False, False
    return {
        "air_propulsion_active": air_active,
        "ground_propulsion_active": ground_active,
        "active_domain": "AIR" if air_active else ("LAND" if ground_active else "NONE"),
        "mutually_exclusive": True,
    }


@dataclass(frozen=True)
class TransitionStatus:
    """Simulated-only status returned by ``request_transition``.

    No physical transformation or dog-clutch engagement is asserted.
    """

    command_id: str
    requested_mode: DomainMode
    accepted: bool
    status: str
    source_state: str
    resulting_state: str
    transformation_state: str
    clutch_state: str
    detail: str
    physical_claim: str = PHYSICAL_CLAIM
    evidence: str = TelemetrySource.SIMULATED.value

    def to_dict(self) -> dict[str, Any]:
        return {
            "command_id": self.command_id,
            "requested_mode": self.requested_mode.value,
            "accepted": self.accepted,
            "status": self.status,
            "source_state": self.source_state,
            "resulting_state": self.resulting_state,
            "transformation_state": self.transformation_state,
            "clutch_state": self.clutch_state,
            "detail": self.detail,
            "physical_claim": self.physical_claim,
            "evidence": self.evidence,
        }


class AeroMeshVehicle:
    """The single SS-HD identity shared by the AIR and LAND plugin adapters.

    Both plugins are constructed with the SAME instance, so they observe one
    simulator, one vehicle_id, one set of four motor channels and one
    transition state.  ``step`` only delegates to the wrapped simulator; it is
    not a new physics loop.
    """

    VEHICLE_TYPE = "SS-HD"
    AUTHORITY_NOTE = AUTHORITY_NOTE

    def __init__(
        self,
        vehicle_id: str = "ss-hd-01",
        *,
        seed: int | None = None,
        clock: Callable[[], float] | None = None,
        approval_verifier: Callable[[CommandEnvelope], bool] | None = None,
    ) -> None:
        if not str(vehicle_id).strip():
            raise ValueError("vehicle_id must be non-empty")
        self._vehicle_id = str(vehicle_id)
        self._clock: Callable[[], float] = clock or time.time
        self._approval_verifier: Callable[[CommandEnvelope], bool] | None = approval_verifier
        self._sim = Simulator(seed=seed)
        self._last_ack: AckEnvelope | None = None
        self._transition_history: list[TransitionStatus] = []

    @property
    def vehicle_id(self) -> str:
        return self._vehicle_id

    @property
    def approval_verifier(self) -> Callable[[CommandEnvelope], bool] | None:
        return self._approval_verifier

    def set_approval_verifier(
        self, approval_verifier: Callable[[CommandEnvelope], bool] | None
    ) -> None:
        """Attach the gateway verifier after gateway construction (A0 wiring)."""
        self._approval_verifier = approval_verifier

    def _is_approved(self, cmd: CommandEnvelope) -> bool:
        """Fail-closed authority check; never raises and never touches the simulator."""
        verifier = self._approval_verifier
        if verifier is None:
            return True  # standalone adapter; integration always injects gateway.verify_approval
        try:
            return bool(verifier(cmd))
        except Exception:
            return False

    @property
    def simulator(self) -> Simulator:
        return self._sim

    @property
    def last_ack(self) -> AckEnvelope | None:
        return self._last_ack

    @property
    def transition_history(self) -> tuple[TransitionStatus, ...]:
        return tuple(self._transition_history)

    def now(self) -> float:
        try:
            value = float(self._clock())
        except (TypeError, ValueError):
            value = 0.0
        if not math.isfinite(value):
            value = 0.0
        return max(0.0, value)

    def step(self, dt_s: float, now_s: float | None = None) -> None:
        """Advance the wrapped simulator only (no second physics loop)."""
        now = self.now() if now_s is None else float(now_s)
        self._sim.step(dt_s, now)

    # -- telemetry conversion ---------------------------------------------

    def sim_telemetry(self, now_s: float | None = None) -> HackathonTelemetry:
        """Raw, explicitly SIMULATED telemetry from the wrapped simulator."""
        return self._sim.telemetry(self.now() if now_s is None else now_s)

    def _status_from_telemetry(
        self,
        t: HackathonTelemetry,
        *,
        command_id: str = "",
        requested_mode: DomainMode | None = None,
        accepted: bool = True,
        detail: str = "",
    ) -> TransitionStatus:
        return TransitionStatus(
            command_id=command_id,
            requested_mode=requested_mode or _operating_domain(t),
            accepted=accepted,
            status="ACCEPTED" if accepted else "REJECTED",
            source_state=t.operating_mode.value,
            resulting_state=t.operating_mode.value,
            transformation_state=t.transformation_state.value,
            clutch_state=t.clutch_state.value,
            detail=detail or f"simulated transformation state {t.transformation_state.value}",
        )

    def to_envelope(
        self,
        domain: DomainKind = DomainKind.UNKNOWN,
        now_s: float | None = None,
    ) -> TelemetryEnvelope:
        """Build a frozen-contract telemetry envelope from simulator telemetry."""
        now = self.now() if now_s is None else now_s
        t = self._sim.telemetry(now)
        mode = _operating_domain(t)
        status = self._status_from_telemetry(t)
        payload: dict[str, Any] = {
            "armed": bool(t.armed_state),
            "operating_mode": t.operating_mode.value,
            "current_vehicle_domain": _domain_kind(mode).value,
            "view_domain": domain.value,
            "propulsion": _propulsion_exclusivity(t),
            "transition_status": status.to_dict(),
            "position_frame": POSITION_FRAME,
            "gps_fabricated": False,
            "command_authority": AUTHORITY_NOTE,
            "source_label": TelemetrySource.SIMULATED.value,
        }
        return TelemetryEnvelope(
            timestamp=now,
            source=TelemetrySource.SIMULATED,
            domain=domain,
            vehicle_id=self._vehicle_id,
            operating_mode=mode,
            vehicle_mode=t.operating_mode.value,
            health=_health_from(t),
            connection_state=t.connection_state.value,
            x=t.x,
            y=t.y,
            z=t.z,
            heading=t.heading,
            ground_speed=t.ground_speed,
            altitude=t.altitude,
            battery_pct=t.battery,
            motor_rpms=tuple(t.motor_rpms),
            motor_states=tuple(state.value for state in t.motor_states),
            clutch_state=t.clutch_state.value,
            transformation_state=t.transformation_state.value,
            safety_state=t.safety_state.value,
            payload=payload,
        )

    # -- command translation ----------------------------------------------

    def _validate_mode(self, kind: str, t: HackathonTelemetry) -> str | None:
        """Mode-aware validation performed by the adapter before translation.

        The authoritative policy still lives in A6 CommandGateway; this check
        is a local safety mirror aligned with ``CommandGateway`` admission gates
        and ``hackathon.sim.Simulator.apply`` state sequencing.  See
        ``MODE_VALIDATION_RULE`` for the exact rule and rationale.  Rejections
        produce a reason-bearing ``AckEnvelope`` rather than silently dropping
        a command.
        """
        bypass_mode_gates = kind in ("EMERGENCY_STOP", "RESET", "RESET_SIMULATION")
        if not bypass_mode_gates:
            # Gateway link-loss failsafe (and simulator's LOST link rejection).
            if t.connection_state.value in _LINK_LOSS_STATES:
                return "link lost; command not applied"
            # Gateway latched EMERGENCY_STOP dominates non-RESET commands.
            if t.operating_mode is OperatingMode.EMERGENCY_STOP:
                return "emergency stop active; reset simulation first"

        if kind == "GROUND_MODE":
            if t.armed_state:
                return "interlock: cannot select GROUND_MODE while armed or in flight"
            # Aligned with sim (accepts from FLIGHT or TRANSITION when
            # disarmed) and the gateway propulsion mutex gate: a disarmed
            # in-progress transition may be redirected back to ground.
        elif kind == "FLIGHT_MODE":
            if not t.armed_state:
                return "must arm before selecting FLIGHT_MODE"
            if t.operating_mode not in (OperatingMode.GROUND, OperatingMode.FLIGHT):
                return f"cannot enter flight mode from {t.operating_mode.value}"
        elif kind == "ARM":
            if t.operating_mode is OperatingMode.EMERGENCY_STOP:
                return "emergency stop active; reset simulation first"
            if t.armed_state:
                return "already armed"
        elif kind == "DISARM":
            if not t.armed_state:
                return "not armed"
            if t.operating_mode is OperatingMode.TRANSITION:
                return "cannot disarm during transition"
        return None

    def _reject(
        self,
        cmd: CommandEnvelope,
        reason: str,
        status: AckStatus = AckStatus.REJECTED,
    ) -> AckEnvelope:
        self._last_ack = AckEnvelope(
            command_id=cmd.command_id,
            accepted=False,
            status=status,
            reason=reason,
            source=cmd.source,
        )
        return self._last_ack

    def handle_command(
        self,
        cmd: CommandEnvelope,
        domain: DomainKind = DomainKind.UNKNOWN,
    ) -> AckEnvelope:
        """Translate one gateway-approved command into simulator input.

        This is NOT a command authority: the A6 CommandGateway must have
        approved ``cmd`` before it reaches this method.  When
        ``approval_verifier`` is injected, an unapproved command is rejected
        immediately, before kind/target/expiry/mode checks and before any
        simulator telemetry or state access.
        """
        if not self._is_approved(cmd):
            return self._reject(cmd, UNAUTHORIZED_REASON)

        kind = str(cmd.kind).upper()
        hackathon_kind = _COMMAND_KIND_MAP.get(kind)
        if hackathon_kind is None:
            return self._reject(cmd, f"unsupported command kind {cmd.kind}", AckStatus.UNSUPPORTED)

        if cmd.target_vehicle_id and cmd.target_vehicle_id != self._vehicle_id:
            return self._reject(
                cmd,
                f"target vehicle mismatch: {cmd.target_vehicle_id} != {self._vehicle_id}",
            )
        if cmd.is_expired():
            return self._reject(cmd, "command expired")

        t = self._sim.telemetry(self.now())
        reason = self._validate_mode(kind, t)
        if reason is not None:
            return self._reject(cmd, reason)

        translated = HackathonCommand(
            command_id=cmd.command_id,
            kind=hackathon_kind,
            issued_at=cmd.issued_at,
            expires_at=cmd.expires_at,
        )
        try:
            ack = self._sim.apply(translated)
        except Exception as exc:  # isolation: never propagate simulator faults
            return self._reject(cmd, f"simulator command failed: {type(exc).__name__}: {exc}", AckStatus.FAILED)

        accepted = bool(ack.accepted)
        self._last_ack = AckEnvelope(
            command_id=cmd.command_id,
            accepted=accepted,
            status=AckStatus.ACCEPTED if accepted else AckStatus.REJECTED,
            reason=ack.reason,
            source=cmd.source,
        )
        return self._last_ack

    def request_transition(
        self,
        target: DomainMode,
        *,
        command_id: str | None = None,
        domain: DomainKind = DomainKind.UNKNOWN,
    ) -> TransitionStatus:
        """Request a simulated mode transition and return SIMULATED status.

        No physical transformation or dog-clutch state is claimed.  The
        request is translated through the same validated command path and the
        resulting status is read back from the simulator.
        """
        now = self.now()
        before = self._sim.telemetry(now)
        kind = {
            DomainMode.AIR: "FLIGHT_MODE",
            DomainMode.LAND: "GROUND_MODE",
            DomainMode.TERRAIN: "GROUND_MODE",
        }.get(target)
        cid = command_id or f"transition-{target.value}-{int(now * 1000)}"
        if kind is None:
            status = self._status_from_telemetry(
                before,
                command_id=cid,
                requested_mode=target,
                accepted=False,
                detail=f"unsupported transition target {target.value}",
            )
            self._transition_history.append(status)
            return status

        cmd = CommandEnvelope(
            command_id=cid,
            kind=kind,
            source=CommandSource.SYSTEM,
            target_vehicle_id=self._vehicle_id,
            target_domain=_domain_kind(target),
            issued_at=now,
            expires_at=0.0,
        )
        ack = self.handle_command(cmd, domain=domain)
        after = self._sim.telemetry(now)
        status = self._status_from_telemetry(
            after,
            command_id=cid,
            requested_mode=target,
            accepted=ack.accepted,
            detail=ack.reason or f"simulated transition status for {target.value}",
        )
        # Preserve the pre-command state for audit clarity.
        status = TransitionStatus(
            command_id=status.command_id,
            requested_mode=status.requested_mode,
            accepted=status.accepted,
            status=status.status,
            source_state=before.operating_mode.value,
            resulting_state=after.operating_mode.value,
            transformation_state=after.transformation_state.value,
            clutch_state=after.clutch_state.value,
            detail=status.detail,
        )
        self._transition_history.append(status)
        return status


class AeroMeshDomainPlugin:
    """Internal base implementing the frozen ``DomainPlugin``/``CommandHandler`` surface.

    Subclasses only declare their domain identity and capabilities, so the
    AIR and LAND adapters are replaceable without any core edit.
    """

    DOMAIN: DomainKind = DomainKind.UNKNOWN
    PLUGIN_NAME = "aeromesh.base"
    VERSION = "1.0.0"
    CAPABILITIES: tuple[Capability, ...] = ()
    SUPPORTED_VEHICLE_TYPES: tuple[str, ...] = (AeroMeshVehicle.VEHICLE_TYPE,)
    PERMISSIONS: tuple[str, ...] = (
        "gateway.approved_commands_only",
        "telemetry.read",
    )
    REQUIRES: tuple[str, ...] = ("sdk.contracts@1.0", "hackathon.simulator")

    def __init__(
        self,
        vehicle: AeroMeshVehicle | None = None,
        *,
        vehicle_id: str = "ss-hd-01",
        seed: int | None = None,
        clock: Callable[[], float] | None = None,
        approval_verifier: Callable[[CommandEnvelope], bool] | None = None,
    ) -> None:
        if vehicle is not None:
            # Shared-vehicle wiring: authority is owned by the shared instance
            # and must never be overwritten by an individual plugin adapter.
            self._vehicle = vehicle
        else:
            self._vehicle = AeroMeshVehicle(
                vehicle_id=vehicle_id,
                seed=seed,
                clock=clock,
                approval_verifier=approval_verifier,
            )
        self._lifecycle = LifecycleState.DISCOVERED

    @property
    def vehicle(self) -> AeroMeshVehicle:
        return self._vehicle

    @property
    def vehicle_id(self) -> str:
        return self._vehicle.vehicle_id

    @property
    def lifecycle_state(self) -> LifecycleState:
        return self._lifecycle

    @property
    def is_active(self) -> bool:
        return self._lifecycle is LifecycleState.ACTIVE

    # -- DomainPlugin surface ---------------------------------------------

    def manifest(self) -> PluginManifest:
        return PluginManifest(
            name=self.PLUGIN_NAME,
            version=self.VERSION,
            domain=self.DOMAIN,
            capabilities=self.CAPABILITIES,
            supported_vehicle_types=self.SUPPORTED_VEHICLE_TYPES,
            permissions=self.PERMISSIONS,
            requires=self.REQUIRES,
        )

    def validate(self) -> None:
        manifest = self.manifest()
        if manifest.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported schema_version {manifest.schema_version}")
        if manifest.domain is not self.DOMAIN:
            raise ValueError("manifest domain does not match plugin domain")
        if not manifest.capabilities:
            raise ValueError("plugin declares no capabilities")
        for capability in manifest.capabilities:
            if not capability.name.strip():
                raise ValueError("capability name must be non-empty")
            if capability.domain is not self.DOMAIN:
                raise ValueError(f"capability {capability.name} has wrong domain")
        if not self._vehicle.vehicle_id:
            raise ValueError("vehicle identity must be non-empty")

    def start(self) -> None:
        self._lifecycle = LifecycleState.ACTIVE

    def stop(self) -> None:
        """Safe shutdown: stop telemetry/commands without affecting peers."""
        self._lifecycle = LifecycleState.STOPPED

    def health(self) -> HealthEnvelope:
        if not self.is_active:
            return HealthEnvelope(
                component=self.PLUGIN_NAME,
                status=HealthStatus.OK,
                at_s=self._vehicle.now(),
                detail=(
                    f"lifecycle={self._lifecycle.value}; safe shutdown; "
                    "no active telemetry; source=SIMULATED"
                ),
            )
        t = self._vehicle.sim_telemetry()
        return HealthEnvelope(
            component=self.PLUGIN_NAME,
            status=_health_from(t),
            at_s=self._vehicle.now(),
            detail=(
                f"domain={self.DOMAIN.value}; vehicle={self._vehicle.vehicle_id}; "
                f"mode={t.operating_mode.value}; connection={t.connection_state.value}; "
                f"safety={t.safety_state.value}; source=SIMULATED"
            ),
        )

    def capabilities(self) -> tuple[Capability, ...]:
        return self.CAPABILITIES

    def collect_telemetry(self) -> tuple[TelemetryEnvelope, ...]:
        if not self.is_active:
            return ()
        return (self._vehicle.to_envelope(domain=self.DOMAIN),)

    # -- CommandHandler surface -------------------------------------------

    def handle_command(self, cmd: CommandEnvelope) -> AckEnvelope:
        """Translate an already gateway-approved command; never bypass A6."""
        if not self.is_active:
            return AckEnvelope(
                command_id=cmd.command_id,
                accepted=False,
                status=AckStatus.REJECTED,
                reason=f"plugin {self.PLUGIN_NAME} not ACTIVE; {AUTHORITY_NOTE}",
                source=cmd.source,
            )
        return self._vehicle.handle_command(cmd, domain=self.DOMAIN)

    def request_transition(
        self,
        target: DomainMode,
        *,
        command_id: str | None = None,
    ) -> TransitionStatus:
        """Return simulated-only transition status (no physical claim)."""
        return self._vehicle.request_transition(
            target, command_id=command_id, domain=self.DOMAIN
        )


__all__ = [
    "AUTHORITY_NOTE",
    "MODE_VALIDATION_RULE",
    "PHYSICAL_CLAIM",
    "POSITION_FRAME",
    "UNAUTHORIZED_REASON",
    "AeroMeshDomainPlugin",
    "AeroMeshVehicle",
    "TransitionStatus",
]
