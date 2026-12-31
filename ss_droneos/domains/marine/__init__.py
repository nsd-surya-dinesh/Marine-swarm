"""Modular Marine Domain plugin for SS DroneOS (SIMULATED software only).

Supports USV, ROV and AUV capability profiles over shared marine services while
preserving the frozen schema-1.0 plugin contract.  No hardware, depth rating,
thruster specification, acoustic performance or physical validation is claimed.
"""

from __future__ import annotations

from .actuators import ActuatorAck, ActuatorBus, ActuatorCommand, ThrusterAllocation
from .config import (
    MarineDomainConfig,
    MarineSecurityConfig,
    MarineSensorConfig,
    MarineTransportConfig,
    MarineVehicleProfileConfig,
    load_marine_config,
    redacted_config,
    validate_marine_domain_config,
)
from .events import MarineEvent, MarineEventBus, MarineEventKind
from .hal import DriverKind, DriverManager, DriverSpec, DriverState, MarineDriver, SimulatedDriver
from .registry import MarineVehicleDescriptor, MarineVehicleRegistry
from .communication import (
    DeliveryStatus,
    MarineDelivery,
    MarineLinkMonitor,
    MarineMessage,
    MarineMessageIntegrity,
    MarineMeshTransport,
    MarineNode,
    TransportProfile,
)
from .environment import WaterEnvironment
from .gcs import MarineGCSDataSource, MarineGCSView
from .mesh import (
    MARINE_MESH_VERSION,
    AckPolicy,
    AdapterState,
    BandwidthScheduler,
    Fragmenter,
    LinkQualityTracker,
    MarineFrame,
    MarineMeshNode,
    MeshSendResult,
    Reassembler,
    RouteDiscovery,
    SimulatedTransportAdapter,
    TransportAdapter,
    TransportCapabilities,
)
from .mission import MarineMissionManager, MarineMissionPlan, MarineMissionStatus, MissionStep
from .navigation import MarinePose6DOF, SurfaceNavigator, UnderwaterNavigator
from .plugin import MarineDomainPlugin, MarinePlugin
from .safety import MarineSafetySupervisor, MarineWatchdog, StaticTokenAuthenticator
from .sensors import SensorBus, SensorSample, SimulatedSensor
from .simulation import MarineScenarioRunner, ScenarioResult
from .types import (
    CAPABILITY_PROFILES,
    MARINE_DOMAIN,
    LinkState,
    MarineSafetyState,
    MarineVehicleConfig,
    MarineVehicleType,
    MessagePriority,
    PositionKind,
    TransportKind,
)
from .vehicle import AUV, ROV, USV, MarineVehicle

__all__ = [
    "AUV",
    "CAPABILITY_PROFILES",
    "MARINE_DOMAIN",
    "MARINE_MESH_VERSION",
    "ROV",
    "USV",
    "ActuatorAck",
    "ActuatorBus",
    "ActuatorCommand",
    "DeliveryStatus",
    "DriverKind",
    "DriverManager",
    "DriverSpec",
    "DriverState",
    "LinkState",
    "MarineDelivery",
    "MarineDomainConfig",
    "MarineDomainPlugin",
    "MarineDriver",
    "MarineEvent",
    "MarineEventBus",
    "MarineEventKind",
    "MarineGCSDataSource",
    "MarineGCSView",
    "MarineFrame",
    "MarineLinkMonitor",
    "MarineMeshNode",
    "MarineMessage",
    "MarineMessageIntegrity",
    "MarineMeshTransport",
    "MarineMissionManager",
    "MarineMissionPlan",
    "MarineMissionStatus",
    "MarineNode",
    "MarinePlugin",
    "MarinePose6DOF",
    "MarineSafetyState",
    "MarineSafetyConfig",
    "MarineSafetySupervisor",
    "MarineScenarioRunner",
    "MarineSensorConfig",
    "MarineVehicle",
    "MarineVehicleConfig",
    "MarineVehicleDescriptor",
    "MarineVehicleProfileConfig",
    "MarineVehicleRegistry",
    "MarineVehicleType",
    "MeshSendResult",
    "MessagePriority",
    "MissionStep",
    "PositionKind",
    "ScenarioResult",
    "SensorBus",
    "SensorSample",
    "SimulatedDriver",
    "SimulatedSensor",
    "SimulatedTransportAdapter",
    "TransportAdapter",
    "TransportCapabilities",
    "StaticTokenAuthenticator",
    "SurfaceNavigator",
    "ThrusterAllocation",
    "TransportKind",
    "TransportProfile",
    "UnderwaterNavigator",
    "WaterEnvironment",
    "MarineWatchdog",
    "load_marine_config",
    "redacted_config",
    "validate_marine_domain_config",
]
