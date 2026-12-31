"""A4 simulation backend registry with explicit evidence/status classification.

This module is a *registry of metadata only*.  It never starts a backend, never
launches Webots and never implements physics.  Backend entries point at already
existing implementations; unrun or unavailable runtime paths stay explicitly
labelled instead of being reported as a PASS.

Status vocabulary (see docs/SS_DRONEOS_MASTER_ARCHITECTURE.md):
  REAL_RUNTIME_VERIFIED - runtime executed and verified in this environment.
  PARTIAL_RUNTIME       - only partial/historical runtime evidence exists.
  SCAFFOLD_ONLY         - pure-Python bridge/stub; no real runtime behind it.
  NOT_INSTALLED         - required runtime binary/module is absent here.
  NOT_TESTED            - no runtime validation was ever performed here.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Optional

from ss_droneos.sdk.contracts import TelemetrySource

__all__ = [
    "BackendStatus",
    "BackendRegistration",
    "SimulationBackendRegistry",
    "build_default_registry",
    "DEFAULT_REGISTRY",
]


class BackendStatus(str, Enum):
    """Evidence level of a simulation backend (never a performance claim)."""

    REAL_RUNTIME_VERIFIED = "REAL_RUNTIME_VERIFIED"
    PARTIAL_RUNTIME = "PARTIAL_RUNTIME"
    SCAFFOLD_ONLY = "SCAFFOLD_ONLY"
    NOT_INSTALLED = "NOT_INSTALLED"
    NOT_TESTED = "NOT_TESTED"


@dataclass(frozen=True)
class BackendRegistration:
    """One backend entry.  Facets stay separate so no single label overclaims."""

    name: str
    status: BackendStatus
    source: TelemetrySource
    runtime_status: BackendStatus
    implementation_status: BackendStatus
    validation_status: BackendStatus
    runnable_in_process: bool
    detail: str = ""
    evidence: tuple[str, ...] = ()
    flight_result: str = ""
    factory: Optional[Callable[[], Any]] = None

    @property
    def statuses(self) -> frozenset[BackendStatus]:
        """Every classification attached to this backend."""
        return frozenset(
            {
                self.status,
                self.runtime_status,
                self.implementation_status,
                self.validation_status,
            }
        )

    def has_status(self, status: BackendStatus) -> bool:
        return status in self.statuses


class SimulationBackendRegistry:
    """Small ordered registry of backend metadata."""

    def __init__(self) -> None:
        self._items: dict[str, BackendRegistration] = {}

    def register(self, registration: BackendRegistration) -> BackendRegistration:
        if registration.name in self._items:
            raise ValueError(f"backend already registered: {registration.name}")
        self._items[registration.name] = registration
        return registration

    def get(self, name: str) -> BackendRegistration:
        try:
            return self._items[name]
        except KeyError as exc:
            raise KeyError(f"unknown simulation backend: {name}") from exc

    def all(self) -> tuple[BackendRegistration, ...]:
        return tuple(self._items.values())

    def names(self) -> tuple[str, ...]:
        return tuple(self._items)

    def by_status(self, status: BackendStatus) -> tuple[BackendRegistration, ...]:
        return tuple(item for item in self.all() if item.has_status(status))

    def by_source(self, source: TelemetrySource) -> tuple[BackendRegistration, ...]:
        return tuple(item for item in self.all() if item.source is source)

    def __contains__(self, name: object) -> bool:
        return name in self._items

    def __len__(self) -> int:
        return len(self._items)


def _load_simulation_hal() -> Any:
    """Lazily import the existing in-process HAL (never done at registration)."""
    from drone_os.hal.simulation import SimulationHAL

    return SimulationHAL


def build_default_registry() -> SimulationBackendRegistry:
    """Build the additive MVP registry; no backend is started or installed."""
    registry = SimulationBackendRegistry()

    registry.register(
        BackendRegistration(
            name="simulation_hal",
            status=BackendStatus.REAL_RUNTIME_VERIFIED,
            source=TelemetrySource.SIMULATED,
            runtime_status=BackendStatus.REAL_RUNTIME_VERIFIED,
            implementation_status=BackendStatus.REAL_RUNTIME_VERIFIED,
            validation_status=BackendStatus.REAL_RUNTIME_VERIFIED,
            runnable_in_process=True,
            detail=(
                "In-process deterministic kinematics + energy model. Its runtime is "
                "verified by unit tests; source is SIMULATED, not hardware and not "
                "flight certification."
            ),
            evidence=(
                "drone_os/hal/simulation.py",
                "tests/unit/test_simulation_hal.py",
                "docs/SS_DRONEOS_MASTER_ARCHITECTURE.md",
            ),
            factory=_load_simulation_hal,
        )
    )

    registry.register(
        BackendRegistration(
            name="ardupilot_sitl",
            status=BackendStatus.PARTIAL_RUNTIME,
            source=TelemetrySource.SITL,
            runtime_status=BackendStatus.PARTIAL_RUNTIME,
            implementation_status=BackendStatus.PARTIAL_RUNTIME,
            validation_status=BackendStatus.PARTIAL_RUNTIME,
            runnable_in_process=False,
            detail=(
                "Historical ArduPilot SITL evidence only; not re-executed in this "
                "milestone. No runtime PASS claim."
            ),
            evidence=("runs/ardupilot_missionplanner_audit_A2.md", "runs/sitl_arm_diag.txt"),
        )
    )

    registry.register(
        BackendRegistration(
            name="px4_sitl",
            status=BackendStatus.PARTIAL_RUNTIME,
            source=TelemetrySource.SITL,
            runtime_status=BackendStatus.PARTIAL_RUNTIME,
            implementation_status=BackendStatus.PARTIAL_RUNTIME,
            validation_status=BackendStatus.PARTIAL_RUNTIME,
            runnable_in_process=False,
            detail=(
                "PX4 SITL produced partial runtime evidence, but flight validation "
                "result was FAIL. No flight PASS claim."
            ),
            evidence=("runs/phase2_raw_offboard.txt", "runs/phase2_px4_safety.txt"),
            flight_result="FAIL",
        )
    )

    registry.register(
        BackendRegistration(
            name="webots",
            status=BackendStatus.NOT_INSTALLED,
            source=TelemetrySource.UNKNOWN,
            runtime_status=BackendStatus.NOT_INSTALLED,
            implementation_status=BackendStatus.SCAFFOLD_ONLY,
            validation_status=BackendStatus.NOT_TESTED,
            runnable_in_process=False,
            detail=(
                "Webots R2025a not installed; controller module unavailable. Only the "
                "pure-Python bridge/stub (SCAFFOLD_ONLY) is unit-tested. No world was "
                "opened, no process started, no sensor/actuator call executed: every "
                "real-Webots path remains NOT_TESTED. This registry never starts it."
            ),
            evidence=(
                "simulation/webots/README.md",
                "runs/SS_HD_WEBOTS_RUNTIME_READINESS.md",
            ),
        )
    )

    return registry


DEFAULT_REGISTRY = build_default_registry()
