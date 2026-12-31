"""A0 composition root for the SS DroneOS MVP.

This module wires the additive ``ss_droneos`` core, plugin manager, registries,
safety gateway, simulation adapter, mission service and GCS snapshot service.
It does not modify or replace ``drone_os`` or the verified ``hackathon`` GCS.
Everything driven here is explicitly SIMULATED.
"""

from __future__ import annotations

import copy
import time
from typing import Any, Callable

from .communication.event_bus import EventBus
from .core.config import DEFAULT_CONFIG, deep_merge
from .core.services import CoreServices
from .domains.aeromesh.air import AirPlugin
from .domains.aeromesh.hybrid import AeroMeshVehicle
from .domains.aeromesh.land import LandPlugin
from .domains.aeromesh.mesh import MeshDomainPlugin
from .gcs.service import GCSService
from .mission.service import MissionService
from .safety.gateway import CommandGateway
from .security.permissions import PermissionPolicy
from .sdk.contracts import (
    AckEnvelope,
    CommandEnvelope,
    CommandSource,
    DomainKind,
    DomainMode,
    EventEnvelope,
    HealthEnvelope,
    HealthStatus,
    PluginManifest,
    TelemetryEnvelope,
)
from .simulation.adapters import ClockSource, SimulationAdapter

__all__ = ["SSDroneOS", "build_os"]


class _CoreServicePlugin:
    """A minimal registered service satisfying plugin dependency declarations."""

    def __init__(self, name: str, domain: DomainKind) -> None:
        self._name = name
        self._domain = domain

    def manifest(self) -> PluginManifest:
        return PluginManifest(
            name=self._name,
            version="1.0.0",
            domain=self._domain,
            capabilities=(),
            supported_vehicle_types=(),
            permissions=(),
            requires=(),
        )

    def validate(self) -> None:
        return None

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def health(self) -> HealthEnvelope:
        return HealthEnvelope(component=self._name, status=HealthStatus.OK)

    def capabilities(self) -> tuple:
        return ()

    def collect_telemetry(self) -> tuple[TelemetryEnvelope, ...]:
        return ()


class _TelemetrySource:
    """Read-only current envelopes for the GCS snapshot (AIR + LAND views)."""

    def __init__(self, osRef: "SSDroneOS") -> None:
        self._os = osRef

    def all(self) -> tuple[TelemetryEnvelope, ...]:
        now = self._os.clock()
        return (
            self._os.vehicle.to_envelope(DomainKind.LAND, now),
            self._os.vehicle.to_envelope(DomainKind.AIR, now),
        )


class _TopicBus:
    """Adapt EventBus(topic, event) to duck-typed publish(event) consumers."""

    def __init__(self, bus: EventBus) -> None:
        self._bus = bus
        self._seq = 0

    def publish(self, event: EventEnvelope, topic: str | None = None) -> int:
        self._seq += 1
        return self._bus.publish(topic or f"os.event.{getattr(event, 'kind', 'event')}", event)

    def subscribe(self, topic: str, handler):
        return self._bus.subscribe(topic, handler)

    def history(self, topic: str | None = None):
        return self._bus.history(topic)


