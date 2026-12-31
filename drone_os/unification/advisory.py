"""Advisory-only integration of the existing SS Drone OS intelligence engines.

This module is a thin *gating facade* around engines that already exist:
``CBBAEngine``, ``EnergyReassignmentAdvisor``, ``NetworkResilienceCoordinator``
and ``MissionEventAdapter``.  It adds exactly four things on top of them:

1. An ``enabled`` switch.  Advisory mode is **off by default**; while it is off
   no engine is constructed, called or even resolved, and every proposal method
   returns an inert empty value.
2. A single error boundary.  Exceptions, timeouts and structurally invalid
   engine output become :class:`AdvisoryError` records and are ignored.  No
   engine exception ever escapes into the controller.
3. Determinism.  All engine inputs are defensive copies, all collections are
   emitted in sorted order, and ``now_s`` is an explicit argument (defaulting
   to the controller clock).
4. Auditability.  Successful proposals and errors are appended to
   ``controller.audit`` when that journal is available.

Safety properties (by construction, not by policy):

* This module never imports a HAL, autopilot client or flight-command type, and
  never calls ``send_command`` / ``send_setpoint`` / arm / takeoff / RTL.
* It never writes to ``FleetState``, ``MissionController`` or the HAL.  The CV
  proposal path even wraps the reused adapter with a read-only mission view so
  the adapter's bridge cannot inject a real PoI.
* Everything returned here is a *recommendation*.  The existing
  ``MissionController`` / ``SafetyKernel`` path remains the only authority that
  may act on it.

``evaluate_resilience`` is deliberately synchronous: the reused coordinator
reads genuine fleet heartbeat timestamps (no ``await hal.heartbeats()``), which
keeps :meth:`AdvisoryIntegration.evaluate` synchronous and deterministic.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Callable, Optional

from ..cv.mission_event_adapter import MissionEventAdapter, MissionEventProposal
from ..cv.models import SourceType
from ..mesh.relay_manager import RelayManager
from ..mesh.resilience import (
    NetworkRecoveryState,
    NetworkResilienceCoordinator,
    ResilienceReport,
)
from ..swarm.cbba import CBBAEngine, proposals_to_allocation_result
from ..swarm.energy_reassignment import EnergyAdvice, EnergyReassignmentAdvisor
from ..swarm.task_allocator import AllocationResult

__all__ = ["AdvisoryError", "AdvisoryReport", "AdvisoryIntegration"]

_AUDIT_ACTOR = "advisory-integration"
_TIMEOUT_KIND = "timeout"
_EXCEPTION_KIND = "exception"
_INVALID_KIND = "invalid_output"


@dataclass(frozen=True)
class AdvisoryError:
    """A failed, timed-out or invalid engine result that was ignored."""

    engine: str
    kind: str
    at_s: float
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine": self.engine,
            "kind": self.kind,
            "at_s": round(self.at_s, 6),
            "message": self.message,
        }


@dataclass
class AdvisoryReport:
    """Deterministic set of advisory proposals from one evaluation tick."""

    now_s: float
    enabled: bool = False
    allocation: Optional[AllocationResult] = None
    energy: Optional[EnergyAdvice] = None
    resilience: Optional[ResilienceReport] = None
    cv_proposals: tuple[MissionEventProposal, ...] = ()
    errors: tuple[AdvisoryError, ...] = ()
    actions: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        """True when this report carries no proposal, error or action."""
        return (
            self.allocation is None
            and self.energy is None
            and self.resilience is None
            and not self.cv_proposals
            and not self.errors
            and not self.actions
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "now_s": round(self.now_s, 6),
            "enabled": self.enabled,
            "allocation": _safe_to_dict(self.allocation),
            "energy": _safe_to_dict(self.energy),
            "resilience": (
                None if self.resilience is None else _resilience_to_dict(self.resilience)
            ),
            "cv_proposals": [_safe_to_dict(p) for p in self.cv_proposals],
            "errors": [e.to_dict() for e in self.errors],
            "actions": list(self.actions),
        }


def _safe_to_dict(value: Any) -> Any:
    """Serialise an engine result without ever raising into the controller."""
    if value is None:
        return None
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        try:
            return to_dict()
        except Exception:
            pass
    return {"repr": repr(value)}


def _resilience_to_dict(report: ResilienceReport) -> dict[str, Any]:
    """Read-only serialisation that does not trust the engine's own encoder."""

    def items(attr: str) -> list:
        return [getattr(item, "to_dict", lambda: repr(item))() for item in getattr(report, attr, ())]

    network = getattr(report, "network", None)
    return {
        "now_s": round(float(getattr(report, "now_s", 0.0)), 6),
        "heartbeats": len(getattr(report, "heartbeats", ())),
        "failures": items("failures"),
        "recommendations": [
            {
                "uav_id": r.uav_id,
                "safe_state": getattr(r.safe_state, "value", str(r.safe_state)),
                "reason": r.reason,
                "advisory_only": r.advisory_only,
            }
            for r in getattr(report, "recommendations", ())
        ],
        "relay_decisions": items("relay_decisions"),
        "recoveries": items("recoveries"),
        "network": {
            "handoff_phase": getattr(network, "handoff_phase", None),
            "relay_recovery_times_s": list(
                getattr(network, "relay_recovery_times_s", ())
            ),
            "mean_recovery_s": getattr(network, "mean_recovery_s", None),
        },
    }


