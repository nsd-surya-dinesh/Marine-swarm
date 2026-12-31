"""AIR domain plugin adapter for the SS-HD vehicle.

Implements the frozen ``DomainPlugin`` and ``CommandHandler`` surfaces.  It is
a replaceable view of the shared :class:`AeroMeshVehicle`; it does not own a
second simulator or command authority.  All telemetry is SIMULATED and all
commands must already be approved by the A6 CommandGateway.
"""

from __future__ import annotations

from ss_droneos.sdk.contracts import Capability, DomainKind

from ..hybrid import AeroMeshDomainPlugin

_AIR_CAPABILITIES: tuple[Capability, ...] = (
    Capability(
        name="flight_control",
        domain=DomainKind.AIR,
        description="Translate gateway-approved flight-mode commands (SIMULATED).",
        simulated=True,
    ),
    Capability(
        name="air_telemetry",
        domain=DomainKind.AIR,
        description="Expose AIR-mode telemetry envelopes with local x/y/z (SIMULATED).",
        simulated=True,
    ),
    Capability(
        name="motor_rpm_telemetry",
        domain=DomainKind.AIR,
        description="Expose four shared motor RPM channels (SIMULATED).",
        simulated=True,
    ),
    Capability(
        name="mode_transition",
        domain=DomainKind.AIR,
        description="Return simulated AIR/LAND transition status; no physical claim.",
        simulated=True,
    ),
)


class AirPlugin(AeroMeshDomainPlugin):
    """AIR view of the single SS-HD vehicle identity."""

    DOMAIN = DomainKind.AIR
    PLUGIN_NAME = "aeromesh.air"
    VERSION = "1.0.0"
    CAPABILITIES = _AIR_CAPABILITIES


__all__ = ["AirPlugin"]
