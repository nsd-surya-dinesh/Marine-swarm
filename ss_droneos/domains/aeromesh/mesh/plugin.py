"""AeroMesh MESH domain plugin — SIMULATED / software-only mesh networking.

The plugin implements the frozen ``DomainPlugin`` protocol from
``ss_droneos.sdk.contracts`` and exposes a deliberately small surface: register
simulated peers, inspect simulated link health, route simulated messages through
the existing ``drone_os.mesh`` router, and report that communication security
is NOT_IMPLEMENTED.  It never opens a socket, tunes a radio or claims a real
communication link.  Every telemetry envelope is labelled ``SIMULATED``.

Topology note on ``include_base``: unlike
``drone_os.mesh.topology.topology_from_positions`` (which defaults to
``include_base=True`` and injects an implicit base at the origin), this plugin
rebuilds its simulated topology with ``include_base=False``.  The base peer is
therefore **never** implicitly added: it must be registered explicitly with
:meth:`MeshDomainPlugin.register_peer` / :meth:`MeshDomainPlugin.register_peers`
to appear in peer discovery, simulated links and ETX routes.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from drone_os.core.models import Vec3
from drone_os.mesh.rf_model import RFConfig
from drone_os.mesh.routing import BASE_NODE, Route
from ss_droneos.sdk.contracts import (
    SCHEMA_VERSION,
    Capability,
    DomainKind,
    DomainMode,
    HealthEnvelope,
    HealthStatus,
    LifecycleState,
    PluginManifest,
    TelemetryEnvelope,
    TelemetrySource,
)

from .links import (
    LinkCondition,
    LinkHealth,
    LinkHealthMonitor,
    MeshRoutingFacade,
    SimulatedDelivery,
    SimulatedMessage,
)
from .peers import PeerRegistry, normalize_peer_id
from .security import SecurityCapability, SecurityPolicy, SecurityResult


class MeshDomainPlugin:
    """Domain plugin for SIMULATED AeroMesh mesh networking."""

    PLUGIN_NAME = "aeromesh-mesh"
    PLUGIN_VERSION = "0.1.0"
    COMPONENT = "aeromesh.mesh"

    def __init__(
        self,
        *,
        vehicle_id: str = "aeromesh-mesh",
        rf_config: RFConfig | None = None,
        seed: int = 42,
        base_id: str = BASE_NODE,
        now_s: float = 0.0,
    ) -> None:
        self._vehicle_id = vehicle_id
        self._base_id = base_id
        self._now_s = max(0.0, now_s)
        self._state = LifecycleState.DISCOVERED
        self._peers = PeerRegistry()
        self._links = LinkHealthMonitor(rf_config, seed=seed, base_id=base_id)
        self._routing = MeshRoutingFacade(rf_config, seed=seed, base_id=base_id)
        self._security = SecurityPolicy()
        self._capabilities: tuple[Capability, ...] = (
            Capability(
                name="aeromesh.mesh.peers",
                domain=DomainKind.MESH,
                description="Register simulated mesh peers (in-process only)",
                simulated=True,
            ),
            Capability(
                name="aeromesh.mesh.links",
                domain=DomainKind.MESH,
                description="Simulated RF link health and fault overlay",
                simulated=True,
            ),
            Capability(
                name="aeromesh.mesh.routing",
                domain=DomainKind.MESH,
                description="Simulated ETX message routing via drone_os.mesh",
                simulated=True,
            ),
            Capability(
                name="aeromesh.mesh.security_interface",
                domain=DomainKind.MESH,
                description="Security hooks only; TLS/auth/encryption NOT_IMPLEMENTED",
                simulated=True,
            ),
        )
        self._sync()

    # -- frozen DomainPlugin surface ---------------------------------------

    def manifest(self) -> PluginManifest:
        return PluginManifest(
            name=self.PLUGIN_NAME,
            version=self.PLUGIN_VERSION,
            domain=DomainKind.MESH,
            capabilities=self._capabilities,
            supported_vehicle_types=("SIMULATED_MESH_PEER",),
            permissions=(),
            requires=(),
        )

    def capabilities(self) -> tuple[Capability, ...]:
        return self._capabilities

    def validate(self) -> None:
        """Validate the frozen contract surface; never enables real radio."""

        manifest = self.manifest()
        if manifest.schema_version != SCHEMA_VERSION:
            raise ValueError("mesh plugin manifest has an unexpected schema version")
        if manifest.domain is not DomainKind.MESH:
            raise ValueError("mesh plugin must declare DomainKind.MESH")
        if not manifest.capabilities or not all(
            capability.simulated for capability in manifest.capabilities
        ):
            raise ValueError("all mesh capabilities must be explicitly simulated")
        self._state = LifecycleState.VALIDATED

    def start(self) -> None:
        """Activate the in-process simulation (no hardware or network I/O)."""

        if self._state is LifecycleState.ACTIVE:
            return
        self._state = LifecycleState.STARTING
        self._sync()
        self._state = LifecycleState.ACTIVE

    def stop(self) -> None:
        """Stop the simulation and clear queued/inbox state."""

        self._state = LifecycleState.STOPPING
        self._routing.clear_inbox()
        self._state = LifecycleState.STOPPED

    def health(self) -> HealthEnvelope:
        """Plugin health derived from simulated link conditions."""

        if self._state not in (LifecycleState.ACTIVE, LifecycleState.DEGRADED):
            return HealthEnvelope(
                component=self.COMPONENT,
                status=HealthStatus.UNKNOWN,
                at_s=self._now_s,
                detail=f"plugin state={self._state.value}; simulation not active",
            )

        links = self._links.all_link_health()
        degraded = sum(link.condition is LinkCondition.DEGRADED for link in links)
        disconnected = self.detect_disconnections()
        if disconnected:
            status = HealthStatus.FAULT
        elif degraded:
            status = HealthStatus.DEGRADED
        else:
            status = HealthStatus.OK
        return HealthEnvelope(
            component=self.COMPONENT,
            status=status,
            at_s=self._now_s,
            detail=(
                f"SIMULATED mesh: peers={len(self._peers)}, links={len(links)}, "
                f"degraded={degraded}, disconnected={len(disconnected)}"
            ),
        )

    def collect_telemetry(self) -> tuple[TelemetryEnvelope, ...]:
        """One SIMULATED telemetry envelope per registered mesh peer."""

        connected = set(self._links.component_of(self._base_id))
        results: list[TelemetryEnvelope] = []
        for peer in self._peers.peers():
            condition = self._peer_condition(peer.peer_id)
            health = {
                LinkCondition.HEALTHY: HealthStatus.OK,
                LinkCondition.DEGRADED: HealthStatus.DEGRADED,
                LinkCondition.LOST: HealthStatus.FAULT,
                LinkCondition.UNKNOWN: HealthStatus.UNKNOWN,
            }[condition]
            connection_state = "UNKNOWN" if not connected else (
                "CONNECTED" if peer.peer_id in connected else "DISCONNECTED"
            )
            results.append(
                TelemetryEnvelope(
                    timestamp=self._now_s,
                    source=TelemetrySource.SIMULATED,
                    domain=DomainKind.MESH,
                    vehicle_id=peer.peer_id,
                    operating_mode=DomainMode.UNKNOWN,
                    health=health,
                    connection_state=connection_state,
                    payload={
                        "simulated": True,
                        "role": peer.role,
                        "link_condition": condition.value,
                        "base_id": self._base_id,
                    },
                )
            )
        return tuple(results)

    # -- simulated peer/link API -------------------------------------------

    @property
    def state(self) -> LifecycleState:
        return self._state

    def register_peer(
        self,
        peer_id: str | int,
        position: Vec3 | tuple[float, float, float],
        *,
        role: str = "SIMULATED",
    ) -> str:
        """Register a simulated peer and recompute the simulated topology.

        ``include_base=False`` is used for the plugin topology, so a base peer
        (``base_id``) must be registered explicitly here or via
        :meth:`register_peers`; it is not injected automatically.
        """

        key = self._peers.register(peer_id, position, role=role)
        self._sync()
        return key

    def register_peers(
        self, peers: Mapping[str | int, Vec3 | tuple[float, float, float]]
    ) -> tuple[str, ...]:
        """Register several simulated peers in one topology refresh.

        Include the base peer (``base_id``, default ``"base"``) in ``peers``
        explicitly when base connectivity or routing is required: this plugin
        does not force ``include_base=True`` on the underlying topology.
        """

        for peer_id, position in peers.items():
            self._peers.register(peer_id, position)
        self._sync()
        return self._peers.ids()

    def unregister_peer(self, peer_id: str | int) -> bool:
        removed = self._peers.unregister(peer_id)
        if removed:
            self._sync()
        return removed

    def peer_ids(self) -> tuple[str, ...]:
        return self._peers.ids()

    def discover_peers(self) -> dict[str, Any]:
        """Return an explicit SIMULATED peer-discovery snapshot.

        This reads the in-process :class:`PeerRegistry` only.  It does **not**
        perform HELLO/beacon exchange, radio scanning, socket I/O or over-the-air
        peer discovery, and it must not be reported as such.  ``status`` is a
        descriptive label for the simulated registry state.

        ``include_base`` is ``False``: the base peer is not implicitly added to
        the discovery results or to the simulated topology, and must be
        registered explicitly via :meth:`register_peer` / :meth:`register_peers`.
        """

        peer_ids = self._peers.ids()
        status = "SIMULATED_REGISTRY_DISCOVERED" if peer_ids else "SIMULATED_REGISTRY_EMPTY"
        return {
            "simulated": True,
            "source": TelemetrySource.SIMULATED.value,
            "status": status,
            "discovery_status": status,
            "peer_ids": peer_ids,
            "peer_count": len(peer_ids),
            "include_base": False,
            "radio_discovery": False,
            "hello_beacon": False,
            "method": "in_process_peer_registry",
        }

    def refresh(self, now_s: Optional[float] = None) -> None:
        """Refresh snapshots, optionally advancing simulated time."""

        if now_s is not None:
            self._now_s = max(0.0, now_s)
        self._sync()

    def mark_link_lost(self, a: str | int, b: str | int, reason: str = "simulated link loss") -> None:
        self._links.mark_lost(normalize_peer_id(a), normalize_peer_id(b), reason)
        self._sync()

    def mark_link_degraded(
        self,
        a: str | int,
        b: str | int,
        extra_loss_db: Optional[float] = None,
        reason: str = "simulated link degradation",
    ) -> None:
        self._links.mark_degraded(
            normalize_peer_id(a), normalize_peer_id(b), extra_loss_db, reason
        )
        self._sync()

    def recover_link(self, a: str | int, b: str | int) -> bool:
        recovered = self._links.recover(normalize_peer_id(a), normalize_peer_id(b))
        if recovered:
            self._sync()
        return recovered

    def recover_all_links(self) -> None:
        self._links.recover_all()
        self._sync()

    def link_health(self, a: str | int, b: str | int) -> Optional[LinkHealth]:
        return self._links.link_health(normalize_peer_id(a), normalize_peer_id(b))

    def all_link_health(self) -> tuple[LinkHealth, ...]:
        return self._links.all_link_health()

    def route(self, src: str | int, dst: str | int) -> Route:
        """ETX route from the wrapped ``MeshNetwork`` (no local router)."""

        return self._routing.route(normalize_peer_id(src), normalize_peer_id(dst))

    def send_message(
        self,
        src: str | int,
        dst: str | int,
        payload: Optional[dict[str, Any]] = None,
        *,
        kind: str = "data",
        ttl: Optional[int] = None,
        now_s: Optional[float] = None,
    ) -> SimulatedDelivery:
        """Simulate sending a message; returns an explicit simulated status."""

        if now_s is not None:
            self._now_s = max(0.0, now_s)
        self._sync()
        return self._routing.send(
            normalize_peer_id(src),
            normalize_peer_id(dst),
            payload,
            kind=kind,
            ttl=ttl,
            now_s=self._now_s,
        )

    def receive_message(self, peer_id: str | int) -> tuple[SimulatedMessage, ...]:
        """Drain simulated messages addressed to a peer."""

        return self._routing.receive(normalize_peer_id(peer_id))

    def flush(self, now_s: float) -> tuple[SimulatedDelivery, ...]:
        """Retry queued simulated packets through the wrapped network."""

        self._now_s = max(0.0, now_s)
        self._sync()
        return self._routing.flush(self._now_s)

    def detect_disconnections(self) -> tuple[str, ...]:
        """Sorted simulated peers without a usable path to the base peer."""

        return self._links.disconnected_from(self._base_id)

    def security_capability_status(self, capability: SecurityCapability) -> SecurityResult:
        """Report a security capability honestly as NOT_IMPLEMENTED."""

        return self._security.capability_status(capability)

    @property
    def security(self) -> SecurityPolicy:
        return self._security

    def summary(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "source": TelemetrySource.SIMULATED.value,
            "state": self._state.value,
            "peers": self._peers.summary(),
            "links": {
                "count": len(self._links.all_link_health()),
                "faults_active": self._links.has_faults(),
            },
            "disconnected": self.detect_disconnections(),
            "routing": self._routing.summary(),
            "security": self._security.summary(),
        }

    # -- internals ---------------------------------------------------------

    def _peer_condition(self, peer_id: str) -> LinkCondition:
        conditions = [
            link.condition
            for link in self._links.all_link_health()
            if peer_id in (link.a, link.b)
        ]
        if not conditions:
            return LinkCondition.UNKNOWN
        if LinkCondition.LOST in conditions:
            return LinkCondition.LOST
        if LinkCondition.DEGRADED in conditions:
            return LinkCondition.DEGRADED
        return LinkCondition.HEALTHY

    def _sync(self) -> None:
        """Rebuild topology views and feed healthy ids to the wrapped router."""

        positions = self._peers.positions()
        self._links.update(positions, now_s=self._now_s)
        healthy = self._links.usable_nodes()
        self._routing.update(positions, healthy, now_s=self._now_s)


# Alias matching the naming convention of sibling AIR/LAND plugins.
MeshPlugin = MeshDomainPlugin

__all__ = ["MeshDomainPlugin", "MeshPlugin"]
