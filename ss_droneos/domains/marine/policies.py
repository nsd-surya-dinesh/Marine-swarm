"""Marine vehicle mode management, per-vehicle safety policies and recovery.

All numeric thresholds are caller-configured or ``None`` (UNKNOWN); no depth
rating, endurance, uncertainty tolerance or acoustic range is invented.
Software ESTOP remains a software state only and is **not** equivalent to
independent physical power isolation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .events import MarineEventBus, MarineEventKind
from .mission import MarineMissionManager
from .safety import SOFTWARE_ESTOP_NOTICE, SafetyDecision
from .types import LinkState, MarineSafetyState, MarineVehicleType, RecoveryStatus


class VehicleMode(str, Enum):
    IDLE = "IDLE"
    SURFACE_TRANSIT = "SURFACE_TRANSIT"
    SURFACE_HOLD = "SURFACE_HOLD"
    GNSS_DENIED_SAFE = "GNSS_DENIED_SAFE"
    ROV_TETHERED = "ROV_TETHERED"
    ROV_DEPTH_HOLD = "ROV_DEPTH_HOLD"
    ROV_RECOVERY = "ROV_RECOVERY"
    AUV_MISSION = "AUV_MISSION"
    AUV_DEAD_RECKONING = "AUV_DEAD_RECKONING"
    AUV_ACOUSTIC_UPDATE = "AUV_ACOUSTIC_UPDATE"
    AUV_ABORT = "AUV_ABORT"
    AUV_SURFACE_RECOVERY = "AUV_SURFACE_RECOVERY"
    SAFE_MODE = "SAFE_MODE"
    SOFTWARE_ESTOP = "SOFTWARE_ESTOP"


class RecoveryAction(str, Enum):
    NONE = "NONE"
    RETURN_TO_HOME = "RETURN_TO_HOME"
    HOLD_POSITION = "HOLD_POSITION"
    ABORT_MISSION = "ABORT_MISSION"
    TETHER_RECOVERY = "TETHER_RECOVERY"
    CONFIGURED_DEPTH_ASCENT = "CONFIGURED_DEPTH_ASCENT"
    SURFACE_RECOVERY = "SURFACE_RECOVERY"
    SOFTWARE_ESTOP_REQUIRED = "SOFTWARE_ESTOP_REQUIRED"


@dataclass(frozen=True)
class VehicleSafetyPolicy:
    vehicle_type: MarineVehicleType
    battery_reserve_pct: float | None = None
    configured_depth_limit_m: float | None = None
    max_uncertainty_m: float | None = None
    abort_on_comm_loss: bool = False
    rth_on_gnss_loss: bool = False
    rth_on_geofence_breach: bool = False
    abort_on_leak: bool = False
    abort_on_depth_limit: bool = True
    abort_on_uncertainty: bool = False
    notes: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "vehicle_type", MarineVehicleType(self.vehicle_type))
        if self.battery_reserve_pct is not None and not (0.0 <= self.battery_reserve_pct <= 100.0):
            raise ValueError("battery_reserve_pct must be in [0, 100] or None")
        if self.configured_depth_limit_m is not None and self.configured_depth_limit_m <= 0:
            raise ValueError("configured_depth_limit_m must be > 0 or None")
        if self.max_uncertainty_m is not None and self.max_uncertainty_m < 0:
            raise ValueError("max_uncertainty_m must be >= 0 or None")


SAFETY_POLICIES: dict[MarineVehicleType, VehicleSafetyPolicy] = {
    MarineVehicleType.USV: VehicleSafetyPolicy(
        MarineVehicleType.USV,
        rth_on_gnss_loss=True,
        rth_on_geofence_breach=True,
        abort_on_comm_loss=False,
        notes="Surface craft: GNSS loss or geofence breach forces safe degraded/RTH; "
              "communication loss holds last safe surface state without fabricating position.",
    ),
    MarineVehicleType.ROV: VehicleSafetyPolicy(
        MarineVehicleType.ROV,
        abort_on_comm_loss=False,
        abort_on_leak=True,
        abort_on_depth_limit=True,
        notes="Tethered ROV: tether/link interruption triggers recovery workflow; leak or "
              "configured depth-limit breach aborts and recommends recovery. No physical "
              "tether specification or depth rating is assumed.",
    ),
    MarineVehicleType.AUV: VehicleSafetyPolicy(
        MarineVehicleType.AUV,
        abort_on_comm_loss=False,
        abort_on_leak=True,
        abort_on_depth_limit=True,
        abort_on_uncertainty=False,
        notes="Autonomous underwater: dead reckoning and acoustic updates continue during "
              "blackout; configured depth limit, battery reserve and optional uncertainty "
              "threshold govern mission abort/recovery. Underwater GNSS never used.",
    ),
}


_MODE_TRANSITIONS: dict[MarineVehicleType, dict[VehicleMode, frozenset[VehicleMode]]] = {
    MarineVehicleType.USV: {
        VehicleMode.IDLE: frozenset({VehicleMode.SURFACE_TRANSIT, VehicleMode.SURFACE_HOLD}),
        VehicleMode.SURFACE_TRANSIT: frozenset({VehicleMode.SURFACE_HOLD, VehicleMode.GNSS_DENIED_SAFE, VehicleMode.SAFE_MODE}),
        VehicleMode.SURFACE_HOLD: frozenset({VehicleMode.SURFACE_TRANSIT, VehicleMode.GNSS_DENIED_SAFE}),
        VehicleMode.GNSS_DENIED_SAFE: frozenset({VehicleMode.SURFACE_HOLD, VehicleMode.SURFACE_TRANSIT}),
        VehicleMode.SAFE_MODE: frozenset({VehicleMode.SURFACE_HOLD, VehicleMode.IDLE}),
        VehicleMode.SOFTWARE_ESTOP: frozenset({VehicleMode.IDLE}),
    },
    MarineVehicleType.ROV: {
        VehicleMode.IDLE: frozenset({VehicleMode.ROV_TETHERED, VehicleMode.ROV_DEPTH_HOLD}),
        VehicleMode.ROV_TETHERED: frozenset({VehicleMode.ROV_DEPTH_HOLD, VehicleMode.ROV_RECOVERY, VehicleMode.SAFE_MODE}),
        VehicleMode.ROV_DEPTH_HOLD: frozenset({VehicleMode.ROV_TETHERED, VehicleMode.ROV_RECOVERY}),
        VehicleMode.ROV_RECOVERY: frozenset({VehicleMode.ROV_TETHERED, VehicleMode.IDLE}),
        VehicleMode.SAFE_MODE: frozenset({VehicleMode.IDLE}),
        VehicleMode.SOFTWARE_ESTOP: frozenset({VehicleMode.IDLE}),
    },
    MarineVehicleType.AUV: {
        VehicleMode.IDLE: frozenset({VehicleMode.AUV_MISSION}),
        VehicleMode.AUV_MISSION: frozenset({VehicleMode.AUV_DEAD_RECKONING, VehicleMode.AUV_ACOUSTIC_UPDATE,
                                            VehicleMode.AUV_ABORT, VehicleMode.AUV_SURFACE_RECOVERY, VehicleMode.SAFE_MODE}),
        VehicleMode.AUV_DEAD_RECKONING: frozenset({VehicleMode.AUV_MISSION, VehicleMode.AUV_ACOUSTIC_UPDATE,
                                                   VehicleMode.AUV_ABORT}),
        VehicleMode.AUV_ACOUSTIC_UPDATE: frozenset({VehicleMode.AUV_MISSION, VehicleMode.AUV_DEAD_RECKONING,
                                                    VehicleMode.AUV_ABORT}),
        VehicleMode.AUV_ABORT: frozenset({VehicleMode.AUV_SURFACE_RECOVERY, VehicleMode.IDLE}),
        VehicleMode.AUV_SURFACE_RECOVERY: frozenset({VehicleMode.IDLE}),
        VehicleMode.SAFE_MODE: frozenset({VehicleMode.IDLE}),
        VehicleMode.SOFTWARE_ESTOP: frozenset({VehicleMode.IDLE}),
    },
}


class VehicleModeManager:
    """Validated per-vehicle mode transitions with absolute software ESTOP precedence."""

    def __init__(
        self,
        vehicle_type: MarineVehicleType | str,
        *,
        bus: MarineEventBus | None = None,
    ) -> None:
        self.vehicle_type = MarineVehicleType(vehicle_type)
        self.bus = bus
        self.mode = VehicleMode.IDLE
        self.estop = False
        self.history: list[VehicleMode] = [self.mode]

    def set_estop(self, active: bool) -> None:
        self.estop = bool(active)
        if self.estop:
            self._force(VehicleMode.SOFTWARE_ESTOP)
        elif self.mode is VehicleMode.SOFTWARE_ESTOP:
            self._force(VehicleMode.IDLE)

    def transition(self, target: VehicleMode | str) -> bool:
        wanted = VehicleMode(target)
        if self.estop and wanted is not VehicleMode.IDLE:
            self._emit("ESTOP active; mode change denied")
            return False
        allowed = _MODE_TRANSITIONS[self.vehicle_type].get(self.mode, frozenset())
        if wanted not in allowed:
            self._emit(f"invalid mode transition {self.mode.value} -> {wanted.value}")
            return False
        self.mode = wanted
        self.history.append(wanted)
        self._emit(f"mode {wanted.value}")
        return True

    def _force(self, mode: VehicleMode) -> None:
        self.mode = mode
        self.history.append(mode)
        self._emit(f"forced mode {mode.value}")

    def _emit(self, detail: str) -> None:
        if self.bus is not None:
            self.bus.emit(MarineEventKind.VEHICLE_STATE,
                          detail=f"{self.vehicle_type.value}: {detail}",
                          payload={"vehicle_type": self.vehicle_type.value,
                                   "mode": self.mode.value, "estop": self.estop})


@dataclass
class RecoveryDecision:
    action: RecoveryAction
    reason: str
    abort_mission: bool = False
    recovery_status: RecoveryStatus = RecoveryStatus.NOT_REQUIRED
    notice: str = SOFTWARE_ESTOP_NOTICE
    simulated: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action.value, "reason": self.reason,
            "abort_mission": self.abort_mission,
            "recovery_status": self.recovery_status.value,
            "notice": self.notice, "simulated": self.simulated,
        }


class EmergencyRecoveryPolicy:
    """Maps observed faults to vehicle-specific recovery actions."""

    def __init__(self, policy: VehicleSafetyPolicy | None = None) -> None:
        self.policy = policy

    def evaluate(
        self,
        *,
        vehicle_type: MarineVehicleType | str,
        safety: SafetyDecision | None = None,
        gnss_available: bool | None = None,
        geofence_breached: bool | None = None,
        comm_loss: bool | None = None,
        leak_detected: bool = False,
        depth_limit_breached: bool = False,
        uncertainty_m: float | None = None,
        battery_pct: float | None = None,
        home_configured: bool = False,
        configured_depth_limit_m: float | None = None,
    ) -> RecoveryDecision:
        kind = MarineVehicleType(vehicle_type)
        pol = self.policy or SAFETY_POLICIES[kind]
        if safety is not None and safety.estop_software:
            return RecoveryDecision(RecoveryAction.SOFTWARE_ESTOP_REQUIRED,
                                    "software ESTOP latched; RESET required", abort_mission=True,
                                    recovery_status=RecoveryStatus.PENDING)
        lost = comm_loss if comm_loss is not None else (safety.comm_loss if safety else False)
        if leak_detected and pol.abort_on_leak:
            action = (RecoveryAction.TETHER_RECOVERY if kind is MarineVehicleType.ROV
                      else RecoveryAction.SURFACE_RECOVERY if kind is MarineVehicleType.AUV
                      else RecoveryAction.RETURN_TO_HOME)
            return RecoveryDecision(action, "leak alarm", abort_mission=True,
                                    recovery_status=RecoveryStatus.PENDING)
        if depth_limit_breached and pol.abort_on_depth_limit:
            action = (RecoveryAction.CONFIGURED_DEPTH_ASCENT
                      if configured_depth_limit_m is not None
                      else RecoveryAction.ABORT_MISSION)
            return RecoveryDecision(action, "configured depth limit exceeded", abort_mission=True,
                                    recovery_status=RecoveryStatus.PENDING)
        if pol.battery_reserve_pct is not None and battery_pct is not None:
            if battery_pct <= pol.battery_reserve_pct:
                return RecoveryDecision(RecoveryAction.ABORT_MISSION,
                                        "battery reserve threshold reached", abort_mission=True,
                                        recovery_status=RecoveryStatus.PENDING)
        if pol.max_uncertainty_m is not None and uncertainty_m is not None:
            if uncertainty_m > pol.max_uncertainty_m and pol.abort_on_uncertainty:
                return RecoveryDecision(RecoveryAction.ABORT_MISSION,
                                        "navigation uncertainty threshold exceeded",
                                        abort_mission=True, recovery_status=RecoveryStatus.PENDING)
        if kind is MarineVehicleType.USV:
            if gnss_available is False and pol.rth_on_gnss_loss:
                return RecoveryDecision(RecoveryAction.RETURN_TO_HOME if home_configured else RecoveryAction.HOLD_POSITION,
                                        "GNSS loss", recovery_status=RecoveryStatus.PENDING)
            if geofence_breached is True and pol.rth_on_geofence_breach:
                return RecoveryDecision(RecoveryAction.RETURN_TO_HOME if home_configured else RecoveryAction.HOLD_POSITION,
                                        "geofence breach", abort_mission=True,
                                        recovery_status=RecoveryStatus.PENDING)
            if lost:
                return RecoveryDecision(RecoveryAction.HOLD_POSITION, "communication loss",
                                        recovery_status=RecoveryStatus.PENDING)
        if kind is MarineVehicleType.ROV and lost:
            return RecoveryDecision(RecoveryAction.TETHER_RECOVERY, "tether/link interruption",
                                    recovery_status=RecoveryStatus.PENDING)
        if kind is MarineVehicleType.AUV and lost and pol.abort_on_comm_loss:
            return RecoveryDecision(RecoveryAction.SURFACE_RECOVERY, "communication loss with abort policy",
                                    abort_mission=True, recovery_status=RecoveryStatus.PENDING)
        return RecoveryDecision(RecoveryAction.NONE, "no recovery action required")


class MissionSafetyGate:
    """Applies safety policies to mission lifecycle and emits audit events."""

    def __init__(
        self,
        missions: MarineMissionManager,
        *,
        bus: MarineEventBus | None = None,
        policies: dict[MarineVehicleType, VehicleSafetyPolicy] | None = None,
    ) -> None:
        self.missions = missions
        self.bus = bus
        self.policies = dict(policies or SAFETY_POLICIES)
        self.last_recovery: RecoveryDecision | None = None

    def evaluate(
        self,
        mission_id: str,
        *,
        vehicle_type: MarineVehicleType | str,
        safety: SafetyDecision | None = None,
        **observations: Any,
    ) -> RecoveryDecision:
        policy = self.policies[MarineVehicleType(vehicle_type)]
        recovery = EmergencyRecoveryPolicy(policy).evaluate(
            vehicle_type=vehicle_type,
            safety=safety,
            configured_depth_limit_m=policy.configured_depth_limit_m,
            **observations,
        )
        self.last_recovery = recovery
        if recovery.abort_mission:
            try:
                if self.missions.status(mission_id).canonical_state not in ("ABORTED", "COMPLETED", "FAILED"):
                    self.missions.abort(mission_id, recovery.reason)
            except KeyError:
                pass
        if self.bus is not None and recovery.action is not RecoveryAction.NONE:
            self.bus.emit(MarineEventKind.RECOVERY, detail=recovery.reason,
                          severity="WARN", payload=recovery.to_dict())
        return recovery

    def diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "policies": {k.value: {
                "battery_reserve_pct": p.battery_reserve_pct,
                "configured_depth_limit_m": p.configured_depth_limit_m,
                "max_uncertainty_m": p.max_uncertainty_m,
                "abort_on_comm_loss": p.abort_on_comm_loss,
                "rth_on_gnss_loss": p.rth_on_gnss_loss,
                "notes": p.notes,
            } for k, p in sorted(self.policies.items(), key=lambda kv: kv[0].value)},
            "last_recovery": self.last_recovery.to_dict() if self.last_recovery else None,
            "notice": SOFTWARE_ESTOP_NOTICE,
        }


__all__ = [
    "EmergencyRecoveryPolicy",
    "MissionSafetyGate",
    "RecoveryAction",
    "RecoveryDecision",
    "SAFETY_POLICIES",
    "VehicleMode",
    "VehicleModeManager",
    "VehicleSafetyPolicy",
]
