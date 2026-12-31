"""Security primitives for SS DroneOS (additive package).

No import from ``drone_os``, ``hackathon`` or any domain plugin is permitted
here. Permissions are enforced by ``ss_droneos.safety.CommandGateway``; a
plugin cannot grant itself authority by importing this package.
"""

from .permissions import (
    CONTROL_KINDS,
    DEFAULT_GRANTS,
    PermissionPolicy,
    plugin_principal,
)

__all__ = [
    "CONTROL_KINDS",
    "DEFAULT_GRANTS",
    "PermissionPolicy",
    "plugin_principal",
]
