"""Marine safety supervision and cybersecurity interfaces (SIMULATED).

Implements authentication/authorization interfaces, secure configuration checks,
input validation, HMAC message integrity, sensor plausibility interface,
fault detection and isolation, watchdog interface, communication-loss
handling, software emergency-stop state, safe degraded modes, audit logging
and mission abort/recovery recommendations.

Software ESTOP is a state flag only and is **not** equivalent to physical power
isolation or a certified marine safety system.  No production mesh security is
claimed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping, Protocol, runtime_checkable

from .actuators import SOFTWARE_ESTOP_NOTICE
from .communication import MarineMessage, MarineMessageIntegrity
from .sensors import SensorBus
from .types import AuditRecord, FaultSeverity, LinkState, MarineFault, MarineSafetyState

SECRET_CONFIG_KEYS = frozenset(
    {"secret", "password", "token", "api_key", "private_key", "credential"}
)


class MarineRole(str, Enum):
    SYSTEM = "SYSTEM"
    OPERATOR = "OPERATOR"
    MISSION_AUTONOMY = "MISSION_AUTONOMY"
    SUPERVISOR = "SUPERVISOR"
    GUEST = "GUEST"


class MarinePermission(str, Enum):
    TELEMETRY_READ = "marine.telemetry.read"
    COMMAND_CONTROL = "marine.command.control"
    MISSION_CONTROL = "marine.mission.control"
    ESTOP = "marine.safety.estop"
    ESTOP_RESET = "marine.safety.estop.reset"
    CONFIG_WRITE = "marine.config.write"
    SAFETY_OVERRIDE = "marine.safety.override"


ROLE_PERMISSIONS: dict[MarineRole, frozenset[MarinePermission]] = {
    MarineRole.SYSTEM: frozenset(MarinePermission),
    MarineRole.SUPERVISOR: frozenset(
        {
            MarinePermission.TELEMETRY_READ,
            MarinePermission.COMMAND_CONTROL,
            MarinePermission.MISSION_CONTROL,
            MarinePermission.ESTOP,
            MarinePermission.ESTOP_RESET,
            MarinePermission.SAFETY_OVERRIDE,
        }
    ),
    MarineRole.OPERATOR: frozenset(
        {
            MarinePermission.TELEMETRY_READ,
            MarinePermission.COMMAND_CONTROL,
            MarinePermission.MISSION_CONTROL,
            MarinePermission.ESTOP,
        }
    ),
    MarineRole.MISSION_AUTONOMY: frozenset(
        {
            MarinePermission.TELEMETRY_READ,
            MarinePermission.MISSION_CONTROL,
        }
    ),
    MarineRole.GUEST: frozenset({MarinePermission.TELEMETRY_READ}),
}

ESTOP_RESET_ROLES = frozenset({MarineRole.SYSTEM, MarineRole.SUPERVISOR})


@dataclass(frozen=True)
class Principal:
    actor: str
    role: MarineRole
    authenticated: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "actor": self.actor,
            "role": self.role.value,
            "authenticated": self.authenticated,
        }


@runtime_checkable
class AuthenticatorInterface(Protocol):
    def authenticate(self, token: Any, now_s: float) -> Principal | None: ...


class StaticTokenAuthenticator:
    """HMAC-signed session token authenticator with explicit expiry.

    Tokens are ``actor:role:expires_at:hex_hmac``; no plaintext secret is
    stored in configuration.  Demo/simulation use only.
    """

    def __init__(self, secret: bytes, *, clock: Any = None) -> None:
        if not isinstance(secret, (bytes, bytearray)) or len(secret) == 0:
            raise ValueError("authentication secret must be non-empty bytes")
        self._secret = bytes(secret)
        self._clock = clock or time.time

    def issue(
        self,
        actor: str,
        role: MarineRole | str,
        *,
        ttl_s: float = 300.0,
        now_s: float | None = None,
    ) -> str:
        if ttl_s <= 0:
            raise ValueError("ttl_s must be > 0")
        now = self._clock() if now_s is None else float(now_s)
        exp = now + float(ttl_s)
        role_value = MarineRole(role).value
        body = f"{actor}:{role_value}:{exp:.6f}"
        digest = hmac.new(self._secret, body.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{body}:{digest}"

    def authenticate(self, token: Any, now_s: float) -> Principal | None:
        if not isinstance(token, str):
            return None
        parts = token.split(":")
        if len(parts) != 4:
            return None
        actor, role_value, exp_text, digest = parts
        body = f"{actor}:{role_value}:{exp_text}"
        expected = hmac.new(self._secret, body.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, digest):
            return None
        try:
            if float(now_s) > float(exp_text):
                return None
            role = MarineRole(role_value)
        except ValueError:
            return None
        return Principal(actor=actor, role=role, authenticated=True)


class AuthorizationPolicy:
    """Deny-by-default role/permission check."""

    def allows(self, principal: Principal | None, permission: MarinePermission) -> bool:
        if principal is None or not principal.authenticated:
            return False
        return permission in ROLE_PERMISSIONS.get(principal.role, frozenset())


@dataclass(frozen=True)
class WatchdogStatus:
    last_heartbeat_s: float | None = None
    timeout_s: float | None = None
    expired: bool = False
    checked_at_s: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "last_heartbeat_s": self.last_heartbeat_s,
            "timeout_s": self.timeout_s,
            "expired": self.expired,
            "checked_at_s": self.checked_at_s,
        }


class MarineWatchdog:
    """Software heartbeat watchdog; timeout_s=None means UNKNOWN/disabled."""

    def __init__(self, timeout_s: float | None = None) -> None:
        if timeout_s is not None and timeout_s <= 0:
            raise ValueError("watchdog timeout_s must be > 0 or None")
        self.timeout_s = timeout_s
        self._last_s: float | None = None

    def heartbeat(self, now_s: float) -> None:
        self._last_s = float(now_s)

    def check(self, now_s: float) -> WatchdogStatus:
        expired = (
            self.timeout_s is not None
            and self._last_s is not None
            and (float(now_s) - self._last_s) > float(self.timeout_s)
        )
        return WatchdogStatus(self._last_s, self.timeout_s, expired, float(now_s))


def validate_marine_config(config: Mapping[str, Any]) -> tuple[bool, tuple[str, ...]]:
    """Reject unsafe marine configuration before use.

    Denies embedded plaintext secrets, non-finite numeric values and non-mapping
    input.  Secrets must be injected out-of-band as bytes, never stored in
    configuration files.
    """

    if not isinstance(config, Mapping):
        return False, ("configuration must be a mapping",)
    issues: list[str] = []

    def walk(obj: Any, path: str) -> None:
        if isinstance(obj, Mapping):
            for key, value in obj.items():
                key_text = str(key)
                if key_text.lower() in SECRET_CONFIG_KEYS and value not in (None, ""):
                    issues.append(f"plaintext secret forbidden in configuration at {path}.{key_text}")
                walk(value, f"{path}.{key_text}" if path else key_text)
        elif isinstance(obj, (list, tuple)):
            for idx, value in enumerate(obj):
                walk(value, f"{path}[{idx}]")
        elif isinstance(obj, float) and not math.isfinite(obj):
            issues.append(f"non-finite numeric value at {path}")

    walk(config, "")
    return (not issues), tuple(issues)


def validate_command_input(payload: Mapping[str, Any]) -> tuple[bool, tuple[str, ...]]:
    """Validate untrusted marine command payload; deny-by-default on bad input."""

    if not isinstance(payload, Mapping):
        return False, ("command payload must be a mapping",)
    issues: list[str] = []
    for key, value in payload.items():
        name = str(key)
        if name.startswith("__"):
            # The trusted CommandGateway stamps __ssd_approval after admission.
            allowed_token = name == "__ssd_approval" and isinstance(value, str) and len(value) == 64
            if not allowed_token:
                issues.append(f"reserved payload key {name!r} is not user-settable")
            elif any(ch not in "0123456789abcdefABCDEF" for ch in value):
                issues.append("gateway approval token must be a 64-character hex digest")
        if isinstance(value, float) and not math.isfinite(value):
            issues.append(f"non-finite value for {name!r}")
        if name in ("depth_m", "configured_depth_limit_m") and value is not None:
            try:
                if float(value) < 0:
                    issues.append(f"{name} must be >= 0")
            except (TypeError, ValueError):
                issues.append(f"{name} must be numeric or None")
        if name == "battery_pct" and value is not None:
            try:
                if not (0.0 <= float(value) <= 100.0):
                    issues.append("battery_pct must be in [0, 100]")
            except (TypeError, ValueError):
                issues.append("battery_pct must be numeric or None")
        if name == "position_source" and str(value).upper() == "UNDERWATER_GNSS":
            issues.append("underwater GNSS is not an available positioning method")
    return (not issues), tuple(issues)


@dataclass
class SafetyDecision:
    state: MarineSafetyState
    faults: tuple[MarineFault, ...] = ()
    alarms: tuple[str, ...] = ()
    degraded: bool = False
    abort_recommended: bool = False
    recovery_recommended: bool = False
    estop_software: bool = False
    comm_loss: bool = False
    watchdog_expired: bool = False
    notice: str = SOFTWARE_ESTOP_NOTICE
    simulated: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "faults": [f.to_dict() for f in self.faults],
            "alarms": list(self.alarms),
            "degraded": self.degraded,
            "abort_recommended": self.abort_recommended,
            "recovery_recommended": self.recovery_recommended,
            "estop_software": self.estop_software,
            "comm_loss": self.comm_loss,
            "watchdog_expired": self.watchdog_expired,
            "notice": self.notice,
            "simulated": self.simulated,
        }


class MarineSafetySupervisor:
    """Central software safety supervisor for the Marine Domain."""

    def __init__(
        self,
        *,
        authenticator: AuthenticatorInterface | None = None,
        authorization: AuthorizationPolicy | None = None,
        integrity: MarineMessageIntegrity | None = None,
        sensor_bus: SensorBus | None = None,
        watchdog: MarineWatchdog | None = None,
        clock: Any = None,
    ) -> None:
        self.authenticator = authenticator
        self.authorization = authorization or AuthorizationPolicy()
        self.integrity = integrity or MarineMessageIntegrity()
        self.sensor_bus = sensor_bus
        self.watchdog = watchdog or MarineWatchdog()
        self._clock = clock or time.time
        self._estop = False
        self._comm_loss = False
        self._state = MarineSafetyState.NOMINAL
        self._faults: list[MarineFault] = []
        self._alarms: list[str] = []
        self._audit: list[AuditRecord] = []
        self._seq = 0

    def _now(self) -> float:
        return float(self._clock())

    def _next_id(self) -> str:
        self._seq += 1
        return f"marine-safety-{self._seq:06d}"

    def audit(self, actor: str, action: str, outcome: str, detail: str = "") -> AuditRecord:
        record = AuditRecord(self._now(), actor, action, outcome, detail)
        self._audit.append(record)
        return record

    def audit_log(self) -> tuple[AuditRecord, ...]:
        return tuple(self._audit)

    def authenticate(self, token: Any, now_s: float | None = None) -> Principal | None:
        now = self._now() if now_s is None else float(now_s)
        principal = None if self.authenticator is None else self.authenticator.authenticate(token, now)
        self.audit(
            "SYSTEM", "authenticate", "ACCEPTED" if principal else "REJECTED",
            principal.actor if principal else "invalid or expired token",
        )
        return principal

    def authorize(self, principal: Principal | None, permission: MarinePermission) -> bool:
        allowed = self.authorization.allows(principal, permission)
        self.audit(
            principal.actor if principal else "UNAUTHENTICATED",
            f"authorize:{permission.value}",
            "ALLOWED" if allowed else "DENIED",
        )
        return allowed

    def check_message(self, msg: MarineMessage) -> bool:
        valid = self.integrity.verify(msg)
        self.audit(msg.src, f"integrity:{msg.message_id}", "OK" if valid else "FAILED")
        return valid

    def validate_command(self, payload: Mapping[str, Any]) -> tuple[bool, tuple[str, ...]]:
        return validate_command_input(payload)

    def engage_estop(self, principal: Principal | None, reason: str = "") -> bool:
        allowed = self.authorize(principal, MarinePermission.ESTOP)
        if not allowed:
            return False
        self._estop = True
        self._state = MarineSafetyState.ESTOP_SOFTWARE
        self.audit(principal.actor if principal else "UNKNOWN", "engage_estop_software", "ENGAGED", reason)
        return True

    def reset_estop(self, principal: Principal | None, reason: str = "") -> bool:
        role = principal.role if principal else None
        if role not in ESTOP_RESET_ROLES or not self.authorize(principal, MarinePermission.ESTOP_RESET):
            self.audit(principal.actor if principal else "UNKNOWN", "reset_estop_software", "DENIED", reason)
            return False
        self._estop = False
        self._state = MarineSafetyState.NOMINAL
        self.audit(principal.actor if principal else "UNKNOWN", "reset_estop_software", "CLEARED", reason)
        return True

    @property
    def estop_software(self) -> bool:
        return self._estop

    @property
    def state(self) -> MarineSafetyState:
        return self._state

    def heartbeat(self, now_s: float | None = None) -> None:
        self.watchdog.heartbeat(self._now() if now_s is None else float(now_s))

    def report_fault(self, fault: MarineFault) -> None:
        self._faults.append(fault)
        self.audit("SYSTEM", f"fault:{fault.code}", fault.severity.value, fault.detail)

    def clear_faults(self, code: str | None = None) -> int:
        before = len(self._faults)
        if code is None:
            self._faults.clear()
        else:
            self._faults = [f for f in self._faults if f.code != code]
        return before - len(self._faults)

    def on_comm_loss(self, detail: str = "") -> None:
        self._comm_loss = True
        self.audit("SYSTEM", "comm_loss", "DETECTED", detail)

    def on_comm_restored(self, detail: str = "") -> None:
        self._comm_loss = False
        self.audit("SYSTEM", "comm_restored", "RECOVERED", detail)

    def evaluate(
        self,
        *,
        now_s: float | None = None,
        link_state: LinkState = LinkState.CONNECTED,
        battery_pct: float | None = None,
        battery_reserve_pct: float | None = None,
        depth_limit_breached: bool = False,
        geofence_breached: bool = False,
        leak_detected: bool = False,
        gnss_available: bool | None = None,
        mission_active: bool = False,
        comm_loss: bool | None = None,
    ) -> SafetyDecision:
        """Compute safety state from observed/estimated inputs (no hardware claims)."""

        now = self._now() if now_s is None else float(now_s)
        watchdog = self.watchdog.check(now)
        lost = self._comm_loss if comm_loss is None else bool(comm_loss)
        lost = lost or link_state in (LinkState.LOST, LinkState.PARTITIONED)
        if watchdog.expired:
            lost = True

        faults: list[MarineFault] = list(self._faults)
        alarms: list[str] = []
        degraded = False
        abort = False
        recovery = False

        if link_state is LinkState.DEGRADED:
            degraded = True
            alarms.append("COMM_LINK_DEGRADED")
        if lost:
            degraded = True
            alarms.append("COMM_LOSS")
            faults.append(
                MarineFault("COMM_LOSS", FaultSeverity.WARN, "communication", "link unavailable", at_s=now)
            )
        if watchdog.expired:
            degraded = True
            alarms.append("WATCHDOG_EXPIRED")
            faults.append(
                MarineFault("WATCHDOG_EXPIRED", FaultSeverity.CRITICAL, "watchdog", "heartbeat timeout", at_s=now)
            )
        if battery_pct is not None and battery_reserve_pct is not None and battery_pct <= battery_reserve_pct:
            degraded = True
            alarms.append("BATTERY_RESERVE_WARNING")
            if mission_active:
                abort = True
                recovery = True
        if depth_limit_breached:
            degraded = True
            alarms.append("CONFIGURED_DEPTH_LIMIT_BREACH")
            abort = True
            recovery = True
        if geofence_breached:
            degraded = True
            alarms.append("GEOFENCE_BREACH")
            abort = True
            recovery = True
        if leak_detected:
            degraded = True
            alarms.append("LEAK_ALARM")
            abort = True
            recovery = True
        if gnss_available is False:
            degraded = True
            alarms.append("GNSS_UNAVAILABLE")
        if self.sensor_bus is not None and self.sensor_bus.isolated():
            degraded = True
            for kind in self.sensor_bus.isolated():
                alarms.append(f"SENSOR_ISOLATED:{kind.value}")
                faults.append(
                    MarineFault("SENSOR_ISOLATED", FaultSeverity.WARN, kind.value,
                                "sensor isolated by plausibility gate", isolated=True, at_s=now)
                )

        critical = any(f.severity is FaultSeverity.CRITICAL for f in faults)
        if self._estop:
            state = MarineSafetyState.ESTOP_SOFTWARE
        elif abort:
            state = MarineSafetyState.ABORT
        elif recovery:
            state = MarineSafetyState.RECOVERY
        elif critical:
            state = MarineSafetyState.FAULT
        elif degraded:
            state = MarineSafetyState.DEGRADED if lost else MarineSafetyState.SAFE_MODE
        else:
            state = MarineSafetyState.NOMINAL
        self._state = state
        self._alarms = sorted(set(alarms))
        return SafetyDecision(
            state=state,
            faults=tuple(faults),
            alarms=tuple(sorted(set(alarms))),
            degraded=degraded,
            abort_recommended=abort,
            recovery_recommended=recovery,
            estop_software=self._estop,
            comm_loss=lost,
            watchdog_expired=watchdog.expired,
        )

    def diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "state": self._state.value,
            "estop_software": self._estop,
            "comm_loss": self._comm_loss,
            "fault_count": len(self._faults),
            "alarms": list(self._alarms),
            "watchdog": self.watchdog.check(self._now()).to_dict(),
            "audit_count": len(self._audit),
            "authenticator": "CONFIGURED" if self.authenticator is not None else "NOT_CONFIGURED",
            "message_integrity": self.integrity.status(),
            "notice": SOFTWARE_ESTOP_NOTICE,
        }


__all__ = [
    "ESTOP_RESET_ROLES",
    "ROLE_PERMISSIONS",
    "SECRET_CONFIG_KEYS",
    "SOFTWARE_ESTOP_NOTICE",
    "AuthenticatorInterface",
    "AuthorizationPolicy",
    "MarinePermission",
    "MarineRole",
    "MarineSafetySupervisor",
    "MarineWatchdog",
    "Principal",
    "SafetyDecision",
    "StaticTokenAuthenticator",
    "validate_command_input",
    "validate_marine_config",
    "WatchdogStatus",
]
