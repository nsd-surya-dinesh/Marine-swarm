"""Typed, read-only network-topology view over the ETX mesh graph.

This module is a thin data/model layer.  It *reuses*
:class:`drone_os.mesh.routing.MeshGraph` for the RF link budget and ETX
shortest-path search; it does not duplicate or replace that router.  Nothing
here issues commands, mutates fleet state, or interacts with the SafetyKernel.

All quantities carry explicit units in their names: metres (``*_m``),
decibels (``*_db``), seconds (``*_s``) and probabilities on ``[0, 1]``.
Snapshots are timestamped with ``observed_at_s`` / ``built_at_s`` so callers can
tell how fresh a view is.

Connectivity (connected components, partitions, base reachability) is decided
from *usable* links only: a link is usable when its link margin is strictly
greater than ``min_usable_margin_db`` (default 0 dB, i.e. received power above
sensitivity).  The physical graph is sparse; :class:`MeshGraph` still assigns a
(potentially terrible) ETX to every pair, which is why ETX route queries are
only answered inside a connected component.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Iterable, Mapping, Optional

from ..core.fleet_state import FleetState
from ..core.models import Vec3
from .rf_model import RFConfig
from .routing import BASE_NODE, MeshGraph

DEFAULT_SEED = 42


@dataclass(frozen=True)
class LinkState:
    """Measured state of one undirected mesh link (``a`` < ``b``).

    A snapshot contains an entry for every node pair; usability is decided by
    comparing ``margin_db`` with a topology's ``min_usable_margin_db``.

    Units: ``distance_m`` metres, ``margin_db`` decibels, ``success_prob`` a
    packet success probability on ``[0.001, 0.999]``, ``etx`` the expected
    number of transmissions for one hop (unitless, ``>= 1``), and
    ``observed_at_s`` the simulation time the snapshot was taken.
    """

    a: str
    b: str
    distance_m: float
    margin_db: float
    success_prob: float
    etx: float
    observed_at_s: float


@dataclass(frozen=True)
class RouteQuality:
    """Quality of the best ETX route from ``src`` to ``dst``.

    ``quality`` is ``bottleneck_p`` when the route is physically reachable and
    ``0.0`` otherwise, matching the relay manager's route-quality convention.
    ``etx`` is ``inf`` for an unreachable route.  ``observed_at_s`` is the time
    of the topology snapshot the route was computed from.
    """

    src: str
    dst: str
    path: tuple[str, ...] = ()
    hops: int = 0
    etx: float = math.inf
    bottleneck_p: float = 0.0
    quality: float = 0.0
    reachable: bool = False
    observed_at_s: float = 0.0


@dataclass(frozen=True)
class NetworkTopology:
    """Immutable network snapshot derived from a :class:`MeshGraph`.

    ``nodes`` is a read-only mapping of node id to ENU position in metres;
    ``links`` is sorted by ``(a, b)``; ``components`` is sorted by its first
    member and each component's members are sorted.  These invariants make the
    view deterministic for a given set of sorted node ids and RF seed.

    The wrapped graph is held privately and only queried for ETX routes.
    """

    built_at_s: float
    base_id: str
    seed: int
    min_usable_margin_db: float
    nodes: Mapping[str, Vec3]
    links: tuple[LinkState, ...]
    components: tuple[tuple[str, ...], ...]
    _graph: MeshGraph = field(repr=False, compare=False)

    # -- identity / structure --------------------------------------------

    @property
    def node_ids(self) -> tuple[str, ...]:
        """Sorted node ids in this snapshot."""
        return tuple(sorted(self.nodes))

    @property
    def partition_count(self) -> int:
        return len(self.components)

    @property
    def is_partitioned(self) -> bool:
        """True when the usable-link graph has more than one component."""
        return len(self.components) > 1

    def component_of(self, node: str) -> tuple[str, ...]:
        """Return the sorted component containing ``node``, or ``()``."""
        for component in self.components:
            if node in component:
                return component
        return ()

    def is_connected(self, a: str, b: str) -> bool:
        """True when ``a`` and ``b`` share a usable-link component."""
        if a not in self.nodes or b not in self.nodes:
            return False
        return bool(self.component_of(a)) and self.component_of(a) == self.component_of(b)

    def connected_to_base(self, node: str) -> bool:
        """Physical connectivity check: is ``node`` in the base component?"""
        if node == self.base_id:
            return node in self.nodes
        return self.is_connected(node, self.base_id)

    # -- route quality ----------------------------------------------------

    def route_quality(self, src: str, dst: Optional[str] = None) -> RouteQuality:
        """Best ETX route quality from ``src`` to ``dst`` (default: base).

        ETX path selection is delegated to :class:`MeshGraph`; this method only
        gates the query on physical connectivity and normalises the result.
        """
        target = self.base_id if dst is None else dst
        if src not in self.nodes or target not in self.nodes:
            return RouteQuality(src, target, observed_at_s=self.built_at_s)
        if not self.is_connected(src, target):
            return RouteQuality(src, target, observed_at_s=self.built_at_s)
        if src == target:
            return RouteQuality(
                src,
                target,
                path=(src,),
                hops=0,
                etx=0.0,
                bottleneck_p=1.0,
                quality=1.0,
                reachable=True,
                observed_at_s=self.built_at_s,
            )

        route = self._graph.shortest_etx_route(src, target)
        quality = route.bottleneck_p if route.reachable else 0.0
        return RouteQuality(
            src,
            target,
            path=route.path,
            hops=route.hops,
            etx=route.etx,
            bottleneck_p=route.bottleneck_p,
            quality=quality,
            reachable=route.reachable,
            observed_at_s=self.built_at_s,
        )

    def quality_summary(self, dst: Optional[str] = None) -> dict[str, Any]:
        """Aggregate route quality for every node toward ``dst`` (default base).

        Unreachable nodes contribute ``0.0`` quality and are listed separately.
        All lists are sorted and key order is stable for reproducible reports.
        """
        target = self.base_id if dst is None else dst
        others = [node for node in self.node_ids if node != target]
        qualities = {node: self.route_quality(node, target) for node in others}
        reachable = [node for node in others if qualities[node].reachable]
        unreachable = [node for node in others if not qualities[node].reachable]
        q_values = [qualities[node].quality for node in others]
        etx_values = [
            qualities[node].etx for node in others if math.isfinite(qualities[node].etx)
        ]
        return {
            "dst": target,
            "observed_at_s": self.built_at_s,
            "node_count": len(self.nodes),
            "evaluated_nodes": len(others),
            "reachable_nodes": reachable,
            "unreachable_nodes": unreachable,
            "reachable_fraction": len(reachable) / len(others) if others else 1.0,
            "mean_quality": sum(q_values) / len(q_values) if q_values else 0.0,
            "min_quality": min(q_values) if q_values else 0.0,
            "max_quality": max(q_values) if q_values else 0.0,
            "mean_etx": sum(etx_values) / len(etx_values) if etx_values else None,
            "partition_count": self.partition_count,
        }

    def base_connectivity(self) -> dict[str, Any]:
        """Read-only connectivity report relative to the configured base."""
        summary = self.quality_summary(self.base_id)
        return {
            "base_id": self.base_id,
            "connected": summary["reachable_nodes"],
            "disconnected": summary["unreachable_nodes"],
            "all_connected": not summary["unreachable_nodes"],
            "mean_quality": summary["mean_quality"],
            "partition_count": summary["partition_count"],
            "observed_at_s": self.built_at_s,
        }

    @classmethod
    def empty(
        cls,
        cfg: Optional[RFConfig | Any] = None,
        *,
        now_s: float = 0.0,
        seed: int = DEFAULT_SEED,
        base_id: str = BASE_NODE,
    ) -> "NetworkTopology":
        """Build a valid topology with no nodes, links or components."""
        return topology_from_positions(
            {}, _coerce_rf(cfg), now_s=now_s, seed=seed,
            base_id=base_id, include_base=False,
        )


# -- construction ---------------------------------------------------------


def _coerce_rf(cfg: Optional[RFConfig | Any]) -> RFConfig:
    """Accept an RFConfig, a MeshConfig-like object, or None (defaults)."""
    if cfg is None:
        return RFConfig()
    if isinstance(cfg, RFConfig):
        return cfg
    return RFConfig.from_mesh_config(cfg)


def _components(
    node_ids: tuple[str, ...], edges: Iterable[tuple[str, str]]
) -> tuple[tuple[str, ...], ...]:
    """Deterministic connected components via union-find over sorted ids."""
    parent = {node: node for node in node_ids}

    def find(node: str) -> str:
        root = node
        while parent[root] != root:
            root = parent[root]
        while parent[node] != root:
            parent[node], node = root, parent[node]
        return root

    for a, b in edges:
        ra, rb = find(a), find(b)
        if ra != rb:
            # Deterministic root: always keep the lexicographically smaller id.
            parent[max(ra, rb)] = min(ra, rb)

    groups: dict[str, list[str]] = {}
    for node in node_ids:
        groups.setdefault(find(node), []).append(node)
    return tuple(
        tuple(sorted(members)) for _, members in sorted(groups.items())
    )


def topology_from_positions(
    positions: Mapping[str, Vec3],
    cfg: Optional[RFConfig | Any] = None,
    *,
    now_s: float = 0.0,
    seed: int = DEFAULT_SEED,
    base_id: str = BASE_NODE,
    base_position: Optional[Vec3] = None,
    healthy: Optional[Iterable[str]] = None,
    include_base: bool = True,
    min_usable_margin_db: float = 0.0,
) -> NetworkTopology:
    """Build a topology from a node-id -> ENU position mapping.

    ``healthy`` restricts which nodes are included (the base, when included,
    is unaffected).  When ``include_base`` is true and ``base_id`` is absent
    from ``positions``, ``base_position`` is used, defaulting to the mission
    origin ``Vec3.zero()``.  Set ``include_base=False`` to allow a genuinely
    empty topology.
    """
    rf = _coerce_rf(cfg)
    allowed = None if healthy is None else set(healthy)
    nodes: dict[str, Vec3] = {
        uid: pos
        for uid, pos in sorted(positions.items())
        if (allowed is None or uid in allowed)
    }
    if include_base and base_id not in nodes:
        nodes[base_id] = base_position if base_position is not None else Vec3.zero()

    graph = MeshGraph(dict(nodes), rf, seed)

    links = tuple(
        LinkState(
            a=link.a,
            b=link.b,
            distance_m=link.distance_m,
            margin_db=link.margin_db,
            success_prob=link.success_prob,
            etx=link.etx,
            observed_at_s=now_s,
        )
        for (a, b), link in sorted(graph.links.items())
        if a < b
    )
    usable_edges = [
        (link.a, link.b)
        for link in links
        if link.margin_db > min_usable_margin_db
    ]
    components = _components(tuple(sorted(nodes)), usable_edges)

    return NetworkTopology(
        built_at_s=now_s,
        base_id=base_id,
        seed=seed,
        min_usable_margin_db=min_usable_margin_db,
        nodes=MappingProxyType(nodes),
        links=links,
        components=components,
        _graph=graph,
    )


def topology_from_fleet_state(
    fleet: FleetState,
    cfg: Optional[RFConfig | Any] = None,
    *,
    now_s: Optional[float] = None,
    seed: int = DEFAULT_SEED,
    base_id: str = BASE_NODE,
    healthy: Optional[Iterable[str]] = None,
    include_base: bool = True,
    min_usable_margin_db: float = 0.0,
) -> NetworkTopology:
    """Build a topology snapshot from the authoritative :class:`FleetState`.

    When ``healthy`` is omitted, only UAVs returned by
    :meth:`FleetState.available_uavs` (not faulted, not charging) are included.
    ``now_s`` defaults to ``fleet.last_update_s``.  The base node is placed at
    ``fleet.base_enu``.  If no RF config is supplied, :class:`RFConfig`
    defaults are used (they match the default ``MeshConfig`` values).
    """
    allowed = (
        {uav.uav_id for uav in fleet.available_uavs()}
        if healthy is None
        else set(healthy)
    )
    positions: dict[str, Vec3] = {
        uid: uav.position
        for uid, uav in fleet.uavs.items()
        if uid in allowed and uid != base_id
    }
    if include_base:
        positions[base_id] = fleet.base_enu

    return topology_from_positions(
        positions,
        cfg,
        now_s=fleet.last_update_s if now_s is None else now_s,
        seed=seed,
        base_id=base_id,
        healthy=None,
        include_base=False,
        min_usable_margin_db=min_usable_margin_db,
    )
