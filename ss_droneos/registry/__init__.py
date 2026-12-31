"""Domain-agnostic registries for the SS DroneOS core.

The registries store only frozen SDK types (``ss_droneos.sdk.contracts``) and
never import a concrete domain/plugin implementation.
"""

from .capability import CapabilityEntry, CapabilityRegistry
from .plugin import PluginRecord, PluginRegistry, PluginSnapshot
from .vehicle import VehicleRecord, VehicleRegistry, VehicleSnapshot

__all__ = [
    "CapabilityEntry",
    "CapabilityRegistry",
    "PluginRecord",
    "PluginRegistry",
    "PluginSnapshot",
    "VehicleRecord",
    "VehicleRegistry",
    "VehicleSnapshot",
]
