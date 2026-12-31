"""Capability-based mission matching (contract evidence only).

A candidate is any duck-typed plugin/manifest-like object: a frozen
``PluginManifest``, a ``DomainPlugin``, a plain dict or a small fake used in
tests.  Matching reads declared capabilities/domain/vehicle types and scores
them against a mission's requirements.  It never probes hardware, never calls a
vehicle adapter and never converts a declared capability into a hardware claim.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

SCHEMA_VERSION = "1.0"
_NO_HARDWARE_CLAIM = "NONE (declared contract capabilities only)"


def _read(obj: Any, name: str, default: Any = None) -> Any:
    """Read a field or call a zero-argument accessor, tolerating fakes."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        value = obj.get(name, default)
    else:
        value = getattr(obj, name, default)
    if callable(value) and not isinstance(value, (type, Enum)):
        try:
            return value()
        except Exception:
            return default
    return value


def _text(value: Any) -> str:
    if isinstance(value, Enum):
        value = value.value
    return str(value).strip() if value is not None else ""


def _names(values: Any) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, dict):
        values = list(values.values())
    if isinstance(values, (str, bytes)):
        return (_text(values),) if _text(values) else ()
    items: list[str] = []
    try:
        for item in values:
            label = _text(item)
            if label:
                items.append(label)
    except TypeError:
        label = _text(values)
        if label:
            items.append(label)
    return tuple(items)


@dataclass(frozen=True)
class CapabilityView:
    name: str
    domain: str = ""
    simulated: bool | None = None
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "domain": self.domain,
            "simulated": self.simulated,
            "description": self.description,
        }


@dataclass(frozen=True)
class CandidateView:
    """Normalised, side-effect-free view of a plugin-like candidate."""

    name: str
    domain: str = ""
    capabilities: tuple[CapabilityView, ...] = ()
    vehicle_types: tuple[str, ...] = ()
    lifecycle_state: str = ""
    health: str = ""

    @property
    def capability_names(self) -> tuple[str, ...]:
        return tuple(cap.name for cap in self.capabilities)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "domain": self.domain,
            "capabilities": [cap.to_dict() for cap in self.capabilities],
            "vehicle_types": list(self.vehicle_types),
            "lifecycle_state": self.lifecycle_state,
            "health": self.health,
        }


@dataclass(frozen=True)
class MatchResult:
    """One scored candidate.  ``accepted`` requires every hard requirement."""

    candidate: CandidateView
    mission_id: str
    score: float
    matched: tuple[str, ...]
    missing: tuple[str, ...]
    preferred_matched: tuple[str, ...]
    domain_ok: bool
    vehicle_type_ok: bool
    accepted: bool
    reasons: tuple[str, ...] = ()
    hardware_claim: str = _NO_HARDWARE_CLAIM

    @property
    def plugin_name(self) -> str:
        return self.candidate.name

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugin_name": self.plugin_name,
            "mission_id": self.mission_id,
            "score": round(self.score, 6),
            "matched": list(self.matched),
            "missing": list(self.missing),
            "preferred_matched": list(self.preferred_matched),
            "domain_ok": self.domain_ok,
            "vehicle_type_ok": self.vehicle_type_ok,
            "accepted": self.accepted,
            "reasons": list(self.reasons),
            "hardware_claim": self.hardware_claim,
            "candidate": self.candidate.to_dict(),
        }


@dataclass(frozen=True)
class MatchOutcome:
    """Ranked accepted/rejected results for one mission."""

    mission_id: str
    accepted: tuple[MatchResult, ...] = ()
    rejected: tuple[MatchResult, ...] = ()
    best: MatchResult | None = None
    simulated_only: bool = True

    @property
    def all_requirements_met(self) -> bool:
        return bool(self.accepted)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "mission_id": self.mission_id,
            "accepted": [result.to_dict() for result in self.accepted],
            "rejected": [result.to_dict() for result in self.rejected],
            "best": self.best.to_dict() if self.best is not None else None,
            "all_requirements_met": self.all_requirements_met,
            "simulated_only": self.simulated_only,
            "hardware_claim": _NO_HARDWARE_CLAIM,
        }


