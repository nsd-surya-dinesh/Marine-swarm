"""SS DroneOS safety: single command authority, lease, ESTOP and faults.

Software-only safety. These modules never import ``drone_os`` or ``hackathon``
and never touch a frozen contract. The injected command handler is the only
object that may act on a vehicle, and it is called only by ``CommandGateway``.
"""

from .estop import ESTOP_RESET_SOURCES, EstopLatch, EstopRecord
from .faults import (
    PROPULSION_EPS_RPM,
    SOFTWARE_ONLY_NOTE,
    Reason,
    SafetyFault,
)
from .gateway import (
    CONTROLLED_KINDS,
    MODE_KINDS,
    SUPPORTED_KINDS,
    CommandGateway,
    CommandKind,
)
from .lease import PRIVILEGED_SOURCES, CommandLease, LeaseManager

__all__ = [
    "CONTROLLED_KINDS",
    "ESTOP_RESET_SOURCES",
    "MODE_KINDS",
    "PRIVILEGED_SOURCES",
    "PROPULSION_EPS_RPM",
    "SOFTWARE_ONLY_NOTE",
    "SUPPORTED_KINDS",
    "CommandGateway",
    "CommandKind",
    "CommandLease",
    "EstopLatch",
    "EstopRecord",
    "LeaseManager",
    "Reason",
    "SafetyFault",
]