class SSDroneOS:
    """One integrated, deterministic, simulated SS DroneOS instance."""

    VEHICLE_ID = "ss-hd-01"

    def __init__(
        self,
        config: dict[str, Any] | None = None,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.clock = clock or time.time

        cfg = copy.deepcopy(DEFAULT_CONFIG)
        perms = list(cfg["plugin_policy"]["allowed_permissions"])
        if "gateway.approved_commands_only" not in perms:
            perms.append("gateway.approved_commands_only")
        cfg["plugin_policy"]["allowed_permissions"] = perms
        if config:
            cfg = deep_merge(cfg, config)

        self.core = CoreServices(cfg)
        self.bus: EventBus = self.core.bus
        self.os_bus = _TopicBus(self.bus)

        # Register core services that AeroMesh adapters declare as dependencies.
        self.core.install_plugin(
            _CoreServicePlugin("sdk.contracts@1.0", DomainKind.CUSTOM_GCS)
        )
        self.core.install_plugin(
            _CoreServicePlugin("hackathon.simulator", DomainKind.SIMULATION)
        )

        # ONE vehicle identity shared by AIR and LAND adapters.
        self.vehicle = AeroMeshVehicle(vehicle_id=self.VEHICLE_ID, clock=self.clock)
        self.air = AirPlugin(self.vehicle)
        self.land = LandPlugin(self.vehicle)
        self.mesh = MeshDomainPlugin(now_s=0.0)

        # The simulation adapter observes the same simulator; no second physics.
        self.sim = SimulationAdapter(
            simulator=self.vehicle.simulator,
            vehicle_id=self.VEHICLE_ID,
            domain=DomainKind.LAND,
            clock_source=ClockSource.SIMULATION,
        )

        self.gateway = CommandGateway(
            self.vehicle,
            bus=self.os_bus,
            telemetry_fn=self._telemetry,
            policy=PermissionPolicy.default(),
            clock=self.clock,
        )
        # Trusted handler boundary: the adapter accepts commands only with a
        # valid HMAC approval token stamped by this gateway. Direct adapter
        # calls cannot bypass command authority.
        self.vehicle.set_approval_verifier(self.gateway.verify_approval)
        self.missions = MissionService(event_bus=self.os_bus, clock=self.clock)

        self.core.install_plugin(
            self.land,
            vehicle_id=self.VEHICLE_ID,
            vehicle_type="SS-HD",
            modes=(DomainMode.LAND,),
        )
        self.core.install_plugin(
            self.air,
            vehicle_id=self.VEHICLE_ID,
            vehicle_type="SS-HD",
            modes=(DomainMode.AIR,),
        )
        self.core.install_plugin(self.mesh)

        self.sim.start()
        self.gcs = GCSService(
            plugin_registry=self.core.plugins,
            vehicle_registry=self.core.vehicles,
            event_bus=self.os_bus,
            mission_service=self.missions,
            telemetry=_TelemetrySource(self),
            safety=self.gateway,
            clock=self.clock,
            collect_from_plugins=True,
        )
        self._seq = 0

    # -- telemetry / simulation -------------------------------------------

    def _telemetry(self) -> TelemetryEnvelope:
        """Current LAND-view telemetry, used by the gateway safety checks."""
        return self.vehicle.to_envelope(DomainKind.LAND, self.clock())

    def tick(self, dt_s: float = 0.1) -> float:
        """Advance the ONE simulator and collect telemetry into the event bus."""
        now = self.sim.tick(dt_s)
        for envelope in self.sim.collect_telemetry():
            self._seq += 1
            event = EventEnvelope(
                event_id=f"telemetry-{self._seq:06d}",
                at_s=envelope.timestamp,
                kind="telemetry",
                severity="INFO",
                detail=f"{envelope.vehicle_id}:{envelope.operating_mode.value}",
                source="SIMULATION",
            )
            self.bus.publish("telemetry", event)
        return now

    def collect_telemetry(self) -> tuple[TelemetryEnvelope, ...]:
        return self.sim.collect_telemetry()

    # -- commands ----------------------------------------------------------

    def command(
        self,
        kind: str,
        *,
        source: CommandSource | str = CommandSource.CUSTOM_GCS,
        plugin_id: str | None = None,
        payload: dict[str, Any] | None = None,
        command_id: str | None = None,
        expires_at: float = 0.0,
    ) -> AckEnvelope:
        self._seq += 1
        cmd = CommandEnvelope(
            command_id=command_id or f"os-cmd-{self._seq:06d}",
            kind=kind,
            source=CommandSource(source),
            target_vehicle_id=self.VEHICLE_ID,
            target_domain=DomainKind.LAND,
            issued_at=self.clock(),
            expires_at=expires_at,
            payload=dict(payload or {}),
        )
        return self.gateway.apply(cmd, plugin_id=plugin_id)

    def set_link(self, state: str) -> None:
        """Simulate a link state change and inform the safety gateway."""
        self.vehicle.simulator.set_link(state)
        self.gateway.on_link_state(state)

    # -- observation / lifecycle ------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        return self.gcs.snapshot().to_dict()

    def plugin_states(self) -> dict[str, str]:
        return {s.name: s.state.value for s in self.core.plugins.list()}

    def capabilities(self) -> dict[str, tuple[str, ...]]:
        return {
            name: tuple(c.name for c in plugin.capabilities())
            for name, plugin in (
                ("aeromesh.air", self.air),
                ("aeromesh.land", self.land),
                ("aeromesh-mesh", self.mesh),
            )
        }

    def shutdown(self) -> tuple[str, ...]:
        self.sim.stop()
        return self.core.shutdown()


def build_os(
    config: dict[str, Any] | None = None,
    *,
    clock: Callable[[], float] | None = None,
) -> SSDroneOS:
    """Factory for the integrated simulated SS DroneOS MVP."""
    return SSDroneOS(config=config, clock=clock)
