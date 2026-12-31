"""Additive composition root for the SS DroneOS Marine Domain.

Wires ``CoreServices``, the frozen-contract ``MarineDomainPlugin``, the single
``CommandGateway``, ``MissionService``, ``GCSService`` and ``MarineGCSView``
without modifying ``ss_droneos.integration`` (SS-HD AIR/LAND/MESH) or any
existing domain.  Everything here is explicitly ``SIMULATED``.
"""

from __future__ import annotations

import copy
import time
from typing import Any, Callable

from .communication.event_bus import EventBus
from .core.config import DEFAULT_CONFIG, deep_merge
from .core.services import CoreServices
from .domains.marine import (
    MarineDomainPlugin,
    MarineGCSDataSource,
    MarineGCSView,
    MarineVehicleConfig,
)
from .domains.marine.gcs_service import MarineGCSService
from .gcs.service import GCSService
from .mission.service import MissionService
from .safety.gateway import CommandGateway
from .sdk.contracts import (
    AckEnvelope,
    CommandEnvelope,
    CommandSource,
    DomainKind,
    EventEnvelope,
    TelemetryEnvelope,
)
from .security.permissions import DEFAULT_GRANTS, PermissionPolicy

MARINE_COMMAND_KINDS: frozenset[str] = frozenset(
    {
        "SET_WAYPOINTS",
        "RETURN_TO_HOME",
        "GNSS_LOSS",
        "ACTUATOR_COMMAND",
        "SET_DEPTH",
        "SET_HEADING",
        "SET_TETHER",
        "SET_LEAK",
        "RECOVER",
        "SET_VELOCITIES",
        "ACOUSTIC_FIX",
        "SEND_MESSAGE",
        "ESTOP_SOFTWARE",
        "RESET_ESTOP_SOFTWARE",
    }
)
"""Marine-specific command vocabulary registered with the core CommandGateway.

These kinds do not replace or weaken any core kind: they pass through the same
expiry, deny-by-default permission, ESTOP precedence, telemetry freshness,
HMAC approval and audit path.
"""

__all__ = ["MARINE_COMMAND_KINDS", "MarineSSDroneOS", "build_marine_os"]


class _TopicBus:
    """Adapt EventBus(topic, event) to duck-typed publish(event) consumers."""

    def __init__(self, bus: EventBus) -> None:
        self._bus = bus
        self._seq = 0

    def publish(self, event: EventEnvelope, topic: str | None = None) -> int:
        self._seq += 1
        return self._bus.publish(topic or f"os.event.{event.kind}", event)

    def subscribe(self, topic: str, handler):
        return self._bus.subscribe(topic, handler)

    def history(self, topic: str | None = None):
        return self._bus.history(topic)


class _MarineSafetySource:
    """Read-only safety view for the existing GCSService."""

    def __init__(self, gateway: CommandGateway, marine: MarineDomainPlugin) -> None:
        self._gateway = gateway
        self._marine = marine

    @property
    def estop(self) -> bool:
        return self._gateway.estop_active() or self._marine.safety.estop_software

    @property
    def safety_state(self) -> str:
        return self._marine.safety.state.value

    @property
    def faults(self) -> tuple[str, ...]:
        return tuple(
            f"{vid}:{fault['code']}"
            for vid, vehicle in (
                (vid, self._marine.vehicle(vid))
                for vid in self._marine.vehicle_ids()
            )
            for fault in vehicle.faults
        )


