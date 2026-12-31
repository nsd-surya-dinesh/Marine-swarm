"""Core coordinator composing registries, event bus, health and plugins.

The coordinator imports no concrete domain plugin.  Domain ecosystems are
installed through the frozen ``DomainPlugin`` contract only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from ss_droneos.communication.event_bus import EventBus
from ss_droneos.plugin_manager.manager import PluginManager
from ss_droneos.registry.capability import CapabilityRegistry
from ss_droneos.registry.vehicle import VehicleRegistry
from ss_droneos.sdk.contracts import (
    DomainKind,
    DomainMode,
    DomainPlugin,
    HealthEnvelope,
    HealthStatus,
    LifecycleState,
    PluginManifest,
    TelemetryEnvelope,
)
from ss_droneos.telemetry.envelope import make_health

from .config import CoreConfig, load_config
from .health import HealthMonitor

def _domain_mode(domain: DomainKind) -> DomainMode | None:
    """Map a plugin domain to a common mode when the schema defines one.

    Any domain whose label is not present in the frozen ``DomainMode`` enum
    simply contributes no inferred mode; its identity remains visible through
    ``DomainKind`` and its declared capabilities. New schema versions therefore
    need no change to this universal coordinator.
    """
    try:
        return DomainMode(domain.value)
    except ValueError:
        return None


class CoreServices:
    """Single composition root for the OS core."""

    def __init__(
        self,
        config: CoreConfig | Mapping[str, Any] | str | Path | None = None,
        *,
        domain_compatibility: Mapping[DomainKind, frozenset[DomainKind]] | None = None,
    ) -> None:
        self.config = config if isinstance(config, CoreConfig) else load_config(config)
        self.bus = EventBus(max_history=self.config.event_bus.max_history)
        self.health = HealthMonitor()
        self.vehicles = VehicleRegistry()
        self.capabilities = CapabilityRegistry()
        policy = self.config.plugin_policy
        self.plugins = PluginManager(
            allowed_permissions=frozenset(policy.allowed_permissions),
            required_permissions=frozenset(policy.required_permissions),
            supported_domains=frozenset(policy.supported_domains),
            event_bus=self.bus,
            health_monitor=self.health,
            domain_compatibility=domain_compatibility,
        )

    # ------------------------------------------------------------------
    # Plugin installation / lifecycle
    # ------------------------------------------------------------------
    def install_plugin(
        self,
        plugin: DomainPlugin,
        manifest: PluginManifest | None = None,
        *,
        vehicle_id: str | None = None,
        vehicle_type: str = "UNKNOWN",
        modes: tuple[DomainMode | str, ...] = (),
    ) -> LifecycleState:
        """Discover, validate, register, advertise and start one plugin.

        Validation and start failures are reflected in the returned snapshot;
        they never abort installation of other plugins.
        """
        declared = manifest if manifest is not None else plugin.manifest()
        name = declared.name
        self.plugins.discover(declared, plugin=plugin)

        if self.plugins.validate(name) is LifecycleState.FAILED:
            return LifecycleState.FAILED
        self.plugins.register(name)

        for capability in declared.capabilities:
            self.capabilities.register(capability, provider=name)

        if vehicle_id:
            inferred = tuple(
                mode
                for mode in (_domain_mode(declared.domain),)
                if mode is not None
            )
            self.vehicles.register(
                vehicle_id,
                vehicle_type=vehicle_type,
                modes=tuple(modes) + inferred,
            )

        return self.plugins.start(name)

    def start_all(self) -> tuple[str, ...]:
        """Start every plugin still in REGISTERED state."""
        started: list[str] = []
        for snapshot in self.plugins.list():
            if snapshot.state is LifecycleState.REGISTERED:
                self.plugins.start(snapshot.name)
                started.append(snapshot.name)
        return tuple(started)

    def stop_all(self) -> tuple[str, ...]:
        """Stop every operational plugin; failures stay isolated."""
        stopped: list[str] = []
        for snapshot in self.plugins.list():
            if snapshot.state in (LifecycleState.ACTIVE, LifecycleState.DEGRADED):
                self.plugins.stop(snapshot.name)
                stopped.append(snapshot.name)
        return tuple(stopped)

    def shutdown(self) -> tuple[str, ...]:
        return self.stop_all()

    # ------------------------------------------------------------------
    # Telemetry / health aggregation
    # ------------------------------------------------------------------
    def report_plugin_health(self, name: str) -> HealthEnvelope | None:
        plugin = self.plugins.plugin_instance(name)
        if plugin is None:
            return None
        try:
            envelope = plugin.health()
        except Exception as exc:
            return self.health.report(
                make_health(
                    f"plugin.{name}",
                    HealthStatus.FAULT,
                    detail=f"{type(exc).__name__}: {exc}",
                )
            )
        return self.health.report(envelope)

    def collect_telemetry(self) -> tuple[TelemetryEnvelope, ...]:
        """Collect from operational plugins, isolating any collector fault."""
        collected: list[TelemetryEnvelope] = []
        for name in self.plugins.active_names():
            plugin = self.plugins.plugin_instance(name)
            if plugin is None:
                continue
            try:
                collected.extend(plugin.collect_telemetry())
            except Exception as exc:
                self.health.report(
                    make_health(
                        f"plugin.{name}.telemetry",
                        HealthStatus.FAULT,
                        detail=f"{type(exc).__name__}: {exc}",
                    )
                )
        return tuple(collected)

    def publish(self, topic: str, event: Any) -> int:
        return self.bus.publish(topic, event)

    def snapshot(self) -> dict[str, Any]:
        """Compact, JSON-friendly view for operator/GCS adapters."""
        return {
            "health": self.health.summary().value,
            "plugins": {item.name: item.state.value for item in self.plugins.list()},
            "capabilities": [cap.name for cap in self.capabilities.list()],
            "vehicles": [vehicle.vehicle_id for vehicle in self.vehicles.list()],
        }
