"""Marine Domain plugin — frozen-contract-compatible modular SS DroneOS plugin.

Implements ``DomainPlugin`` and ``CommandHandler`` from
``ss_droneos.sdk.contracts`` without editing the frozen schema-1.0 contract.
Manifest ``domain`` is ``DomainKind.SIMULATION``; marine taxonomy is expressed
via ``supported_vehicle_types``, ``vehicle_mode`` and constrained telemetry
``payload`` fields.  Every capability is explicitly ``simulated=True``.

Commands reach the plugin only through the SS DroneOS ``CommandGateway``; when
``approval_verifier`` is bound to ``gateway.verify_approval``, direct calls are
rejected.  All telemetry is labelled ``source=SIMULATED``.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from ss_droneos.sdk.contracts import (
    SCHEMA_VERSION,
    AckEnvelope,
    AckStatus,
    Capability,
    CommandEnvelope,
    DomainKind,
    HealthEnvelope,
    HealthStatus,
    LifecycleState,
    PluginManifest,
    TelemetryEnvelope,
)

from .communication import MarineMeshTransport, MarineMessageIntegrity
from .config import MarineDomainConfig, load_marine_config, redacted_config
from .environment import WaterEnvironment, environment_from_config
from .events import MarineEventBus, MarineEventKind
from .hal import DriverKind, DriverManager, DriverSpec, SimulatedDriver
from .mesh import MarineMeshNode
from .mission import MarineMissionManager
from .registry import MarineVehicleRegistry
from .security import MarineSecurityManager
from .safety import MarineSafetySupervisor, StaticTokenAuthenticator, validate_marine_config
from .sensors import SensorBus, SensorPlausibilityRules
from .types import (
    MARINE_DOMAIN,
    MarineVehicleConfig,
    MarineVehicleType,
    union_capability_profiles,
)
from .vehicle import MarineVehicle, build_marine_vehicle

DEFAULT_MARINE_CONFIGS: tuple[MarineVehicleConfig, ...] = (
    MarineVehicleConfig(vehicle_id="marine-usv-01", vehicle_type=MarineVehicleType.USV,
                        transport="SURFACE_RF"),
    MarineVehicleConfig(vehicle_id="marine-rov-01", vehicle_type=MarineVehicleType.ROV,
                        transport="TETHER_ETHERNET"),
    MarineVehicleConfig(vehicle_id="marine-auv-01", vehicle_type=MarineVehicleType.AUV,
                        transport="ACOUSTIC_MODEM"),
)


class MarineDomainPlugin:
    """One registered Marine Domain plugin hosting USV, ROV and AUV views."""

    PLUGIN_NAME = "marine.domain"
    PLUGIN_VERSION = "0.1.0"
    COMPONENT = "marine.domain"

    def __init__(
        self,
        configs: tuple[MarineVehicleConfig, ...] | list[MarineVehicleConfig] | None = None,
        *,
        environment: WaterEnvironment | dict[str, Any] | None = None,
        integrity: MarineMessageIntegrity | None = None,
        auth_secret: bytes | None = None,
        clock: Callable[[], float] | None = None,
        vehicle_registry: Any = None,
        capability_registry: Any = None,
        event_bus: Any = None,
        approval_verifier: Callable[[CommandEnvelope], bool] | None = None,
        mission_service: Any = None,
        config: MarineDomainConfig | dict[str, Any] | None = None,
    ) -> None:
        self._clock = clock or time.time
        self._state = LifecycleState.DISCOVERED
        self._approval_verifier = approval_verifier
        self._event_bus = event_bus
        self._vehicle_registry = vehicle_registry
        self._capability_registry = capability_registry
        self.events = MarineEventBus(bridge=event_bus)
        self.marine_registry = MarineVehicleRegistry(self.events)
        self.drivers = DriverManager(self.events)
        self.mesh_nodes: dict[str, MarineMeshNode] = {}
        self.security = MarineSecurityManager(clock=self._clock, bus=self.events)
        self.domain_config = (
            config if isinstance(config, MarineDomainConfig)
            else (load_marine_config(config) if config is not None else None)
        )

        env = environment_from_config(environment) if isinstance(environment, dict) else (
            environment or WaterEnvironment()
        )
        self.environment = env
        self.integrity = integrity or MarineMessageIntegrity()
        self.authenticator = StaticTokenAuthenticator(auth_secret) if auth_secret else None
        self.sensor_rules = SensorPlausibilityRules()
        self.transport = MarineMeshTransport(integrity=self.integrity)
        self.safety = MarineSafetySupervisor(
            authenticator=self.authenticator,
            integrity=self.integrity,
            watchdog=None,
            clock=self._clock,
        )
        self.missions = MarineMissionManager(service=mission_service, clock=self._clock)
        self._vehicles: dict[str, MarineVehicle] = {}
        self._sensor_buses: dict[str, SensorBus] = {}
        self._seq = 0

        for cfg in (DEFAULT_MARINE_CONFIGS if configs is None else configs):
            self.register_vehicle(cfg)

    # -- frozen DomainPlugin surface ---------------------------------------

    def manifest(self) -> PluginManifest:
        return PluginManifest(
            name=self.PLUGIN_NAME,
            version=self.PLUGIN_VERSION,
            domain=MARINE_DOMAIN,
            capabilities=self.capabilities(),
            supported_vehicle_types=("USV", "ROV", "AUV"),
            permissions=(
                "telemetry.read",
                "telemetry.publish",
                "event.publish",
                "health.report",
                "command.describe",
                "command.execute",
                "mesh.peers.read",
                "mesh.broadcast",
            ),
            requires=(),
        )

    def capabilities(self) -> tuple[Capability, ...]:
        present = {
            vehicle.vehicle_type
            for vehicle in self._vehicles.values()
        } or (
            MarineVehicleType.USV,
            MarineVehicleType.ROV,
            MarineVehicleType.AUV,
        )
        return union_capability_profiles(tuple(sorted(present, key=lambda k: k.value)))

    def validate(self) -> None:
        manifest = self.manifest()
        if manifest.schema_version != SCHEMA_VERSION:
            raise ValueError("marine plugin schema_version mismatch")
        if manifest.domain is not MARINE_DOMAIN:
            raise ValueError("marine plugin must declare DomainKind.SIMULATION")
        if not manifest.capabilities or not all(c.simulated for c in manifest.capabilities):
            raise ValueError("all marine capabilities must be explicitly simulated")
        ok, issues = validate_marine_config(self.environment.to_dict())
        if not ok:
            raise ValueError(f"invalid marine configuration: {'; '.join(issues)}")
        if self.domain_config is not None:
            ok, issues = validate_marine_config(self.domain_config.model_dump(mode="json"))
            if not ok:
                raise ValueError(f"invalid marine domain config: {'; '.join(issues)}")
        self.events.emit(MarineEventKind.CONFIG_VALIDATED, detail="marine configuration validated",
                         payload={"config_present": self.domain_config is not None})
        self._state = LifecycleState.VALIDATED

    def start(self) -> None:
        if self._state is LifecycleState.ACTIVE:
            return
        self._state = LifecycleState.STARTING
        self.drivers.start_all()
        for node in self.mesh_nodes.values():
            node.start()
        self._emit("marine.plugin.started", f"vehicles={sorted(self._vehicles)}")
        self.events.emit(
            MarineEventKind.VEHICLE_STATE,
            detail="SIMULATED Marine Domain started",
            payload={"vehicles": sorted(self._vehicles), "drivers": self.drivers.health_summary()},
        )
        self._state = LifecycleState.ACTIVE

    def stop(self) -> None:
        self._state = LifecycleState.STOPPING
        self.drivers.stop_all()
        for node in self.mesh_nodes.values():
            node.stop()
        self._emit("marine.plugin.stopped", "in-process simulation stopped")
        self.events.emit(MarineEventKind.VEHICLE_STATE, detail="SIMULATED Marine Domain stopped")
        self._state = LifecycleState.STOPPED

    def health(self) -> HealthEnvelope:
        if self._state not in (LifecycleState.ACTIVE, LifecycleState.DEGRADED):
            return HealthEnvelope(
                component=self.COMPONENT,
                status=HealthStatus.UNKNOWN,
                at_s=self._now(),
                detail=f"plugin state={self._state.value}; simulation not active",
            )
        statuses = [v.health().status for v in self._vehicles.values()]
        if any(s is HealthStatus.FAULT for s in statuses):
            status = HealthStatus.FAULT
        elif any(s in (HealthStatus.DEGRADED, HealthStatus.UNKNOWN) for s in statuses):
            status = HealthStatus.DEGRADED
        else:
            status = HealthStatus.OK
        return HealthEnvelope(
            component=self.COMPONENT,
            status=status,
            at_s=self._now(),
            detail=f"SIMULATED marine domain: vehicles={len(self._vehicles)}, "
                   f"partitions={self.transport.partitions()}",
        )

    def collect_telemetry(self) -> tuple[TelemetryEnvelope, ...]:
        if self._state not in (LifecycleState.ACTIVE, LifecycleState.DEGRADED):
            return ()
        return tuple(
            vehicle.telemetry(timestamp_s=self._now())
            for vehicle in (self._vehicles[k] for k in sorted(self._vehicles))
        )

    # -- marine domain API -------------------------------------------------

    @property
    def state(self) -> LifecycleState:
        return self._state

    def _now(self) -> float:
        return float(self._clock())

    def _emit(self, kind: str, detail: str, severity: str = "INFO") -> None:
        if self._event_bus is None:
            return
        try:
            from ss_droneos.telemetry.envelope import make_event

            self._event_bus.publish(
                "marine.event",
                make_event(kind=kind, detail=detail, severity=severity,
                           source="MARINE_DOMAIN", at_s=self._now()),
            )
        except Exception:
            # Audit delivery is best effort; never block a safety decision.
            pass

    def set_approval_verifier(self, verifier: Callable[[CommandEnvelope], bool] | None) -> None:
        self._approval_verifier = verifier
        for vehicle in self._vehicles.values():
            vehicle.set_approval_verifier(verifier)

    def register_vehicle(self, config: MarineVehicleConfig) -> MarineVehicle:
        config = MarineVehicleConfig(
            vehicle_id=config.vehicle_id,
            vehicle_type=config.vehicle_type,
            home_position=config.home_position,
            configured_depth_limit_m=config.configured_depth_limit_m,
            battery_reserve_pct=config.battery_reserve_pct,
            initial_battery_pct=config.initial_battery_pct,
            geofence=dict(config.geofence),
            sensor_noise=dict(config.sensor_noise),
            transport=config.transport,
            metadata=dict(config.metadata),
        )
        if config.vehicle_id in self._vehicles:
            raise ValueError(f"duplicate marine vehicle id: {config.vehicle_id!r}")
        sensor_bus = SensorBus(
            rules=self.sensor_rules,
            environment=self.environment,
            seed=len(self._vehicles) + 1,
        )
        vehicle = build_marine_vehicle(
            config,
            environment=self.environment,
            sensor_bus=sensor_bus,
            actuator_bus=None,
            transport=self.transport,
            safety=MarineSafetySupervisor(
                authenticator=self.authenticator,
                integrity=self.integrity,
                sensor_bus=sensor_bus,
                clock=self._clock,
            ),
            clock=self._clock,
        )
        vehicle.set_approval_verifier(self._approval_verifier)
        self._vehicles[config.vehicle_id] = vehicle
        self._sensor_buses[config.vehicle_id] = sensor_bus

        if self._vehicle_registry is not None:
            self._vehicle_registry.register(
                config.vehicle_id,
                vehicle_type=config.vehicle_type.value,
                modes=(),
                metadata={
                    "marine_domain": True,
                    "vehicle_type": config.vehicle_type.value,
                    "simulated": True,
                },
            )
        if self._capability_registry is not None:
            for cap in union_capability_profiles((config.vehicle_type,)):
                self._capability_registry.register(cap, provider=self.PLUGIN_NAME)

        driver_ids = self._register_simulated_drivers(config)
        relay = config.vehicle_type is MarineVehicleType.USV
        self.marine_registry.register(
            config.vehicle_id,
            config.vehicle_type,
            surface_relay=relay,
            driver_ids=driver_ids,
            metadata={"transport": config.transport.value, "simulated": True},
        )
        self._register_mesh_node(config, relay=relay)
        return vehicle

    def _register_mesh_node(self, config: MarineVehicleConfig, *, relay: bool) -> None:
        node = MarineMeshNode(
            config.vehicle_id,
            underwater=config.vehicle_type in (MarineVehicleType.ROV, MarineVehicleType.AUV),
            surface_relay=relay,
            bus=self.events,
            seed=len(self.mesh_nodes) + 11,
        )
        node.add_adapter(config.transport)
        node.register_peer("gcs", relay=True)
        for other_id, other_node in self.mesh_nodes.items():
            node.register_peer(
                other_id, underwater=other_node.underwater, relay=other_node.surface_relay
            )
            other_node.register_peer(
                config.vehicle_id, underwater=node.underwater, relay=node.surface_relay
            )
        self.mesh_nodes[config.vehicle_id] = node
        if self._state is LifecycleState.ACTIVE:
            node.start()

    def issue_peer_identity(self, peer_id: str, role: Any, **kwargs: Any):
        """Issue an X.509 identity for an authorized marine peer (simulation)."""

        return self.security.issue_peer_identity(peer_id, role, **kwargs)

    def protect_frame(self, frame: Any, session: Any, **kwargs: Any):
        """AEAD-protect a MarineMesh frame via the security manager."""

        return self.security.protect_frame(frame, session, **kwargs)

    def mesh_send(self, vehicle_id: str, dst: str, payload: dict[str, Any], **kwargs: Any):
        """Send a framed MarineMesh message from one registered vehicle node."""

        node = self.mesh_nodes.get(str(vehicle_id))
        if node is None:
            raise KeyError(f"unknown marine mesh node: {vehicle_id!r}")
        return node.send(dst, dict(payload), **kwargs)

    def _register_simulated_drivers(self, config: MarineVehicleConfig) -> tuple[str, ...]:
        """Register simulated HAL drivers for one vehicle (no hardware claim)."""

        specs = (
            (DriverKind.SENSOR, f"{config.vehicle_id}.sensors", ("interface_version",)),
            (DriverKind.ACTUATOR, f"{config.vehicle_id}.actuators", ("interface_version",)),
            (DriverKind.TRANSPORT, f"{config.vehicle_id}.transport", ("transport",)),
            (DriverKind.NAVIGATION, f"{config.vehicle_id}.navigation", ("interface_version",)),
        )
        ids: list[str] = []
        for kind, driver_id, required in specs:
            spec = DriverSpec(
                driver_id=driver_id,
                name=f"SIMULATED {kind.value} driver for {config.vehicle_id}",
                kind=kind,
                supported_vehicle_types=(config.vehicle_type,),
                required_config=required,
            )
            provider = None
            if kind is DriverKind.SENSOR:
                bus = self._sensor_buses[config.vehicle_id]
                provider = bus.diagnostics
            elif kind is DriverKind.ACTUATOR:
                provider = self._vehicles[config.vehicle_id].actuators.diagnostics
            elif kind is DriverKind.NAVIGATION:
                provider = self._vehicles[config.vehicle_id].navigation_diagnostics
            driver = SimulatedDriver(spec, provider=provider)
            cfg = {
                "interface_version": "1.0",
                "transport": config.transport.value,
                "vehicle_type": config.vehicle_type.value,
            }
            self.drivers.register(driver, cfg, vehicle_type=config.vehicle_type)
            ids.append(driver_id)
        return tuple(ids)

    def vehicle(self, vehicle_id: str) -> MarineVehicle:
        try:
            return self._vehicles[str(vehicle_id)]
        except KeyError as exc:
            raise KeyError(f"unknown marine vehicle: {vehicle_id!r}") from exc

    def vehicles(self, vehicle_type: MarineVehicleType | None = None) -> tuple[MarineVehicle, ...]:
        items = [self._vehicles[vid] for vid in sorted(self._vehicles)]
        if vehicle_type is None:
            return tuple(items)
        wanted = MarineVehicleType(vehicle_type)
        return tuple(item for item in items if item.vehicle_type is wanted)

    def vehicle_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._vehicles))

    def tick(self, dt_s: float) -> tuple[TelemetryEnvelope, ...]:
        """Advance all registered marine vehicles by one deterministic step."""

        for vid in sorted(self._vehicles):
            self._vehicles[vid].step(dt_s)
        return self.collect_telemetry()

    def handle_command(self, cmd: CommandEnvelope) -> AckEnvelope:
        """Route a gateway-approved command to its target marine vehicle."""

        if self._approval_verifier is not None and not self._approval_verifier(cmd):
            return AckEnvelope(
                command_id=cmd.command_id, accepted=False, status=AckStatus.REJECTED,
                reason="UNAUTHORIZED: gateway approval required", source=cmd.source,
            )
        target = str(cmd.target_vehicle_id or "")
        if target not in self._vehicles:
            available = sorted(self._vehicles)
            if len(available) == 1:
                target = available[0]
            else:
                return AckEnvelope(
                    command_id=cmd.command_id, accepted=False, status=AckStatus.REJECTED,
                    reason=f"unknown target_vehicle_id {target!r}", source=cmd.source,
                )
        return self._vehicles[target].handle_command(cmd)

    def diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "plugin": self.PLUGIN_NAME,
            "version": self.PLUGIN_VERSION,
            "state": self._state.value,
            "domain": MARINE_DOMAIN.value,
            "frozen_contract_note": (
                "Frozen schema-1.0 DomainKind has no MARINE/WATER member; "
                "marine capabilities and vehicle types use DomainKind.SIMULATION."
            ),
            "environment": self.environment.to_dict(),
            "domain_config": redacted_config(self.domain_config) if self.domain_config else None,
            "marine_registry": self.marine_registry.diagnostics(),
            "hal": self.drivers.diagnostics(),
            "events": self.events.diagnostics(),
            "marine_mesh": {
                "simulated": True,
                "nodes": {vid: node.diagnostics() for vid, node in sorted(self.mesh_nodes.items())},
            },
            "security": self.security.diagnostics(),
            "vehicles": {vid: self._vehicles[vid].diagnostics() for vid in sorted(self._vehicles)},
            "communication": self.transport.diagnostics(),
            "missions": self.missions.diagnostics(),
        }


MarinePlugin = MarineDomainPlugin

__all__ = ["DEFAULT_MARINE_CONFIGS", "MarineDomainPlugin", "MarinePlugin"]