class MarineSSDroneOS:
    """One integrated, deterministic, SIMULATED marine SS DroneOS instance."""

    def __init__(
        self,
        configs: tuple[MarineVehicleConfig, ...] | list[MarineVehicleConfig] | None = None,
        *,
        environment: Any = None,
        auth_secret: bytes | None = None,
        clock: Callable[[], float] | None = None,
        config: dict[str, Any] | None = None,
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

        self.missions = MissionService(event_bus=self.os_bus, clock=self.clock)
        self.marine = MarineDomainPlugin(
            configs=tuple(configs) if configs is not None else None,
            environment=environment,
            auth_secret=auth_secret,
            clock=self.clock,
            vehicle_registry=self.core.vehicles,
            capability_registry=self.core.capabilities,
            event_bus=self.os_bus,
            mission_service=self.missions,
        )
        policy = PermissionPolicy(
            {principal: frozenset(kinds) for principal, kinds in DEFAULT_GRANTS.items()}
        )
        policy.grant("SYSTEM", MARINE_COMMAND_KINDS)
        policy.grant("LOCAL", MARINE_COMMAND_KINDS)
        policy.grant("CUSTOM_GCS", MARINE_COMMAND_KINDS - {"RESET_ESTOP_SOFTWARE"})
        policy.grant("MISSION_AUTONOMY", {"SET_VELOCITIES", "ACOUSTIC_FIX", "SEND_MESSAGE"})
        self.gateway = CommandGateway(
            self.marine,
            bus=self.os_bus,
            telemetry_fn=self._telemetry,
            policy=policy,
            clock=self.clock,
            extra_command_kinds=MARINE_COMMAND_KINDS,
            domain_safety_hook=self._domain_safety_hook,
        )
        # Trusted handler boundary: the marine plugin accepts commands only with
        # a valid HMAC approval token stamped by this gateway.
        self.marine.set_approval_verifier(self.gateway.verify_approval)

        installation = self.core.install_plugin(self.marine)
        if installation.value == "FAILED":
            raise RuntimeError("Marine Domain plugin failed core validation")
        self._seq = 0

        self.gcs = GCSService(
            plugin_registry=self.core.plugins,
            vehicle_registry=self.core.vehicles,
            event_bus=self.os_bus,
            mission_service=self.missions,
            telemetry=MarineGCSDataSource(self.marine),
            safety=_MarineSafetySource(self.gateway, self.marine),
            clock=self.clock,
            collect_from_plugins=True,
        )
        self.marine_gcs = MarineGCSView(self.marine)
        self.marine_gcs_service = MarineGCSService(self.marine, clock=self.clock)

    def _domain_safety_hook(self, kind: str, telemetry: Any) -> str | None:
        """Additive fail-closed marine telemetry interlock for the gateway."""

        payload = dict(getattr(telemetry, "payload", {}) or {})
        if payload.get("underwater_gnss_used"):
            return "underwater GNSS is never an available positioning method"
        if payload.get("estop_software") and kind not in ("RESET_SIMULATION", "RESET_ESTOP_SOFTWARE"):
            return "marine software ESTOP latched; RESET required"
        return None

    def _telemetry(self) -> TelemetryEnvelope:
        """Current telemetry stamped with the trusted OS clock for freshness checks."""

        vid = self.marine.vehicle_ids()[0]
        return self.marine.vehicle(vid).telemetry(timestamp_s=self.clock())

    def tick(self, dt_s: float = 0.1) -> tuple[TelemetryEnvelope, ...]:
        envelopes = self.marine.tick(dt_s)
        for envelope in envelopes:
            self._seq += 1
            event = EventEnvelope(
                event_id=f"marine-telemetry-{self._seq:06d}",
                at_s=envelope.timestamp,
                kind="telemetry",
                severity="INFO",
                detail=f"{envelope.vehicle_id}:{envelope.vehicle_mode}",
                source="SIMULATION",
            )
            self.bus.publish("telemetry", event)
        return envelopes

    def command(
        self,
        kind: str,
        *,
        target_vehicle_id: str = "",
        source: CommandSource | str = CommandSource.CUSTOM_GCS,
        payload: dict[str, Any] | None = None,
        command_id: str | None = None,
        expires_at: float = 0.0,
    ) -> AckEnvelope:
        self._seq += 1
        cmd = CommandEnvelope(
            command_id=command_id or f"marine-cmd-{self._seq:06d}",
            kind=kind,
            source=CommandSource(source),
            target_vehicle_id=target_vehicle_id,
            target_domain=DomainKind.SIMULATION,
            issued_at=self.clock(),
            expires_at=expires_at,
            payload=dict(payload or {}),
        )
        return self.gateway.apply(cmd)

    def snapshot(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "core": self.gcs.snapshot().to_dict(),
            "marine": self.marine_gcs.snapshot(),
            "marine_gcs_service": self.marine_gcs_service.snapshot(),
        }

    def plugin_states(self) -> dict[str, str]:
        return {s.name: s.state.value for s in self.core.plugins.list()}

    def shutdown(self) -> tuple[str, ...]:
        self.marine.stop()
        return self.core.shutdown()


def build_marine_os(**kwargs: Any) -> MarineSSDroneOS:
    """Factory for the integrated SIMULATED marine SS DroneOS instance."""

    return MarineSSDroneOS(**kwargs)
