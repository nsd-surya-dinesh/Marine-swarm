"""AeroMesh MESH domain — SIMULATED mesh networking only.

No real radio, TLS, authentication or encryption is implemented or claimed.
All telemetry is labelled ``SIMULATED`` and all security hooks report
``NOT_IMPLEMENTED``.  Physics and ETX routing are delegated to
``drone_os.mesh``; this package only adds a simulated fault overlay and the
frozen-domain-plugin adapter.
"""

from .links import (
    LinkCondition,
    LinkHealth,
    LinkHealthMonitor,
    MeshRoutingFacade,
    SimulatedDelivery,
    SimulatedDeliveryStatus,
    SimulatedMessage,
)
from .peers import PeerRegistry, SimPeer, normalize_peer_id
from .plugin import MeshDomainPlugin, MeshPlugin
from .security import SecurityCapability, SecurityPolicy, SecurityResult

__all__ = [
    "LinkCondition",
    "LinkHealth",
    "LinkHealthMonitor",
    "MeshDomainPlugin",
    "MeshPlugin",
    "MeshRoutingFacade",
    "PeerRegistry",
    "SecurityCapability",
    "SecurityPolicy",
    "SecurityResult",
    "SimPeer",
    "SimulatedDelivery",
    "SimulatedDeliveryStatus",
    "SimulatedMessage",
    "normalize_peer_id",
]