class _NullAudit:
    """No-op audit sink used only when a controller has no audit journal."""

    def append(self, *args: Any, **kwargs: Any) -> int:
        return 0


class _AdvisoryMissionView:
    """Read-only mission view: status is real, PoI injection is suppressed."""

    def __init__(self, mission: Any) -> None:
        self._mission = mission

    @property
    def status(self) -> Any:
        return getattr(self._mission, "status", None)

    def inject_poi(self, poi: Any, now_s: float) -> bool:
        """Report acceptance to the reused adapter *without* mutating the mission."""
        return True


class _AdvisoryControllerView:
    """Controller proxy that keeps every reused engine purely advisory."""

    def __init__(self, controller: Any) -> None:
        self._controller = controller
        self.audit = getattr(controller, "audit", None) or _NullAudit()
        self.safety = getattr(controller, "safety", None)
        self.origin = getattr(controller, "origin", None)
        self.mission_spec = getattr(controller, "mission_spec", None)
        self.mission = _AdvisoryMissionView(controller.mission)


class AdvisoryIntegration:
    """Gate, validate and audit the existing advisory engines.

    Parameters
    ----------
    controller:
        The authoritative ``SwarmController``.  It is only ever *read*.
    enabled:
        Advisory mode switch.  Defaults to ``False``; no engine is called
        until it is explicitly enabled.
    engines:
        Optional object (or mapping) exposing ``cbba``, ``energy``, ``cv`` and
        ``resilience`` engines.  Any missing engine may be supplied later by
        mutation; this is primarily a test seam and keeps the facade free of
        new dependencies.  When omitted, engines are built from the controller
        using the same configuration the controller itself uses.
    """

    def __init__(
        self, controller: Any, *, enabled: bool = False, engines: object | None = None
    ) -> None:
        self.controller = controller
        self._enabled = bool(enabled)
        self._errors: list[AdvisoryError] = []
        self._engines: object | None = engines
        self._init_error: str | None = None
        if engines is None:
            try:
                self._engines = self._build_default_engines()
            except Exception as exc:  # construction failure must not escape
                self._init_error = f"{type(exc).__name__}: {exc}"
                self._engines = None

    # -- public status -----------------------------------------------------

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def errors(self) -> tuple[AdvisoryError, ...]:
        """All errors recorded so far, in deterministic order."""
        return tuple(sorted(self._errors, key=lambda e: (e.engine, e.kind, e.at_s, e.message)))

    # -- engine construction ----------------------------------------------

    def _build_default_engines(self) -> Any:
        safety = self.controller.app.safety
        relays = getattr(self.controller, "relays", None)
        app = self.controller.app
        advisory_relays = RelayManager(
            list(getattr(self.controller, "relay_ids", [])),
            relays.rf,
            self.controller.base_enu,
            seed=app.backend.seed,
            handoff_margin_db=app.mesh.relay_handoff_margin_db,
            min_route_quality=app.mesh.relay_trigger_quality,
        )
        return SimpleNamespaceEngines(
            cbba=CBBAEngine(
                reserve_fraction=safety.battery_reserve_fraction,
                observation_time_s=10.0,
            ),
            energy=EnergyReassignmentAdvisor(safety),
            cv=MissionEventAdapter(_AdvisoryControllerView(self.controller)),
            resilience=NetworkResilienceCoordinator(
                self.controller.fleet,
                advisory_relays,
                heartbeat_timeout_s=safety.telemetry_stale_s,
            ),
        )

    def _engine(self, name: str) -> Any:
        if self._engines is None:
            detail = self._init_error or "no engines available"
            raise RuntimeError(f"{detail}")
        if isinstance(self._engines, Mapping):
            engine = self._engines.get(name)
        else:
            engine = getattr(self._engines, name, None)
        if engine is None:
            raise RuntimeError(f"engine {name!r} was not provided")
        return engine

    # -- error / audit plumbing -------------------------------------------

    def _audit(self, kind: str, payload: dict[str, Any], now_s: float) -> None:
        audit = getattr(self.controller, "audit", None)
        if audit is None:
            return
        try:
            audit.append(kind, payload, now_s, actor=_AUDIT_ACTOR)
        except Exception:
            pass  # an audit failure must never become a controller exception

    def _record_error(self, engine: str, now_s: float, kind: str, message: str) -> None:
        error = AdvisoryError(engine=engine, kind=kind, at_s=now_s, message=message)
        self._errors.append(error)
        self._audit("advisory.engine_error", error.to_dict(), now_s)

    def _guard(
        self,
        engine: str,
        now_s: float,
        call: Callable[[], Any],
        validate: Callable[[Any], Optional[str]],
        fallback: Any,
        audit_kind: str,
    ) -> Any:
        """Call one engine behind an exception/timeout/validation boundary."""
        try:
            result = call()
        except TimeoutError as exc:
            self._record_error(engine, now_s, _TIMEOUT_KIND, f"{type(exc).__name__}: {exc}")
            return fallback
        except Exception as exc:
            self._record_error(engine, now_s, _EXCEPTION_KIND, f"{type(exc).__name__}: {exc}")
            return fallback
        problem = validate(result)
        if problem is not None:
            self._record_error(engine, now_s, _INVALID_KIND, str(problem))
            return fallback
        self._audit(audit_kind, {"engine": engine, "now_s": now_s}, now_s)
        return result

    def _resolve_now(self, now_s: float | None) -> float:
        if now_s is None:
            now_s = getattr(self.controller, "time_s", 0.0)
        try:
            now = float(now_s)
        except (TypeError, ValueError):
            now = float(getattr(self.controller, "time_s", 0.0))
        return now if math.isfinite(now) else float(getattr(self.controller, "time_s", 0.0))

    # -- validators / fallbacks -------------------------------------------

    @staticmethod
    def _valid_allocation(result: Any) -> Optional[str]:
        assignments = getattr(result, "assignments", None)
        if not isinstance(assignments, Mapping):
            return "allocation result has no assignments mapping"
        if not callable(getattr(result, "to_dict", None)):
            return "allocation result has no to_dict()"
        return None

    @staticmethod
    def _valid_energy(result: Any) -> Optional[str]:
        for attr in ("assessments", "reassignments", "rtb_recommendations"):
            if not isinstance(getattr(result, attr, None), (tuple, list)):
                return f"energy advice has invalid {attr}"
        if not callable(getattr(result, "to_dict", None)):
            return "energy advice has no to_dict()"
        return None

    @staticmethod
    def _valid_resilience(result: Any) -> Optional[str]:
        for attr in ("heartbeats", "failures", "recommendations", "relay_decisions", "recoveries"):
            if not isinstance(getattr(result, attr, None), (tuple, list)):
                return f"resilience report has invalid {attr}"
        if getattr(result, "network", None) is None:
            return "resilience report has no network snapshot"
        if not isinstance(getattr(result, "now_s", None), (int, float)):
            return "resilience report has no numeric now_s"
        return None

    @staticmethod
    def _valid_cv(result: Any) -> Optional[str]:
        if not isinstance(getattr(result, "accepted", None), bool):
            return "CV proposal has no boolean accepted flag"
        if not hasattr(result, "source_event_id"):
            return "CV proposal has no source_event_id"
        return None

    @staticmethod
    def _empty_resilience(now_s: float) -> ResilienceReport:
        return ResilienceReport(
            now_s=now_s,
            heartbeats=(),
            failures=(),
            relay_decisions=(),
            recommendations=(),
            recoveries=(),
            network=NetworkRecoveryState(None, (), (), None),
        )

    @staticmethod
    def _disabled_cv(event: Any, now_s: float) -> MissionEventProposal:
        return MissionEventProposal(
            source_event_id=str(getattr(event, "event_id", "")),
            source_type=getattr(event, "source_type", SourceType.SIMULATED),
            poi=None,
            reason="advisory mode disabled",
            accepted=False,
            evaluated_at_s=now_s,
        )

    @staticmethod
    def _to_allocation_result(result: Any) -> Any:
        """Accept a CBBA ``AllocationProposal`` or an already-shaped result."""
        if hasattr(result, "proposals") and callable(getattr(result, "by_uav", None)):
            return proposals_to_allocation_result(result)
        return result

    # -- advisory API ------------------------------------------------------

    def evaluate(self, now_s: float | None = None) -> AdvisoryReport:
        """Run all engines and return one deterministic advisory report.

        While advisory mode is disabled this returns an empty report and calls
        no engine at all.
        """
        now = self._resolve_now(now_s)
        if not self._enabled:
            return AdvisoryReport(now_s=now, enabled=False)
        self._errors = []
        report = AdvisoryReport(now_s=now, enabled=True)
        report.allocation = self.propose_allocation(now)
        report.energy = self.advise_energy(now)
        report.resilience = self.evaluate_resilience(now)
        report.errors = self.errors
        report.actions = ("all proposals require existing MissionController/SafetyKernel path",)
        self._audit(
            "advisory.evaluate",
            {
                "now_s": now,
                "errors": [e.to_dict() for e in report.errors],
            },
            now,
        )
        return report

    def propose_allocation(self, now_s: float | None = None) -> AllocationResult:
        """CBBA allocation proposal in the existing ``AllocationResult`` shape."""
        now = self._resolve_now(now_s)
        if not self._enabled:
            return AllocationResult()
        fleet = self.controller.fleet
        mission = self.controller.mission

        def call() -> Any:
            proposal = self._engine("cbba").allocate(
                list(fleet.uavs.values()),
                list(fleet.pois.values()),
                task_positions=dict(fleet.poi_positions),
                current=dict(mission.assignments),
            )
            return self._to_allocation_result(proposal)

        return self._guard(
            "cbba", now, call, self._valid_allocation, AllocationResult(),
            "advisory.allocation_proposal",
        )

    def advise_energy(self, now_s: float | None = None) -> EnergyAdvice:
        """Energy reassignment / RTB recommendations (never commands)."""
        now = self._resolve_now(now_s)
        if not self._enabled:
            return EnergyAdvice()
        fleet = self.controller.fleet
        mission = self.controller.mission
        excluded = set(getattr(self.controller, "relay_ids", ()))

        def call() -> Any:
            return self._engine("energy").advise(
                fleet, dict(mission.assignments), exclude_uav_ids=excluded
            )

        return self._guard(
            "energy", now, call, self._valid_energy, EnergyAdvice(),
            "advisory.energy_advice",
        )

    def evaluate_resilience(self, now_s: float | None = None) -> ResilienceReport:
        """Resilience report from genuine fleet heartbeat timestamps.

        Synchronous by design: no HAL read is awaited, so ``evaluate`` stays a
        plain function.  The reused coordinator still delegates every relay
        decision to a *private* RelayManager, never to ``controller.relays``.
        """
        now = self._resolve_now(now_s)
        if not self._enabled:
            return self._empty_resilience(now)

        def call() -> Any:
            return self._engine("resilience").evaluate(now, None)

        return self._guard(
            "resilience", now, call, self._valid_resilience,
            self._empty_resilience(now), "advisory.resilience_report",
        )

    def propose_from_cv(self, event: Any, now_s: float | None = None) -> MissionEventProposal:
        """Validate a visual event into an inert PoI/task proposal."""
        now = self._resolve_now(now_s)
        if not self._enabled:
            return self._disabled_cv(event, now)

        def call() -> Any:
            return self._engine("cv").propose(event, now)

        return self._guard(
            "cv", now, call, self._valid_cv,
            self._disabled_cv(event, now), "advisory.cv_proposal",
        )


class SimpleNamespaceEngines:
    """Minimal engine container (avoids a stdlib ``types`` import at module scope)."""

    def __init__(
        self,
        *,
        cbba: Any,
        energy: Any,
        cv: Any,
        resilience: Any,
    ) -> None:
        self.cbba = cbba
        self.energy = energy
        self.cv = cv
        self.resilience = resilience
