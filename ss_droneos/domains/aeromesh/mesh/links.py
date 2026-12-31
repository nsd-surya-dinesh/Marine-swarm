"""Simulated link health and a thin facade over the existing mesh router.

This module never reimplements RF physics or ETX routing.  Physical link
values come from :mod:`drone_os.mesh.topology` (which itself reuses
``MeshGraph``), degraded margins are recomputed with the public RF functions in
:mod:`drone_os.mesh.rf_model`, and packet delivery is delegated to
:class:`drone_os.mesh.routing.MeshNetwork`.  The only added behaviour is an
in-process *simulated fault overlay* (lost/degraded/recovered links) on top of
those read-only views.

Nothing here opens a socket, tunes a radio, or claims a real communication
link.  All results are labelled ``simulated=True``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterable, Mapping, Optional

from drone_os.core.models import Vec3
from drone_os.mesh.rf_model import (
    RFConfig,
    expected_transmissions,
    margin_db,
    max_range_m,
    success_probability,
)
from drone_os.mesh.routing import BASE_NODE, Delivery, MeshNetwork, Route
from drone_os.mesh.topology import (
    LinkState,
    NetworkTopology,
    RouteQuality,
    topology_from_positions,
)


class LinkCondition(str, Enum):
    """Simulated condition of one undirected peer pair."""

    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    LOST = "LOST"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class _LinkOverride:
    condition: LinkCondition
    extra_loss_db: float = 0.0
    reason: str = ""


@dataclass(frozen=True)
class LinkHealth:
    """Effective health of one simulated mesh link, with explicit units."""

    a: str
    b: str
    distance_m: float
    margin_db: float
    success_prob: float
    etx: float
    condition: LinkCondition
    observed_at_s: float
    reason: str = ""
    simulated: bool = True

    @property
    def usable(self) -> bool:
        """A link is usable when it is not LOST/UNKNOWN."""

        return self.condition in (LinkCondition.HEALTHY, LinkCondition.DEGRADED)

    @property
    def quality(self) -> float:
        """Bottleneck-style quality on ``[0, 1]``; zero when unusable."""

        return self.success_prob if self.usable else 0.0


class SimulatedDeliveryStatus(str, Enum):
    """Explicit outcome of a simulated send/receive operation."""

    DELIVERED = "DELIVERED"
    QUEUED = "QUEUED"
    NO_ROUTE = "NO_ROUTE"
    TTL_EXPIRED = "TTL_EXPIRED"
    DROPPED = "DROPPED"
    DUPLICATE = "DUPLICATE"
    NOT_SENT = "NOT_SENT"


@dataclass(frozen=True)
class SimulatedMessage:
    """A message held in the in-process receive inbox of a simulated peer."""

    message_id: str
    src: str
    dst: str
    kind: str
    payload: dict[str, Any]
    created_at_s: float
    path: tuple[str, ...] = ()
    hops: int = 0
    simulated: bool = True


@dataclass(frozen=True)
class SimulatedDelivery:
    """Result of a simulated send, always labelled as simulated."""

    status: SimulatedDeliveryStatus
    message_id: str = ""
    src: str = ""
    dst: str = ""
    delivered: bool = False
    path: tuple[str, ...] = ()
    hops: int = 0
    reason: str = ""
    at_s: float = 0.0
    simulated: bool = True

    @property
    def accepted(self) -> bool:
        return self.delivered


def _pair(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a <= b else (b, a)


def _translate_delivery(
    delivery: Delivery,
    queued_ids: frozenset[str],
    *,
    src: str = "",
    dst: str = "",
) -> SimulatedDelivery:
    """Translate a real ``Delivery`` record into an explicitly simulated result."""

    reason = delivery.reason
    if delivery.delivered:
        status = SimulatedDeliveryStatus.DELIVERED
    elif "duplicate" in reason:
        status = SimulatedDeliveryStatus.DUPLICATE
    elif "TTL" in reason:
        status = SimulatedDeliveryStatus.TTL_EXPIRED
    elif "age exceeded" in reason:
        status = SimulatedDeliveryStatus.DROPPED
    elif delivery.packet_id in queued_ids:
        status = SimulatedDeliveryStatus.QUEUED
    elif "no route" in reason:
        status = SimulatedDeliveryStatus.NO_ROUTE
    else:
        status = SimulatedDeliveryStatus.DROPPED
    return SimulatedDelivery(
        status=status,
        message_id=delivery.packet_id,
        src=src,
        dst=dst,
        delivered=delivery.delivered,
        path=delivery.path,
        hops=delivery.hops,
        reason=reason,
        at_s=delivery.at_s,
    )


class MeshRoutingFacade:
    """Wraps ``MeshNetwork``; adds only simulated inbox bookkeeping.

    Physical link margins, ETX path selection, TTL, dedup and store-and-forward
    all remain the responsibility of the wrapped ``MeshNetwork``.  This facade
    translates its ``Delivery`` objects into explicitly simulated results and
    keeps a simple in-process inbox for ``receive``.
    """

    def __init__(
        self,
        cfg: RFConfig | None = None,
        *,
        seed: int = 42,
        base_id: str = BASE_NODE,
        ttl: int = 8,
    ) -> None:
        self.cfg = cfg or RFConfig()
        self._net = MeshNetwork(self.cfg, seed=seed, base_id=base_id, ttl=ttl)
        self._inbox: dict[str, list[SimulatedMessage]] = {}
        self._now_s = 0.0

    def update(
        self,
        positions: Mapping[str, Vec3],
        healthy: Optional[set[str]] = None,
        now_s: float = 0.0,
    ) -> None:
        """Refresh the wrapped network from simulated positions/health."""

        self._now_s = now_s
        self._net.update(dict(positions), healthy)

    def route(self, src: str, dst: str) -> Route:
        """Return the ETX route computed by the wrapped ``MeshNetwork``."""

        return self._net.route(src, dst)

    def send(
        self,
        src: str,
        dst: str,
        payload: Optional[dict[str, Any]] = None,
        *,
        kind: str = "data",
        ttl: Optional[int] = None,
        now_s: Optional[float] = None,
    ) -> SimulatedDelivery:
        """Simulate sending one message; never touches a real radio/socket."""

        now = self._now_s if now_s is None else now_s
        self._now_s = now
        packet = self._net.new_packet(
            src, dst, now, kind=kind, ttl=ttl, payload=payload or {}
        )
        delivery = self._net.send(packet, now)
        result = _translate_delivery(
            delivery, frozenset(self._net.queued_ids), src=src, dst=dst
        )
        if result.delivered:
            self._inbox.setdefault(dst, []).append(
                SimulatedMessage(
                    message_id=packet.packet_id,
                    src=src,
                    dst=dst,
                    kind=packet.kind,
                    payload=dict(packet.payload),
                    created_at_s=packet.created_at_s,
                    path=delivery.path,
                    hops=delivery.hops,
                )
            )
        return result

    def receive(self, peer_id: str) -> tuple[SimulatedMessage, ...]:
        """Drain and return simulated messages addressed to ``peer_id``."""

        return tuple(self._inbox.pop(peer_id, ()))

    def peek(self, peer_id: str) -> tuple[SimulatedMessage, ...]:
        return tuple(self._inbox.get(peer_id, ()))

    def clear_inbox(self) -> None:
        """Drop all simulated in-process inbox state (used on plugin stop)."""

        self._inbox.clear()

    def flush(self, now_s: float) -> tuple[SimulatedDelivery, ...]:
        """Retry store-and-forward packets via the wrapped ``MeshNetwork``."""

        self._now_s = now_s
        results: list[SimulatedDelivery] = []
        for delivery in self._net.flush(now_s):
            packet = self._net.tracker.sent.get(delivery.packet_id)
            src = packet.src if packet else ""
            dst = packet.dst if packet else ""
            result = _translate_delivery(
                delivery, frozenset(self._net.queued_ids), src=src, dst=dst
            )
            results.append(result)
            if result.delivered:
                self._inbox.setdefault(result.dst, []).append(
                    SimulatedMessage(
                        message_id=result.message_id,
                        src=packet.src if packet else "",
                        dst=result.dst,
                        kind=packet.kind if packet else "data",
                        payload=dict(packet.payload) if packet else {},
                        created_at_s=packet.created_at_s if packet else now_s,
                        path=delivery.path,
                        hops=delivery.hops,
                    )
                )
        return tuple(results)

    def summary(self) -> dict[str, Any]:
        return {"simulated": True, **self._net.summary()}


class LinkHealthMonitor:
    """Read-only topology view plus a simulated lost/degraded link overlay.

    Physical link state is obtained from ``topology_from_positions``.  The
    overlay only changes how a link is *reported* (and which nodes are treated
    as usable by the plugin); it never fabricates a real measurement.
    """

    def __init__(
        self,
        cfg: RFConfig | None = None,
        *,
        seed: int = 42,
        base_id: str = BASE_NODE,
        min_usable_margin_db: float = 0.0,
        degraded_extra_loss_db: float = 8.0,
    ) -> None:
        self.cfg = cfg or RFConfig()
        self.seed = seed
        self.base_id = base_id
        self.min_usable_margin_db = min_usable_margin_db
        self.degraded_extra_loss_db = degraded_extra_loss_db
        self._now_s = 0.0
        self._overrides: dict[tuple[str, str], _LinkOverride] = {}
        self._topology = NetworkTopology.empty(
            self.cfg, now_s=0.0, seed=seed, base_id=base_id
        )

    # -- topology input ----------------------------------------------------

    def update(
        self,
        positions: Mapping[str, Vec3],
        *,
        now_s: float = 0.0,
        healthy: Optional[Iterable[str]] = None,
        include_base: bool = False,
    ) -> NetworkTopology:
        """Build a fresh simulated topology snapshot from peer positions."""

        self._now_s = now_s
        self._topology = topology_from_positions(
            dict(positions),
            self.cfg,
            now_s=now_s,
            seed=self.seed,
            base_id=self.base_id,
            healthy=healthy,
            include_base=include_base,
            min_usable_margin_db=self.min_usable_margin_db,
        )
        return self._topology

    @property
    def topology(self) -> NetworkTopology:
        return self._topology

    @property
    def nominal_range_m(self) -> float:
        """Usable range at zero margin from the public RF model (simulated)."""

        return max_range_m(self.cfg)

    # -- simulated fault overlay -------------------------------------------

    def mark_lost(self, a: str, b: str, reason: str = "simulated link loss") -> None:
        """Mark a simulated link lost (no real radio is affected)."""

        self._overrides[_pair(a, b)] = _LinkOverride(LinkCondition.LOST, reason=reason)

    def mark_degraded(
        self,
        a: str,
        b: str,
        extra_loss_db: Optional[float] = None,
        reason: str = "simulated link degradation",
    ) -> None:
        """Apply extra path loss to a simulated link via the public RF model."""

        loss = self.degraded_extra_loss_db if extra_loss_db is None else extra_loss_db
        self._overrides[_pair(a, b)] = _LinkOverride(
            LinkCondition.DEGRADED, extra_loss_db=loss, reason=reason
        )

    def recover(self, a: str, b: str) -> bool:
        """Remove a simulated fault; return True when a fault was removed."""

        return self._overrides.pop(_pair(a, b), None) is not None

    def recover_all(self) -> None:
        """Clear every simulated fault overlay."""

        self._overrides.clear()

    def has_faults(self) -> bool:
        return bool(self._overrides)

    # -- health views ------------------------------------------------------

    def link_health(self, a: str, b: str) -> Optional[LinkHealth]:
        """Return the effective health of one simulated link, if it exists."""

        key = _pair(a, b)
        state = next(
            (link for link in self._topology.links if _pair(link.a, link.b) == key),
            None,
        )
        if state is None:
            return None
        return self._evaluate(state)

    def all_link_health(self) -> tuple[LinkHealth, ...]:
        return tuple(self._evaluate(link) for link in self._topology.links)

    def usable_nodes(self) -> set[str]:
        """Nodes participating in at least one currently usable simulated link.

        A lone registered peer (no pairs exist) is kept healthy so a degenerate
        one-node simulation can still issue a self-route.
        """

        nodes = set(self._topology.node_ids)
        if len(nodes) <= 1:
            return nodes
        result: set[str] = set()
        for health in self.all_link_health():
            if health.usable:
                result.update((health.a, health.b))
        return result

    def route_quality(self, src: str, dst: Optional[str] = None) -> RouteQuality:
        """Physical ETX route quality from the (immutable) topology snapshot.

        This does not include the simulated fault overlay; use ``connected``
        or ``disconnected_from`` for overlay-aware connectivity checks.
        """

        return self._topology.route_quality(src, dst)

    # -- overlay-aware connectivity (not ETX routing) -----------------------

    def _adjacency(self) -> dict[str, set[str]]:
        adjacency: dict[str, set[str]] = {node: set() for node in self._topology.node_ids}
        for health in self.all_link_health():
            if health.usable:
                adjacency[health.a].add(health.b)
                adjacency[health.b].add(health.a)
        return adjacency

    def component_of(self, node: str) -> tuple[str, ...]:
        """Sorted connected component of ``node`` over usable simulated links."""

        adjacency = self._adjacency()
        if node not in adjacency:
            return ()
        seen = {node}
        frontier = [node]
        while frontier:
            current = frontier.pop()
            for neighbor in adjacency[current]:
                if neighbor not in seen:
                    seen.add(neighbor)
                    frontier.append(neighbor)
        return tuple(sorted(seen))

    def connected(self, a: str, b: str) -> bool:
        return b in self.component_of(a)

    def disconnected_from(self, base_id: str) -> tuple[str, ...]:
        """Sorted peers with no usable simulated path to ``base_id``."""

        connected = set(self.component_of(base_id))
        return tuple(node for node in self._topology.node_ids if node not in connected)

    # -- internals ---------------------------------------------------------

    def _evaluate(self, link: LinkState) -> LinkHealth:
        override = self._overrides.get(_pair(link.a, link.b))
        margin = link.margin_db
        reason = ""

        if override is not None and override.condition is LinkCondition.DEGRADED:
            # Reuse the public RF model; do not duplicate the path-loss formula.
            margin = margin_db(link.distance_m, self.cfg, override.extra_loss_db)
            reason = override.reason

        success_prob = success_probability(margin, self.cfg)
        etx = expected_transmissions(success_prob, self.cfg.max_retries)

        if override is not None and override.condition is LinkCondition.LOST:
            margin = min(margin, self.min_usable_margin_db - 1.0)
            success_prob = 0.001
            etx = math.inf
            condition = LinkCondition.LOST
            reason = override.reason
        elif margin <= self.min_usable_margin_db:
            condition = LinkCondition.LOST
            reason = reason or "link margin below usable threshold"
        elif override is not None and override.condition is LinkCondition.DEGRADED:
            condition = LinkCondition.DEGRADED
        else:
            condition = LinkCondition.HEALTHY

        return LinkHealth(
            a=link.a,
            b=link.b,
            distance_m=link.distance_m,
            margin_db=margin,
            success_prob=success_prob,
            etx=etx,
            condition=condition,
            observed_at_s=link.observed_at_s,
            reason=reason,
        )


__all__ = [
    "LinkCondition",
    "LinkHealth",
    "LinkHealthMonitor",
    "MeshRoutingFacade",
    "SimulatedDelivery",
    "SimulatedDeliveryStatus",
    "SimulatedMessage",
]
