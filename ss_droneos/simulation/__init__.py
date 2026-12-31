"""A4 simulation and digital-twin layer for SS DroneOS.

Everything here is an additive wrapper over existing implementations:

* :mod:`backend` classifies backends by evidence level and never starts Webots.
* :mod:`adapters` bridges ``hackathon.sim.Simulator`` into frozen envelopes.
* :mod:`faults`, :mod:`scenario` and :mod:`recording` provide injection,
  scenario configuration and JSONL record/replay.

No second physics simulator is implemented.  Webots runtime remains
NOT_INSTALLED / SCAFFOLD_ONLY / NOT_TESTED.
"""

from .adapters import ClockSource, SimulationAdapter, map_telemetry_to_envelope
from .backend import (
    BackendRegistration,
    BackendStatus,
    DEFAULT_REGISTRY,
    SimulationBackendRegistry,
    build_default_registry,
)
from .faults import ActiveFault, FaultInjector, FaultKind, FaultSpec
from .recording import RECORDING_VERSION, TelemetryRecorder, iter_telemetry, replay_telemetry
from .scenario import ScenarioConfig, ScenarioFault, load_scenario, run_scenario, save_scenario

__all__ = [
    "ActiveFault",
    "BackendRegistration",
    "BackendStatus",
    "ClockSource",
    "DEFAULT_REGISTRY",
    "FaultInjector",
    "FaultKind",
    "FaultSpec",
    "RECORDING_VERSION",
    "ScenarioConfig",
    "ScenarioFault",
    "SimulationAdapter",
    "SimulationBackendRegistry",
    "TelemetryRecorder",
    "build_default_registry",
    "iter_telemetry",
    "load_scenario",
    "map_telemetry_to_envelope",
    "replay_telemetry",
    "run_scenario",
    "save_scenario",
]
