"""Plugin discovery, validation, lifecycle coordination and isolation."""

from .manager import (
    DEFAULT_ALLOWED_PERMISSIONS,
    DOMAIN_COMPATIBILITY,
    LifecycleError,
    PluginManager,
)

__all__ = [
    "DEFAULT_ALLOWED_PERMISSIONS",
    "DOMAIN_COMPATIBILITY",
    "LifecycleError",
    "PluginManager",
]
