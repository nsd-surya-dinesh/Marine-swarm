"""Fault taxonomy and stable rejection reasons for SS DroneOS safety.

This module is part of the additive ``ss_droneos`` package. It does not import
or modify any frozen contract, ``hackathon`` or ``drone_os`` module.

All strings here are stable, machine-readable rejection reasons emitted on
``AckEnvelope.reason`` and in ``EventEnvelope.detail`` by ``CommandGateway``.
They are deliberately plain strings so that callers never need to import a
domain-specific exception type.

SOFTWARE-ONLY: this module models admission control and software interlocks.
No physical propeller inhibit, dog-clutch engagement, hardware arming or
flight claim is made anywhere in this package.
"""

from __future__ import annotations

from enum import Enum


class Reason(str, Enum):
    """Stable reason codes used by the command gateway."""

    UNSUPPORTED_COMMAND = "UNSUPPORTED_COMMAND"
    UNSUPPORTED_SOURCE = "UNSUPPORTED_SOURCE"
    DUPLICATE_COMMAND_ID = "DUPLICATE_COMMAND_ID"
    COMMAND_EXPIRED = "COMMAND_EXPIRED"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    NOT_CONTROL_OWNER = "NOT_CONTROL_OWNER"
    LEASE_EXPIRED = "LEASE_EXPIRED"
    EMERGENCY_STOP_ACTIVE = "EMERGENCY_STOP_ACTIVE"
    SOURCE_NOT_AUTHORIZED = "SOURCE_NOT_AUTHORIZED"
    LINK_LOST = "LINK_LOST"
    STALE_TELEMETRY = "STALE_TELEMETRY"
    TELEMETRY_UNAVAILABLE = "TELEMETRY_UNAVAILABLE"
    PROPULSION_MUTEX = "PROPULSION_MUTEX"
    PROPULSION_NOT_STOPPED = "PROPULSION_NOT_STOPPED"
    TRANSITION_NOT_AUTHORIZED = "TRANSITION_NOT_AUTHORIZED"
    DOMAIN_SAFETY_REJECTED = "DOMAIN_SAFETY_REJECTED"
    HANDLER_ERROR = "HANDLER_ERROR"


# Module-level aliases keep call sites terse and avoid an Enum import in tests.
UNSUPPORTED_COMMAND = Reason.UNSUPPORTED_COMMAND.value
UNSUPPORTED_SOURCE = Reason.UNSUPPORTED_SOURCE.value
DUPLICATE_COMMAND_ID = Reason.DUPLICATE_COMMAND_ID.value
COMMAND_EXPIRED = Reason.COMMAND_EXPIRED.value
PERMISSION_DENIED = Reason.PERMISSION_DENIED.value
NOT_CONTROL_OWNER = Reason.NOT_CONTROL_OWNER.value
LEASE_EXPIRED = Reason.LEASE_EXPIRED.value
EMERGENCY_STOP_ACTIVE = Reason.EMERGENCY_STOP_ACTIVE.value
SOURCE_NOT_AUTHORIZED = Reason.SOURCE_NOT_AUTHORIZED.value
LINK_LOST = Reason.LINK_LOST.value
STALE_TELEMETRY = Reason.STALE_TELEMETRY.value
TELEMETRY_UNAVAILABLE = Reason.TELEMETRY_UNAVAILABLE.value
PROPULSION_MUTEX = Reason.PROPULSION_MUTEX.value
PROPULSION_NOT_STOPPED = Reason.PROPULSION_NOT_STOPPED.value
TRANSITION_NOT_AUTHORIZED = Reason.TRANSITION_NOT_AUTHORIZED.value
DOMAIN_SAFETY_REJECTED = Reason.DOMAIN_SAFETY_REJECTED.value
HANDLER_ERROR = Reason.HANDLER_ERROR.value


class SafetyFault(Exception):
    """Internal fault raised when a safety invariant cannot be established.

    ``CommandGateway`` never lets this escape as an unacknowledged condition:
    it is converted into a fail-closed rejection and an audit event.
    """

    def __init__(self, reason: Reason | str, detail: str = "") -> None:
        self.reason = Reason(reason).value if isinstance(reason, Reason) else str(reason)
        self.detail = detail
        super().__init__(f"{self.reason}: {detail}" if detail else self.reason)


PROPULSION_EPS_RPM = 1.0
"""Software interlock threshold: rpm at or below this is considered stopped/idle."""

SOFTWARE_ONLY_NOTE = (
    "Software-only admission control and propulsion interlock. No physical "
    "propeller-inhibit, clutch/dog engagement, hardware arming or flight is "
    "implemented or claimed by ss_droneos.safety."
)

__all__ = [
    "Reason",
    "SafetyFault",
    "PROPULSION_EPS_RPM",
    "SOFTWARE_ONLY_NOTE",
    "UNSUPPORTED_COMMAND",
    "UNSUPPORTED_SOURCE",
    "DUPLICATE_COMMAND_ID",
    "COMMAND_EXPIRED",
    "PERMISSION_DENIED",
    "NOT_CONTROL_OWNER",
    "LEASE_EXPIRED",
    "EMERGENCY_STOP_ACTIVE",
    "SOURCE_NOT_AUTHORIZED",
    "LINK_LOST",
    "STALE_TELEMETRY",
    "TELEMETRY_UNAVAILABLE",
    "PROPULSION_MUTEX",
    "PROPULSION_NOT_STOPPED",
    "TRANSITION_NOT_AUTHORIZED",
    "DOMAIN_SAFETY_REJECTED",
    "HANDLER_ERROR",
]
