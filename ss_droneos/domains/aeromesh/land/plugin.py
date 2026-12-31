"""LAND domain plugin adapter for the SS-HD vehicle.

Implements the frozen ``DomainPlugin`` and ``CommandHandler`` surfaces.  It is
a replaceable view of the shared :class:`AeroMeshVehicle`; it does not own a
second simulator or command authority.  All telemetry is SIMULATED and all
commands must already be approved by the A6 CommandGateway.
"""

from __future__ import annotations

from ss_droneos.sdk.contracts import Capability, DomainKind

from ..hybrid import AeroMeshDomainPlugin

_LAND_CAPABILITIES: tuple[Capability, ...] = (
    Capability(
        name="ground_drive",
        domain=DomainKind.LAND,
        description="Translate gateway-approved ground-mode commands (SIMULATED).",
        simulated=True,
    ),
    Capability(
        name="ground_telemetry",
        domain=DomainKind.LAND,
        description="Expose LAND-mode telemetry envelopes with local x/y/z (SIMULATED).",
        simulated=True,
    ),
    Capability(
        name="motor_rpm_telemetry",
        domain=DomainKind.LAND,
        description="Expose four shared motor RPM channels (SIMULATED).",
        simulated=True,
    ),
    Capability(
        name="mode_transition",
        domain=DomainKind.LAND,
        description="Return simulated AIR/LAND transition status; no physical claim.",
        simulated=True,
    ),
)


class LandPlugin(AeroMeshDomainPlugin):
    """LAND/TERRAIN view of the single SS-HD vehicle identity."""

    DOMAIN = DomainKind.LAND
    PLUGIN_NAME = "aeromesh.land"
    VERSION = "1.0.0"
    CAPABILITIES = _LAND_CAPABILITIES


__all__ = ["LandPlugin"]