class CapabilityMatcher:
    """Score declared plugin capabilities against mission requirements."""

    #: Deterministic weights summing to 1.0 (soft/preferred capability bonus
    #: is folded into the base capability component).
    def __init__(self, *, case_sensitive: bool = False) -> None:
        self.case_sensitive = bool(case_sensitive)

    def _key(self, value: str) -> str:
        return value if self.case_sensitive else value.casefold()

    @staticmethod
    def candidate_view(candidate: Any) -> CandidateView:
        """Build a normalised view without mutating or invoking the candidate."""
        manifest = _read(candidate, "manifest")
        source = manifest if manifest is not None else candidate

        name = _text(_read(source, "name", default=_read(candidate, "name"))) or "UNKNOWN"
        domain = _text(
            _read(source, "domain", default=_read(candidate, "domain"))
        ) or "UNKNOWN"
        lifecycle = _text(
            _read(candidate, "state", default=_read(candidate, "lifecycle_state"))
        )
        health_raw = _read(candidate, "health")
        if hasattr(health_raw, "status"):
            health_raw = health_raw.status
        health = _text(health_raw)

        raw_capabilities = _read(source, "capabilities", default=())
        if raw_capabilities is None:
            raw_capabilities = ()
        if isinstance(raw_capabilities, dict):
            raw_capabilities = list(raw_capabilities.values())
        if isinstance(raw_capabilities, (str, bytes)):
            raw_capabilities = (raw_capabilities,)

        capabilities: list[CapabilityView] = []
        try:
            iterator = iter(raw_capabilities)
        except TypeError:
            iterator = iter((raw_capabilities,))
        for item in iterator:
            if hasattr(item, "model_dump"):
                data = item.model_dump()
                cap_name = _text(data.get("name", ""))
                cap_domain = _text(data.get("domain", ""))
                simulated = data.get("simulated")
                description = _text(data.get("description", ""))
            elif isinstance(item, dict):
                cap_name = _text(item.get("name", ""))
                cap_domain = _text(item.get("domain", ""))
                simulated = item.get("simulated")
                description = _text(item.get("description", ""))
            else:
                cap_name = _text(item)
                cap_domain = domain
                simulated = None
                description = ""
            if not cap_name:
                continue
            capabilities.append(
                CapabilityView(
                    name=cap_name,
                    domain=cap_domain,
                    simulated=bool(simulated) if isinstance(simulated, bool) else None,
                    description=description,
                )
            )

        vehicle_types = _names(_read(source, "supported_vehicle_types", default=()))
        return CandidateView(
            name=name,
            domain=domain,
            capabilities=tuple(sorted(capabilities, key=lambda c: (c.name, c.domain))),
            vehicle_types=tuple(sorted(set(vehicle_types))),
            lifecycle_state=lifecycle,
            health=health,
        )

    def match_one(self, mission: Any, candidate: Any) -> MatchResult:
        """Score a single candidate; no hardware capability is inferred."""
        mission_id = _text(_read(mission, "id", default=_read(mission, "mission_id")))
        requirements = _names(_read(mission, "requirements", default=()))
        preferred = _names(_read(mission, "capabilities", default=()))
        required_domain = _text(_read(mission, "required_domain"))
        required_vehicle_types = _names(_read(mission, "required_vehicle_types", default=()))

        view = self.candidate_view(candidate)
        available = {self._key(name) for name in view.capability_names}
        available_domains = {self._key(cap.domain) for cap in view.capabilities if cap.domain}

        matched: list[str] = []
        missing: list[str] = []
        for requirement in requirements:
            if self._key(requirement) in available:
                matched.append(requirement)
            else:
                missing.append(requirement)

        preferred_hits = tuple(name for name in preferred if self._key(name) in available)
        domain_ok = (
            not required_domain
            or self._key(required_domain) == self._key(view.domain)
            or self._key(required_domain) in available_domains
        )
        vehicle_keys = {self._key(vt) for vt in view.vehicle_types}
        vehicle_type_ok = (
            not required_vehicle_types
            or any(self._key(vt) in vehicle_keys for vt in required_vehicle_types)
        )
        accepted = not missing and domain_ok and vehicle_type_ok

        base = len(matched) / len(requirements) if requirements else 1.0
        soft = len(preferred_hits) / len(preferred) if preferred else 0.0
        score = min(1.0, max(0.0, 0.80 * base + 0.10 * float(domain_ok) + 0.10 * float(vehicle_type_ok) + 0.05 * soft))

        reasons: list[str] = []
        if missing:
            reasons.append("missing required capabilities: " + ", ".join(missing))
        if not domain_ok:
            reasons.append(f"domain {view.domain!r} does not satisfy {required_domain!r}")
        if not vehicle_type_ok:
            reasons.append("supported vehicle types do not intersect mission requirement")
        if accepted:
            reasons.append("all hard requirements satisfied by declared contract capabilities")
        reasons.append(_NO_HARDWARE_CLAIM)

        return MatchResult(
            candidate=view,
            mission_id=mission_id,
            score=score,
            matched=tuple(matched),
            missing=tuple(missing),
            preferred_matched=preferred_hits,
            domain_ok=domain_ok,
            vehicle_type_ok=vehicle_type_ok,
            accepted=accepted,
            reasons=tuple(reasons),
        )

    def match(self, mission: Any, candidates: Any) -> MatchOutcome:
        """Return ranked accepted/rejected results for ``mission``."""
        mission_id = _text(_read(mission, "id", default=_read(mission, "mission_id")))
        if candidates is None:
            candidates = ()
        if isinstance(candidates, dict):
            candidates = list(candidates.values())
        try:
            iterator = iter(candidates)
        except TypeError:
            iterator = iter((candidates,))

        results = [self.match_one(mission, candidate) for candidate in iterator]
        accepted = tuple(
            sorted((r for r in results if r.accepted), key=lambda r: (-r.score, r.plugin_name))
        )
        rejected = tuple(
            sorted((r for r in results if not r.accepted), key=lambda r: r.plugin_name)
        )
        best = accepted[0] if accepted else None
        flags = [cap.simulated for result in results for cap in result.candidate.capabilities]
        simulated_only = bool(flags) and all(flag is not False for flag in flags)
        return MatchOutcome(
            mission_id=mission_id,
            accepted=accepted,
            rejected=rejected,
            best=best,
            simulated_only=simulated_only,
        )

    # Convenient alias used by the service.
    rank = match


__all__ = [
    "CapabilityMatcher",
    "CapabilityView",
    "CandidateView",
    "MatchOutcome",
    "MatchResult",
]
