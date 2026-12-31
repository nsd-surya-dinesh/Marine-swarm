"""Domain-agnostic OS core: config, health, lifecycle coordination."""

from .config import (
    DEFAULT_CONFIG,
    CoreConfig,
    default_config,
    deep_merge,
    load_config,
)
from .health import HealthMonitor, worst_status
from .services import CoreServices

__all__ = [
    "DEFAULT_CONFIG",
    "CoreConfig",
    "CoreServices",
    "HealthMonitor",
    "default_config",
    "deep_merge",
    "load_config",
    "worst_status",
]
