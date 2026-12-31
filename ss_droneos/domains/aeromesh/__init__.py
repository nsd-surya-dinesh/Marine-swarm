"""AeroMesh domain: AIR and LAND views of ONE SS-HD vehicle.

Everything here is SIMULATED.  No physical dog-clutch, transformation hardware
or GPS fix is claimed.  Command authority remains the A6 CommandGateway.
"""

from .hybrid import (
    AUTHORITY_NOTE,
    PHYSICAL_CLAIM,
    AeroMeshDomainPlugin,
    AeroMeshVehicle,
    TransitionStatus,
)

__all__ = [
    "AUTHORITY_NOTE",
    "PHYSICAL_CLAIM",
    "AeroMeshDomainPlugin",
    "AeroMeshVehicle",
    "TransitionStatus",
]
