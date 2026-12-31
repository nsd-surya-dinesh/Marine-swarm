"""AeroMesh-referenced marine communication adapters (SIMULATED, transport-independent).

Physical constraints enforced here:
* Underwater RF / Wi-Fi / GNSS are **never** accepted as dependable underwater
  communication or positioning.  ``SURFACE_RF`` and ``SURFACE_RELAY`` are
  surface-only; GNSS position requests from underwater nodes are rejected.
* Acoustic communication is modelled with configurable latency, limited
  bandwidth and packet loss.
* Surface vehicles can be registered as relays between underwater and GCS.
* Store-and-forward, message prioritization, delayed telemetry, link-quality
  monitoring, packet-loss handling, network partition detection and
  reconnection/synchronization are implemented in-process only.

No socket, radio, modem, tether interface or production mesh cryptography is
implemented or claimed.  HMAC message integrity is a software check only.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import random
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable

from .types import (
    LinkState,
    MarineVehicleType,
    MessagePriority,
    TransportKind,
)

SURFACE_ONLY_TRANSPORTS = frozenset(
    {TransportKind.SURFACE_RF, TransportKind.SURFACE_RELAY}
)
UNDERWATER_TRANSPORTS = frozenset(
    {
        TransportKind.TETHER_ETHERNET,
        TransportKind.SERIAL,
        TransportKind.ACOUSTIC_MODEM,
    }
)
FORBIDDEN_UNDERWATER_TRANSPORTS = frozenset(
    {"UNDERWATER_RF", "WIFI", "GNSS"}
)


class DeliveryStatus(str, Enum):
    DELIVERED = "DELIVERED"
    DELAYED = "DELAYED"
    QUEUED = "QUEUED"
    DROPPED = "DROPPED"
    NO_ROUTE = "NO_ROUTE"
    REJECTED_CONSTRAINT = "REJECTED_CONSTRAINT"
    INTEGRITY_FAILED = "INTEGRITY_FAILED"
    SIZE_EXCEEDED = "SIZE_EXCEEDED"
    DUPLICATE = "DUPLICATE"


@dataclass(frozen=True)
class TransportProfile:
    """Configuration for one simulated transport; all numeric limits optional."""

    kind: TransportKind
    underwater_capable: bool = False
    surface_only: bool = False
    latency_s: float = 0.0
    packet_loss_prob: float = 0.0
    bandwidth_bits_per_s: float | None = None
    max_payload_bytes: int | None = None
    attenuation_db_per_m: float | None = None
    note: str = "SIMULATED transport abstraction only; no radio/modem hardware"

    def __post_init__(self) -> None:
        if not (0.0 <= self.latency_s) or not (0.0 <= self.packet_loss_prob <= 1.0):
            raise ValueError("latency_s must be >= 0 and packet_loss_prob in [0, 1]")
        if self.bandwidth_bits_per_s is not None and self.bandwidth_bits_per_s <= 0:
            raise ValueError("bandwidth_bits_per_s must be > 0 or None")
        if self.max_payload_bytes is not None and self.max_payload_bytes <= 0:
            raise ValueError("max_payload_bytes must be > 0 or None")


def default_profiles() -> dict[TransportKind, TransportProfile]:
    """Inert transport profiles: no latency/loss/bandwidth claim by default."""

    return {
        TransportKind.SURFACE_RF: TransportProfile(
            TransportKind.SURFACE_RF, underwater_capable=False, surface_only=True
        ),
        TransportKind.TETHER_ETHERNET: TransportProfile(
            TransportKind.TETHER_ETHERNET, underwater_capable=True
        ),
        TransportKind.SERIAL: TransportProfile(
            TransportKind.SERIAL, underwater_capable=True
        ),
        TransportKind.ACOUSTIC_MODEM: TransportProfile(
            TransportKind.ACOUSTIC_MODEM, underwater_capable=True
        ),
        TransportKind.SURFACE_RELAY: TransportProfile(
            TransportKind.SURFACE_RELAY, underwater_capable=False, surface_only=True
        ),
        TransportKind.STORE_AND_FORWARD: TransportProfile(
            TransportKind.STORE_AND_FORWARD, underwater_capable=True
        ),
    }


@dataclass(frozen=True)
class MarineMessage:
    """Transport-independent marine message with explicit integrity metadata."""

    message_id: str
    src: str
    dst: str
    kind: str
    payload: dict[str, Any] = field(default_factory=dict)
    priority: MessagePriority = MessagePriority.NORMAL
    created_at_s: float = 0.0
    transport: TransportKind = TransportKind.SURFACE_RF
    integrity: str | None = None
    simulated: bool = True

    def payload_bytes(self) -> int:
        return len(
            json.dumps(self.payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        )


@dataclass(frozen=True)
class MarineDelivery:
    status: DeliveryStatus
    message_id: str
    src: str
    dst: str
    at_s: float
    path: tuple[str, ...] = ()
    transport: TransportKind = TransportKind.SURFACE_RF
    reason: str = ""
    simulated: bool = True

    @property
    def delivered(self) -> bool:
        return self.status is DeliveryStatus.DELIVERED


class MarineMessageIntegrity:
    """Optional HMAC-SHA256 message integrity (software only).

    No encryption, peer authentication, PKI or production mesh security is
    claimed.  When no key is configured, messages may be sent unsigned but
    ``enforce=True`` rejects them.  Digest covers canonical message fields.
    """

    def __init__(self, secret: bytes | None = None, *, enforce: bool = False) -> None:
        self._secret = bytes(secret) if secret else None
        self.enforce = bool(enforce)

    @property
    def available(self) -> bool:
        return self._secret is not None

    @staticmethod
    def canonical(msg: MarineMessage) -> bytes:
        data = {
            "message_id": msg.message_id,
            "src": msg.src,
            "dst": msg.dst,
            "kind": msg.kind,
            "payload": msg.payload,
            "priority": msg.priority.value,
            "created_at_s": msg.created_at_s,
            "transport": msg.transport.value,
        }
        return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")

    def sign(self, msg: MarineMessage) -> MarineMessage:
        if self._secret is None:
            return msg
        digest = hmac.new(self._secret, self.canonical(msg), hashlib.sha256).hexdigest()
        return MarineMessage(
            message_id=msg.message_id, src=msg.src, dst=msg.dst, kind=msg.kind,
            payload=dict(msg.payload), priority=msg.priority, created_at_s=msg.created_at_s,
            transport=msg.transport, integrity=digest,
        )

    def verify(self, msg: MarineMessage) -> bool:
        if self._secret is None:
            return not self.enforce
        if not isinstance(msg.integrity, str) or len(msg.integrity) != 64:
            return False
        expected = hmac.new(self._secret, self.canonical(msg), hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, msg.integrity)

    def status(self) -> dict[str, Any]:
        return {
            "hmac_integrity": "IMPLEMENTED" if self.available else "NOT_CONFIGURED",
            "enforced": self.enforce and self.available,
            "encryption": "NOT_IMPLEMENTED",
            "mutual_authentication": "NOT_IMPLEMENTED",
            "tls": "NOT_IMPLEMENTED",
            "production_mesh_security": "NOT_CLAIMED",
            "simulated": True,
        }


@dataclass(frozen=True)
class MarineNode:
    node_id: str
    vehicle_type: MarineVehicleType | None = None
    underwater: bool = False
    surface_relay: bool = False
    base_station: bool = False

    def __post_init__(self) -> None:
        if self.vehicle_type is not None:
            object.__setattr__(self, "vehicle_type", MarineVehicleType(self.vehicle_type))


class MarineLinkMonitor:
    """Link quality, fault overlay and partition detection for marine nodes."""

    def __init__(self, *, seed: int = 42) -> None:
        self._rng = random.Random(seed)
        self._nodes: dict[str, MarineNode] = {}
        self._state: dict[tuple[str, str], LinkState] = {}
        self._quality: dict[tuple[str, str], float] = {}
        self._seen_ids: set[str] = set()

    @staticmethod
    def _key(a: str, b: str) -> tuple[str, str]:
        return (a, b) if a <= b else (b, a)

    def register_node(self, node: MarineNode) -> None:
        self._nodes[node.node_id] = node
        for other in self._nodes:
            if other != node.node_id:
                key = self._key(node.node_id, other)
                self._state.setdefault(key, LinkState.CONNECTED)
                self._quality.setdefault(key, 1.0)

    def nodes(self) -> tuple[MarineNode, ...]:
        return tuple(self._nodes[node_id] for node_id in sorted(self._nodes))

    def set_link(self, a: str, b: str, state: LinkState | str, quality: float | None = None) -> None:
        key = self._key(a, b)
        normalized = LinkState(state)
        self._state[key] = normalized
        if quality is not None:
            self._quality[key] = max(0.0, min(1.0, float(quality)))
        elif normalized in (LinkState.LOST, LinkState.PARTITIONED):
            self._quality[key] = 0.0
        elif normalized is LinkState.DEGRADED:
            self._quality[key] = 0.5
        else:
            self._quality[key] = 1.0

    def link_state(self, a: str, b: str) -> LinkState:
        return self._state.get(self._key(a, b), LinkState.UNKNOWN)

    def link_quality(self, a: str, b: str) -> float | None:
        return self._quality.get(self._key(a, b))

    def usable(self, a: str, b: str) -> bool:
        return self.link_state(a, b) in (LinkState.CONNECTED, LinkState.DEGRADED)

    def components(self) -> tuple[tuple[str, ...], ...]:
        """Connected components over currently usable links (partition detection)."""

        adjacency = {node_id: set() for node_id in self._nodes}
        for (a, b), state in self._state.items():
            if state in (LinkState.CONNECTED, LinkState.DEGRADED):
                adjacency.setdefault(a, set()).add(b)
                adjacency.setdefault(b, set()).add(a)
        seen: set[str] = set()
        result: list[tuple[str, ...]] = []
        for node_id in sorted(adjacency):
            if node_id in seen:
                continue
            stack = [node_id]
            component: set[str] = set()
            while stack:
                current = stack.pop()
                if current in component:
                    continue
                component.add(current)
                stack.extend(adjacency[current] - component)
            seen.update(component)
            result.append(tuple(sorted(component)))
        return tuple(result)

    def partitions(self) -> int:
        return max(0, len(self.components()) - 1)

    def connected(self, a: str, b: str) -> bool:
        return any({a, b}.issubset(set(component)) for component in self.components())

    def recover_all(self) -> int:
        changed = sum(
            1 for state in self._state.values()
            if state in (LinkState.LOST, LinkState.PARTITIONED, LinkState.DEGRADED)
        )
        for key in self._state:
            self._state[key] = LinkState.CONNECTED
            self._quality[key] = 1.0
        return changed

    def diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "nodes": [n.node_id for n in self.nodes()],
            "components": [list(c) for c in self.components()],
            "partitions": self.partitions(),
            "links": {
                f"{a}--{b}": {"state": state.value, "quality": self._quality[(a, b)]}
                for (a, b), state in sorted(self._state.items())
            },
        }


class MarineMeshTransport:
    """AeroMesh-pattern in-process transport manager for marine vehicles.

    Follows the ``SimulatedMessage`` / ``SimulatedDelivery`` / link-health
    facade pattern of ``ss_droneos.domains.aeromesh.mesh`` while adding marine
    transport constraints, priority, delayed telemetry and store-and-forward.
    """

    def __init__(
        self,
        *,
        profiles: dict[TransportKind, TransportProfile] | None = None,
        integrity: MarineMessageIntegrity | None = None,
        seed: int = 42,
        link_monitor: MarineLinkMonitor | None = None,
    ) -> None:
        self.profiles = dict(profiles or default_profiles())
        self.integrity = integrity or MarineMessageIntegrity()
        self.links = link_monitor or MarineLinkMonitor(seed=seed)
        self._rng = random.Random(seed)
        self._store_forward: list[MarineMessage] = []
        self._delayed_telemetry: list[MarineMessage] = []
        self._inbox: dict[str, list[MarineMessage]] = {}
        self._seen_ids: set[str] = set()
        self._seq = 0
        self._stats = {
            "sent": 0,
            "delivered": 0,
            "dropped": 0,
            "queued": 0,
            "constraint_rejections": 0,
            "integrity_rejections": 0,
            "reconnections": 0,
        }

    def next_message_id(self) -> str:
        self._seq += 1
        return f"marine-msg-{self._seq:06d}"

    def register_node(self, node: MarineNode) -> None:
        self.links.register_node(node)

    def set_link(self, a: str, b: str, state: LinkState | str, quality: float | None = None) -> None:
        self.links.set_link(a, b, state, quality)

    def recover_all_links(self) -> int:
        changed = self.links.recover_all()
        if changed:
            self._stats["reconnections"] += 1
        return changed

    def partitions(self) -> int:
        return self.links.partitions()

    def _node(self, node_id: str) -> MarineNode | None:
        return next((n for n in self.links.nodes() if n.node_id == node_id), None)

    @staticmethod
    def _forbidden_transport_reason(
        msg: MarineMessage, src_node: MarineNode | None, dst_node: MarineNode | None
    ) -> str:
        requested = str(msg.transport.value).upper()
        if requested in FORBIDDEN_UNDERWATER_TRANSPORTS:
            return f"forbidden transport {requested} (no dependable underwater RF/Wi-Fi/GNSS)"
        underwater = bool(
            (src_node and src_node.underwater) or (dst_node and dst_node.underwater)
        )
        if underwater and msg.transport in SURFACE_ONLY_TRANSPORTS:
            return f"{msg.transport.value} is surface-only; underwater node cannot use it"
        if str(msg.payload.get("position_source", "")).upper() == "UNDERWATER_GNSS":
            return "underwater GNSS is never an available positioning method"
        return ""

    def send(self, msg: MarineMessage, *, now_s: float | None = None) -> MarineDelivery:
        """Validate, integrity-check and attempt one simulated delivery."""

        self._stats["sent"] += 1
        now = msg.created_at_s if now_s is None else float(now_s)
        src_node = self._node(msg.src)
        dst_node = self._node(msg.dst)

        if msg.message_id in self._seen_ids:
            return MarineDelivery(
                DeliveryStatus.DUPLICATE, msg.message_id, msg.src, msg.dst, now,
                transport=msg.transport, reason="duplicate message_id",
            )
        # Only accepted/queued messages consume their message_id. Rejected or
        # dropped messages may legitimately be retried with the same id.
        reason = self._forbidden_transport_reason(msg, src_node, dst_node)
        if reason:
            self._stats["constraint_rejections"] += 1
            return MarineDelivery(
                DeliveryStatus.REJECTED_CONSTRAINT, msg.message_id, msg.src, msg.dst, now,
                transport=msg.transport, reason=reason,
            )
        if self.integrity.enforce and not self.integrity.verify(msg):
            self._stats["integrity_rejections"] += 1
            return MarineDelivery(
                DeliveryStatus.INTEGRITY_FAILED, msg.message_id, msg.src, msg.dst, now,
                transport=msg.transport, reason="HMAC integrity check failed",
            )

        profile = self.profiles.get(msg.transport)
        if profile is None:
            return MarineDelivery(
                DeliveryStatus.NO_ROUTE, msg.message_id, msg.src, msg.dst, now,
                transport=msg.transport, reason="transport profile unavailable",
            )
        if profile.max_payload_bytes is not None and msg.payload_bytes() > profile.max_payload_bytes:
            return MarineDelivery(
                DeliveryStatus.SIZE_EXCEEDED, msg.message_id, msg.src, msg.dst, now,
                transport=msg.transport, reason="payload exceeds configured transport limit",
            )
        if profile.bandwidth_bits_per_s is not None:
            duration = msg.payload_bytes() * 8.0 / float(profile.bandwidth_bits_per_s)
            arrival_s = now + max(float(profile.latency_s), duration)
        else:
            arrival_s = now + float(profile.latency_s)

        path = self._route(msg, src_node, dst_node)
        if path is None:
            if msg.priority in (MessagePriority.CRITICAL, MessagePriority.HIGH, MessagePriority.NORMAL):
                # Store-and-forward during partition; retried on reconnection/sync.
                self._store_forward.append(msg)
                self._seen_ids.add(msg.message_id)
                self._stats["queued"] += 1
                return MarineDelivery(
                    DeliveryStatus.QUEUED, msg.message_id, msg.src, msg.dst, now,
                    transport=msg.transport, reason="partitioned; queued for store-and-forward",
                )
            return MarineDelivery(
                DeliveryStatus.NO_ROUTE, msg.message_id, msg.src, msg.dst, now,
                transport=msg.transport, reason="no usable simulated path (partition)",
            )

        if self._rng.random() < float(profile.packet_loss_prob):
            self._stats["dropped"] += 1
            return MarineDelivery(
                DeliveryStatus.DROPPED, msg.message_id, msg.src, msg.dst, arrival_s,
                path=path, transport=msg.transport, reason="simulated packet loss",
            )

        if arrival_s > now:
            # Delayed telemetry / acoustic latency: buffer for later drain.
            if msg.priority is MessagePriority.TELEMETRY:
                self._delayed_telemetry.append(msg)
            else:
                self._store_forward.append(msg)
            self._seen_ids.add(msg.message_id)
            self._stats["queued"] += 1
            return MarineDelivery(
                DeliveryStatus.DELAYED, msg.message_id, msg.src, msg.dst, arrival_s,
                path=path, transport=msg.transport, reason="simulated transport latency",
            )

        self._inbox.setdefault(msg.dst, []).append(msg)
        self._seen_ids.add(msg.message_id)
        self._stats["delivered"] += 1
        return MarineDelivery(
            DeliveryStatus.DELIVERED, msg.message_id, msg.src, msg.dst, arrival_s,
            path=path, transport=msg.transport, reason="simulated delivery",
        )

    def _route(
        self,
        msg: MarineMessage,
        src_node: MarineNode | None,
        dst_node: MarineNode | None,
    ) -> tuple[str, ...] | None:
        """Resolve a path, allowing an intermediate surface relay when required."""

        if src_node is None or dst_node is None:
            return None
        if self.links.usable(msg.src, msg.dst):
            return (msg.src, msg.dst)
        # Surface-relay path: underwater -> surface relay -> destination.
        relays = [
            node.node_id
            for node in self.links.nodes()
            if node.surface_relay and node.node_id not in (msg.src, msg.dst)
        ]
        for relay in relays:
            if self.links.usable(msg.src, relay) and self.links.usable(relay, msg.dst):
                if msg.transport is TransportKind.ACOUSTIC_MODEM and dst_node.base_station:
                    return (msg.src, relay, msg.dst)
                return (msg.src, relay, msg.dst)
        return None

    def drain(self, now_s: float, *, include_telemetry: bool = True) -> tuple[MarineDelivery, ...]:
        """Deliver due store-and-forward and delayed-telemetry messages in priority order."""

        pending = list(self._store_forward)
        if include_telemetry:
            pending.extend(self._delayed_telemetry)
        due = [
            (msg.priority.rank, msg.created_at_s, msg)
            for msg in pending
            if self._due_at(msg) <= now_s
        ]
        due.sort(key=lambda item: (item[0], item[1], item[2].message_id))
        self._store_forward = [m for m in self._store_forward if self._due_at(m) > now_s]
        self._delayed_telemetry = [m for m in self._delayed_telemetry if self._due_at(m) > now_s]
        results: list[MarineDelivery] = []
        for _, _, msg in due:
            path = self._route(msg, self._node(msg.src), self._node(msg.dst))
            if path is None:
                self._store_forward.append(msg)
                results.append(
                    MarineDelivery(
                        DeliveryStatus.QUEUED, msg.message_id, msg.src, msg.dst, now_s,
                        transport=msg.transport, reason="still partitioned; retained for retry",
                    )
                )
                continue
            self._inbox.setdefault(msg.dst, []).append(msg)
            self._stats["delivered"] += 1
            results.append(
                MarineDelivery(
                    DeliveryStatus.DELIVERED, msg.message_id, msg.src, msg.dst, now_s,
                    path=path, transport=msg.transport, reason="delivered after latency/reconnect",
                )
            )
        return tuple(results)

    def _due_at(self, msg: MarineMessage) -> float:
        profile = self.profiles.get(msg.transport)
        if profile is None:
            return msg.created_at_s
        latency = float(profile.latency_s)
        if profile.bandwidth_bits_per_s is not None:
            latency = max(latency, msg.payload_bytes() * 8.0 / float(profile.bandwidth_bits_per_s))
        return msg.created_at_s + latency

    def receive(self, node_id: str) -> tuple[MarineMessage, ...]:
        return tuple(self._inbox.pop(str(node_id), []))

    def peek(self, node_id: str) -> tuple[MarineMessage, ...]:
        return tuple(self._inbox.get(str(node_id), []))

    def sync_on_reconnect(self, now_s: float) -> tuple[MarineDelivery, ...]:
        """Reconnect links and flush queued store-and-forward / delayed messages."""

        self.recover_all_links()
        return self.drain(now_s)

    def diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "transport_independent": True,
            "links": self.links.diagnostics(),
            "store_forward_count": len(self._store_forward),
            "delayed_telemetry_count": len(self._delayed_telemetry),
            "statistics": dict(self._stats),
            "integrity": self.integrity.status(),
            "constraints": {
                "underwater_rf_wifi_gnss": "NOT_DEPENDABLE: rejected",
                "acoustic": "latency, bandwidth and packet loss configurable",
                "surface_relay": "supported",
            },
        }


__all__ = [
    "FORBIDDEN_UNDERWATER_TRANSPORTS",
    "SURFACE_ONLY_TRANSPORTS",
    "UNDERWATER_TRANSPORTS",
    "DeliveryStatus",
    "MarineDelivery",
    "MarineLinkMonitor",
    "MarineMessage",
    "MarineMessageIntegrity",
    "MarineMeshTransport",
    "MarineNode",
    "TransportProfile",
    "default_profiles",
]
