"""Plugin lifecycle manager.

States follow the frozen contract exactly:
``DISCOVERED -> VALIDATED -> REGISTERED -> STARTING -> ACTIVE -> DEGRADED
-> STOPPING -> STOPPED`` with ``FAILED`` as an error state.

Validation is adversarial and fails closed: bad schema, undeclared/extra
permissions, duplicate identities, incompatible domains/capabilities and
unsatisfied dependencies are all rejected.  A failure is isolated to the
offending plugin; other ACTIVE plugins and core services are untouched.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Mapping

from ss_droneos.communication.event_bus import EventBus
from ss_droneos.registry.plugin import PluginRecord, PluginRegistry, PluginSnapshot
from ss_droneos.sdk.contracts import (
    SCHEMA_VERSION,
    Capability,
    DomainKind,
    DomainPlugin,
    HealthStatus,
    LifecycleState,
    PluginManifest,
)
from ss_droneos.telemetry.envelope import make_event, make_health

if TYPE_CHECKING:  # avoid a core <-> plugin_manager import cycle at runtime
    from ss_droneos.core.health import HealthMonitor

DEFAULT_ALLOWED_PERMISSIONS: frozenset[str] = frozenset(
    {
        "telemetry.read",
        "telemetry.publish",
        "event.publish",
        "health.report",
        "command.describe",
        "command.execute",
        "command.arm",
        "command.mode_set",
        "mesh.peers.read",
        "mesh.broadcast",
        "gateway.approved_commands_only",
    }
)

# Which capability domains a plugin of a given domain may advertise.
DOMAIN_COMPATIBILITY: dict[DomainKind, frozenset[DomainKind]] = {
    DomainKind.AIR: frozenset({DomainKind.AIR, DomainKind.SIMULATION}),
    DomainKind.LAND: frozenset({DomainKind.LAND, DomainKind.TERRAIN, DomainKind.SIMULATION}),
    DomainKind.TERRAIN: frozenset({DomainKind.TERRAIN, DomainKind.LAND, DomainKind.SIMULATION}),
    DomainKind.MESH: frozenset({DomainKind.MESH, DomainKind.SIMULATION}),
    DomainKind.SIMULATION: frozenset(DomainKind),
    DomainKind.CUSTOM_GCS: frozenset({DomainKind.CUSTOM_GCS, DomainKind.SIMULATION}),
    DomainKind.UNKNOWN: frozenset(),
}

_RUNNING_STATES = frozenset(
    {LifecycleState.REGISTERED, LifecycleState.STARTING, LifecycleState.ACTIVE, LifecycleState.DEGRADED}
)
_OPERATIONAL_STATES = frozenset({LifecycleState.ACTIVE, LifecycleState.DEGRADED})


class LifecycleError(RuntimeError):
    """Raised for an out-of-order lifecycle transition, not a plugin fault."""


class PluginManager:
    """Own plugin discovery, validation and lifecycle transitions."""

    def __init__(
        self,
        *,
        allowed_permissions: frozenset[str] | set[str] | tuple[str, ...] | None = None,
        required_permissions: frozenset[str] | set[str] | tuple[str, ...] = (),
        supported_domains: frozenset[DomainKind] | set[DomainKind] | tuple[DomainKind, ...] | None = None,
        event_bus: EventBus | None = None,
        health_monitor: HealthMonitor | None = None,
        domain_compatibility: Mapping[DomainKind, frozenset[DomainKind]] | None = None,
    ) -> None:
        """Create a plugin manager.

        ``domain_compatibility`` optionally extends or replaces the default
        capability-domain table, so a new domain kind introduced by a reviewed
        schema bump can be onboarded without editing this universal core module.
        Domains absent from the table default to advertising their own domain
        plus ``SIMULATION`` capabilities.
        """
        self._registry = PluginRegistry()
        self._allowed = frozenset(
            DEFAULT_ALLOWED_PERMISSIONS if allowed_permissions is None else allowed_permissions
        )
        self._required = frozenset(required_permissions)
        self._domains = frozenset(
            (domain for domain in DomainKind if domain is not DomainKind.UNKNOWN)
            if supported_domains is None
            else supported_domains
        )
        self._bus = event_bus
        self._health = health_monitor
        self._compatibility = (
            DOMAIN_COMPATIBILITY if domain_compatibility is None
            else dict(domain_compatibility)
        )
        self._discovered: list[tuple[str, str]] = []

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _record(self, name: str) -> PluginRecord:
        record = self._registry.get(name)
        if record is None:
            raise KeyError(f"unknown plugin: {name!r}")
        return record

    @staticmethod
    def _require_state(record: PluginRecord, expected: frozenset[LifecycleState], action: str) -> None:
        if record.state not in expected:
            raise LifecycleError(
                f"cannot {action} plugin {record.name!r} from {record.state.value}"
            )

    def _set_state(self, record: PluginRecord, state: LifecycleState) -> None:
        record.state = state
        record.transitions.append(state.value)

    def _emit(self, record: PluginRecord, detail: str = "") -> None:
        state = record.state
        severity = "ERROR" if state is LifecycleState.FAILED else (
            "WARN" if state is LifecycleState.DEGRADED else "INFO"
        )
        if self._bus is not None:
            self._bus.publish(
                "plugin.lifecycle",
                make_event(
                    kind=f"plugin.{state.value.lower()}",
                    detail=detail or f"{record.name} -> {state.value}",
                    severity=severity,
                    source=f"plugin:{record.name}",
                ),
            )
        if self._health is not None:
            status = {
                LifecycleState.ACTIVE: HealthStatus.OK,
                LifecycleState.DEGRADED: HealthStatus.DEGRADED,
                LifecycleState.FAILED: HealthStatus.FAULT,
            }.get(state, HealthStatus.UNKNOWN)
            self._health.report(
                make_health(
                    f"plugin.{record.name}",
                    status,
                    detail=detail or state.value,
                )
            )

    def _reject(self, record: PluginRecord, source: str, error: str) -> LifecycleState:
        """Fail validation for one plugin without affecting any other."""
        return self.fail(record.name, source=source, error=error)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def discover(
        self,
        plugin_or_manifest: DomainPlugin | PluginManifest,
        *,
        plugin: DomainPlugin | None = None,
    ) -> LifecycleState:
        """Discover a manifest (and optionally its plugin instance)."""
        if isinstance(plugin_or_manifest, PluginManifest):
            manifest = plugin_or_manifest
            instance = plugin
        else:
            instance = plugin_or_manifest
            manifest = instance.manifest()
            if not isinstance(manifest, PluginManifest):
                raise ValueError("plugin.manifest() must return a PluginManifest")

        record = PluginRecord(manifest=manifest, plugin=instance, state=LifecycleState.DISCOVERED)
        self._registry.add(record)
        self._discovered.append((manifest.name, manifest.version))
        return LifecycleState.DISCOVERED

    def validate(self, name: str) -> LifecycleState:
        """Validate a discovered plugin; transition to VALIDATED or FAILED."""
        record = self._record(name)
        self._require_state(record, frozenset({LifecycleState.DISCOVERED}), "validate")
        manifest = record.manifest

        if manifest.schema_version != SCHEMA_VERSION:
            return self._reject(
                record,
                "validation.schema_version",
                f"unsupported schema_version {manifest.schema_version!r}",
            )
        if manifest.domain not in self._domains:
            return self._reject(
                record,
                "validation.domain",
                f"incompatible domain {manifest.domain.value!r}",
            )

        compatible = self._compatibility.get(
            manifest.domain,
            frozenset({manifest.domain, DomainKind.SIMULATION}),
        )
        bad_capabilities = sorted(
            capability.name
            for capability in manifest.capabilities
            if not isinstance(capability, Capability) or capability.domain not in compatible
        )
        if bad_capabilities:
            return self._reject(
                record,
                "validation.capability_domain",
                f"incompatible capabilities: {', '.join(bad_capabilities)}",
            )

        declared = frozenset(manifest.permissions)
        extra = sorted(declared - self._allowed)
        if extra:
            return self._reject(
                record,
                "validation.permissions",
                f"unauthorized permissions: {', '.join(extra)}",
            )
        missing = sorted(self._required - declared)
        if missing:
            return self._reject(
                record,
                "validation.permissions",
                f"missing required permissions: {', '.join(missing)}",
            )

        if sum(1 for entry in self._discovered if entry[0] == manifest.name) > 1:
            return self._reject(
                record,
                "validation.duplicate",
                f"duplicate plugin name: {manifest.name!r}",
            )

        for dependency in manifest.requires:
            dependency_record = self._registry.get(dependency)
            if dependency_record is None or dependency_record.state not in _RUNNING_STATES:
                return self._reject(
                    record,
                    "validation.requires",
                    f"unsatisfied dependency: {dependency!r}",
                )

        if record.plugin is not None:
            try:
                record.plugin.validate()
            except Exception as exc:  # plugin may reject its own environment
                return self._reject(
                    record,
                    "plugin.validate",
                    f"{type(exc).__name__}: {exc}",
                )

        self._set_state(record, LifecycleState.VALIDATED)
        record.detail = ""
        self._emit(record)
        return record.state

    def register(self, name: str) -> LifecycleState:
        record = self._record(name)
        self._require_state(record, frozenset({LifecycleState.VALIDATED}), "register")
        self._set_state(record, LifecycleState.REGISTERED)
        self._emit(record)
        return record.state

    def start(self, name: str) -> LifecycleState:
        record = self._record(name)
        self._require_state(record, frozenset({LifecycleState.REGISTERED}), "start")
        self._set_state(record, LifecycleState.STARTING)
        if record.plugin is not None:
            try:
                record.plugin.start()
            except Exception as exc:
                return self.fail(name, source="plugin.start", error=f"{type(exc).__name__}: {exc}")
        record.started_at = time.time()
        self._set_state(record, LifecycleState.ACTIVE)
        self._emit(record)
        return record.state

    def stop(self, name: str) -> LifecycleState:
        record = self._record(name)
        self._require_state(
            record,
            frozenset({LifecycleState.ACTIVE, LifecycleState.DEGRADED}),
            "stop",
        )
        self._set_state(record, LifecycleState.STOPPING)
        if record.plugin is not None:
            try:
                record.plugin.stop()
            except Exception as exc:
                return self.fail(name, source="plugin.stop", error=f"{type(exc).__name__}: {exc}")
        self._set_state(record, LifecycleState.STOPPED)
        self._emit(record)
        return record.state

    def mark_degraded(self, name: str, reason: str = "") -> LifecycleState:
        record = self._record(name)
        self._require_state(
            record,
            frozenset({LifecycleState.ACTIVE, LifecycleState.DEGRADED}),
            "mark_degraded",
        )
        self._set_state(record, LifecycleState.DEGRADED)
        record.detail = str(reason)
        self._emit(record, detail=f"{record.name} degraded: {reason}")
        return record.state

    def fail(self, name: str, source: str = "runtime", error: str = "") -> LifecycleState:
        """Terminal/recoverable failure of one plugin, isolated from the rest."""
        record = self._record(name)
        self._set_state(record, LifecycleState.FAILED)
        record.error = str(error)
        record.error_source = str(source)
        record.detail = str(error)
        self._emit(record, detail=f"{record.name} failed ({source}): {error}")
        return record.state

    # ------------------------------------------------------------------
    # Permission gate (used by the safety gateway / command path)
    # ------------------------------------------------------------------
    def has_permission(self, name: str, permission: str) -> bool:
        record = self._record(name)
        if record.state not in _OPERATIONAL_STATES:
            return False
        declared = frozenset(record.manifest.permissions)
        return permission in declared and permission in self._allowed

    def authorize_command(self, name: str, permission: str) -> bool:
        """Reject a command attempt unless plugin metadata grants permission."""
        if not self.has_permission(name, permission):
            raise PermissionError(
                f"plugin {name!r} is not authorized for {permission!r}"
            )
        return True

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------
    def list(self) -> tuple[PluginSnapshot, ...]:
        return self._registry.snapshots()

    def snapshots(self) -> tuple[PluginSnapshot, ...]:
        return self.list()

    def get(self, name: str) -> PluginSnapshot | None:
        record = self._registry.get(name)
        return None if record is None else record.snapshot()

    def plugin_instance(self, name: str) -> DomainPlugin | None:
        record = self._registry.get(name)
        return None if record is None else record.plugin

    def active_names(self) -> tuple[str, ...]:
        return tuple(
            record.name
            for record in self._registry.records()
            if record.state in _OPERATIONAL_STATES
        )

    def failed_names(self) -> tuple[str, ...]:
        return tuple(
            record.name
            for record in self._registry.records()
            if record.state is LifecycleState.FAILED
        )

    def clear(self) -> None:
        self._registry.clear()
        self._discovered.clear()

    def __len__(self) -> int:
        return len(self._registry)
