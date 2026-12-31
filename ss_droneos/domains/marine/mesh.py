"""MarineMesh — transport-independent framed marine networking stack.

Implements message framing/versioning, adapter lifecycle, route discovery,
ACK/retry, QoS prioritization, bandwidth-aware scheduling, fragmentation and
reassembly, link-quality/latency monitoring, deduplication and
link-loss/reconnection handling.  Every adapter is simulated in-process; no
radio, acoustic modem, serial port or socket is opened.  Transport capabilities
are explicit — acoustic links are high-latency, low-bandwidth and size-limited,
surface RF is surface-only, never interchangeable.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Iterable, Protocol, runtime_checkable

from .events import MarineEventBus, MarineEventKind
from .types import LinkState, MessagePriority, TransportKind

MARINE_MESH_VERSION = "ssd.marine.mesh/1.0"


class AdapterState(str, Enum):
    INITIALIZED = "INITIALIZED"
    STARTED = "STARTED"
    DEGRADED = "DEGRADED"
    STOPPED = "STOPPED"
    FAILED = "FAILED"


@dataclass(frozen=True)
class TransportCapabilities:
    kind: TransportKind
    surface_only: bool = False
    underwater_capable: bool = False
    supports_tls: bool = False
    supports_fragmentation: bool = False
    max_payload_bytes: int | None = None
    latency_s: float = 0.0
    bandwidth_bits_per_s: float | None = None
    packet_loss_prob: float = 0.0
    duplex: bool = True

    def __post_init__(self) -> None:
        if not math.isfinite(float(self.latency_s)) or self.latency_s < 0:
            raise ValueError("latency_s must be finite and >= 0")
        if not (0.0 <= self.packet_loss_prob <= 1.0):
            raise ValueError("packet_loss_prob must be in [0, 1]")
        if self.bandwidth_bits_per_s is not None and self.bandwidth_bits_per_s <= 0:
            raise ValueError("bandwidth_bits_per_s must be > 0 or None")
        if self.max_payload_bytes is not None and self.max_payload_bytes <= 0:
            raise ValueError("max_payload_bytes must be > 0 or None")


def default_capabilities() -> dict[TransportKind, TransportCapabilities]:
    """Inert capability defaults: all numeric limits UNKNOWN unless configured."""

    return {
        TransportKind.SURFACE_RF: TransportCapabilities(
            TransportKind.SURFACE_RF, surface_only=True, supports_tls=True,
            supports_fragmentation=True,
        ),
        TransportKind.TETHER_ETHERNET: TransportCapabilities(
            TransportKind.TETHER_ETHERNET, underwater_capable=True,
            supports_tls=True, supports_fragmentation=True, duplex=True,
        ),
        TransportKind.SERIAL: TransportCapabilities(
            TransportKind.SERIAL, underwater_capable=True, supports_fragmentation=False,
        ),
        TransportKind.ACOUSTIC_MODEM: TransportCapabilities(
            TransportKind.ACOUSTIC_MODEM, underwater_capable=True,
            supports_fragmentation=False,
        ),
        TransportKind.SURFACE_RELAY: TransportCapabilities(
            TransportKind.SURFACE_RELAY, surface_only=True, supports_fragmentation=True,
        ),
        TransportKind.STORE_AND_FORWARD: TransportCapabilities(
            TransportKind.STORE_AND_FORWARD, underwater_capable=True,
            supports_fragmentation=True,
        ),
    }


@dataclass(frozen=True)
class MarineFrame:
    version: str
    frame_id: str
    message_id: str
    src: str
    dst: str
    kind: str
    payload: dict[str, Any]
    priority: MessagePriority
    created_at_s: float
    ttl: int
    transport: TransportKind
    sequence: int
    checksum: str
    fragment_index: int = 0
    fragment_count: int = 1
    total_bytes: int | None = None
    integrity: str | None = None
    is_ack: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "priority", MessagePriority(self.priority))
        object.__setattr__(self, "transport", TransportKind(self.transport))

    @staticmethod
    def canonical_bytes(data: dict[str, Any]) -> bytes:
        return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")

    def body(self) -> dict[str, Any]:
        return {
            "version": self.version, "frame_id": self.frame_id,
            "message_id": self.message_id, "src": self.src, "dst": self.dst,
            "kind": self.kind, "payload": self.payload,
            "priority": self.priority.value, "created_at_s": self.created_at_s,
            "ttl": self.ttl, "transport": self.transport.value,
            "sequence": self.sequence, "fragment_index": self.fragment_index,
            "fragment_count": self.fragment_count, "total_bytes": self.total_bytes,
            "is_ack": self.is_ack,
        }

    def to_dict(self) -> dict[str, Any]:
        return {**self.body(), "checksum": self.checksum, "integrity": self.integrity}

    def to_json(self) -> str:
        return self.canonical_bytes(self.to_dict()).decode("utf-8")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MarineFrame":
        if not isinstance(data, dict):
            raise ValueError("frame must be a mapping")
        if data.get("version") != MARINE_MESH_VERSION:
            raise ValueError(f"unsupported MarineMesh version: {data.get('version')!r}")
        checksum = data.get("checksum")
        body = {k: v for k, v in data.items() if k not in ("checksum", "integrity")}
        expected = hashlib.sha256(cls.canonical_bytes(body)).hexdigest()
        if not isinstance(checksum, str) or not __import__("hmac").compare_digest(expected, checksum):
            raise ValueError("frame checksum mismatch")
        return cls(
            version=str(data["version"]),
            frame_id=str(data["frame_id"]),
            message_id=str(data["message_id"]),
            src=str(data["src"]),
            dst=str(data["dst"]),
            kind=str(data["kind"]),
            payload=dict(data.get("payload") or {}),
            priority=MessagePriority(data.get("priority", MessagePriority.NORMAL.value)),
            created_at_s=float(data.get("created_at_s", 0.0)),
            ttl=int(data.get("ttl", 8)),
            transport=TransportKind(data.get("transport", TransportKind.SURFACE_RF.value)),
            sequence=int(data.get("sequence", 0)),
            checksum=checksum,
            fragment_index=int(data.get("fragment_index", 0)),
            fragment_count=int(data.get("fragment_count", 1)),
            total_bytes=data.get("total_bytes"),
            integrity=data.get("integrity"),
            is_ack=bool(data.get("is_ack", False)),
        )

    @classmethod
    def from_json(cls, raw: str | bytes) -> "MarineFrame":
        return cls.from_dict(json.loads(raw))

    @classmethod
    def build(
        cls,
        *,
        message_id: str,
        src: str,
        dst: str,
        kind: str = "data",
        payload: dict[str, Any] | None = None,
        priority: MessagePriority = MessagePriority.NORMAL,
        created_at_s: float = 0.0,
        ttl: int = 8,
        transport: TransportKind = TransportKind.SURFACE_RF,
        sequence: int = 0,
        fragment_index: int = 0,
        fragment_count: int = 1,
        total_bytes: int | None = None,
        integrity: str | None = None,
        is_ack: bool = False,
        frame_id: str | None = None,
    ) -> "MarineFrame":
        body = {
            "version": MARINE_MESH_VERSION,
            "frame_id": frame_id or f"{message_id}:{fragment_index}:{fragment_count}",
            "message_id": message_id, "src": src, "dst": dst, "kind": kind,
            "payload": dict(payload or {}), "priority": priority.value,
            "created_at_s": float(created_at_s), "ttl": int(ttl),
            "transport": transport.value, "sequence": int(sequence),
            "fragment_index": int(fragment_index), "fragment_count": int(fragment_count),
            "total_bytes": total_bytes, "is_ack": is_ack,
        }
        checksum = hashlib.sha256(cls.canonical_bytes(body)).hexdigest()
        return cls(
            version=MARINE_MESH_VERSION, frame_id=body["frame_id"],
            message_id=message_id, src=src, dst=dst, kind=kind,
            payload=body["payload"], priority=priority, created_at_s=body["created_at_s"],
            ttl=ttl, transport=transport, sequence=sequence, checksum=checksum,
            fragment_index=fragment_index, fragment_count=fragment_count,
            total_bytes=total_bytes, integrity=integrity, is_ack=is_ack,
        )


@runtime_checkable
class TransportAdapter(Protocol):
    capabilities: TransportCapabilities
    state: AdapterState

    def start(self) -> None: ...
    def stop(self) -> None: ...
    def transmit(self, frame: MarineFrame, now_s: float) -> tuple[bool, str]: ...
    def health(self) -> dict[str, Any]: ...


class SimulatedTransportAdapter:
    """Deterministic in-process adapter for one transport medium."""

    def __init__(
        self,
        adapter_id: str,
        capabilities: TransportCapabilities,
        *,
        seed: int = 0,
        bus: MarineEventBus | None = None,
    ) -> None:
        self.adapter_id = adapter_id
        self.capabilities = capabilities
        self.state = AdapterState.INITIALIZED
        self._rng = __import__("random").Random(seed)
        self._bus = bus
        self._sent = 0
        self._lost = 0
        self._rx: list[MarineFrame] = []

    def start(self) -> None:
        self.state = AdapterState.STARTED

    def stop(self) -> None:
        self.state = AdapterState.STOPPED

    def degrade(self) -> None:
        self.state = AdapterState.DEGRADED

    def recover(self) -> None:
        self.state = AdapterState.STARTED

    def transmit(self, frame: MarineFrame, now_s: float) -> tuple[bool, str]:
        if self.state not in (AdapterState.STARTED, AdapterState.DEGRADED):
            return False, f"adapter {self.adapter_id} state={self.state.value}"
        self._sent += 1
        if self._rng.random() < self.capabilities.packet_loss_prob:
            self._lost += 1
            return False, "simulated packet loss"
        self._rx.append(frame)
        return True, "simulated transmit"

    def receive(self) -> tuple[MarineFrame, ...]:
        return tuple(self._rx)

    def drain(self) -> tuple[MarineFrame, ...]:
        frames = tuple(self._rx)
        self._rx.clear()
        return frames

    def health(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "adapter_id": self.adapter_id,
            "transport": self.capabilities.kind.value,
            "state": self.state.value,
            "sent": self._sent,
            "lost": self._lost,
            "capabilities": {
                "surface_only": self.capabilities.surface_only,
                "underwater_capable": self.capabilities.underwater_capable,
                "supports_tls": self.capabilities.supports_tls,
                "supports_fragmentation": self.capabilities.supports_fragmentation,
                "max_payload_bytes": self.capabilities.max_payload_bytes,
                "latency_s": self.capabilities.latency_s,
                "bandwidth_bits_per_s": self.capabilities.bandwidth_bits_per_s,
                "packet_loss_prob": self.capabilities.packet_loss_prob,
            },
        }


class LinkQualityTracker:
    """EWMA latency/loss/quality and per-link state tracking."""

    def __init__(self, *, alpha: float = 0.3) -> None:
        if not (0.0 < alpha <= 1.0):
            raise ValueError("alpha must be in (0, 1]")
        self.alpha = float(alpha)
        self._links: dict[tuple[str, str], LinkState] = {}
        self._latency: dict[tuple[str, str], float] = {}
        self._quality: dict[tuple[str, str], float] = {}

    @staticmethod
    def _key(a: str, b: str) -> tuple[str, str]:
        return (a, b) if a <= b else (b, a)

    def set_link(self, a: str, b: str, state: LinkState | str, quality: float | None = None) -> None:
        key = self._key(a, b)
        normalized = LinkState(state)
        self._links[key] = normalized
        if quality is not None:
            self._quality[key] = max(0.0, min(1.0, float(quality)))
        elif normalized in (LinkState.LOST, LinkState.PARTITIONED):
            self._quality[key] = 0.0
        elif normalized is LinkState.DEGRADED:
            self._quality[key] = min(self._quality.get(key, 0.5), 0.5)
        else:
            self._quality[key] = max(self._quality.get(key, 0.8), 0.8)

    def observe(self, a: str, b: str, *, latency_s: float, success: bool) -> None:
        key = self._key(a, b)
        previous_latency = self._latency.get(key, float(latency_s))
        self._latency[key] = self.alpha * float(latency_s) + (1.0 - self.alpha) * previous_latency
        previous_quality = self._quality.get(key, 1.0 if success else 0.0)
        self._quality[key] = self.alpha * (1.0 if success else 0.0) + (1.0 - self.alpha) * previous_quality

    def link_state(self, a: str, b: str) -> LinkState:
        return self._links.get(self._key(a, b), LinkState.UNKNOWN)

    def link_quality(self, a: str, b: str) -> float | None:
        return self._quality.get(self._key(a, b))

    def link_latency_s(self, a: str, b: str) -> float | None:
        return self._latency.get(self._key(a, b))

    def usable(self, a: str, b: str) -> bool:
        return self.link_state(a, b) in (LinkState.CONNECTED, LinkState.DEGRADED)

    def diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "links": {
                f"{a}--{b}": {
                    "state": state.value,
                    "quality": self._quality.get((a, b)),
                    "ewma_latency_s": self._latency.get((a, b)),
                }
                for (a, b), state in sorted(self._links.items())
            },
        }


class RouteDiscovery:
    """Dijkstra route discovery over usable links with link-quality cost."""

    def __init__(self, tracker: LinkQualityTracker, *, max_hops: int = 8) -> None:
        if max_hops < 1:
            raise ValueError("max_hops must be >= 1")
        self.tracker = tracker
        self.max_hops = max_hops
        self._nodes: set[str] = set()
        self._relays: set[str] = set()
        self._underwater: set[str] = set()

    def register_node(self, node_id: str, *, underwater: bool = False, relay: bool = False) -> None:
        self._nodes.add(node_id)
        if underwater:
            self._underwater.add(node_id)
        if relay:
            self._relays.add(node_id)
        for other in self._nodes:
            if other != node_id:
                self.tracker.set_link(node_id, other, LinkState.CONNECTED)

    def is_underwater(self, node_id: str) -> bool:
        return node_id in self._underwater

    def relays(self) -> tuple[str, ...]:
        return tuple(sorted(self._relays))

    def _cost(self, a: str, b: str) -> float | None:
        if not self.tracker.usable(a, b):
            return None
        quality = self.tracker.link_quality(a, b)
        latency = self.tracker.link_latency_s(a, b)
        if quality is not None and quality <= 0.0:
            return None
        base = 1.0 / max(0.05, quality or 0.5)
        if self.is_underwater(a) and self.is_underwater(b):
            # Underwater-to-underwater routes prefer relay-capable surface nodes
            # when available; cost is still finite for direct acoustic links.
            base += 0.25
        return base + float(latency or 0.0)

    def route(self, src: str, dst: str) -> tuple[str, ...] | None:
        if src == dst:
            return (src,)
        if src not in self._nodes or dst not in self._nodes:
            return None
        frontier: list[tuple[float, str, tuple[str, ...]]] = [(0.0, src, (src,))]
        best: dict[str, float] = {src: 0.0}
        while frontier:
            cost, node, path = heapq.heappop(frontier)
            if cost > best.get(node, math.inf):
                continue
            if node == dst:
                return path
            if len(path) - 1 >= self.max_hops:
                continue
            for other in sorted(self._nodes):
                if other in path:
                    continue
                edge = self._cost(node, other)
                if edge is None:
                    continue
                new_cost = cost + edge
                if new_cost < best.get(other, math.inf):
                    best[other] = new_cost
                    heapq.heappush(frontier, (new_cost, other, (*path, other)))
        return None

    def components(self) -> tuple[tuple[str, ...], ...]:
        seen: set[str] = set()
        result: list[tuple[str, ...]] = []
        for node in sorted(self._nodes):
            if node in seen:
                continue
            comp = {node}
            stack = [node]
            while stack:
                current = stack.pop()
                for other in self._nodes:
                    if other not in comp and self.tracker.usable(current, other):
                        comp.add(other)
                        stack.append(other)
            seen.update(comp)
            result.append(tuple(sorted(comp)))
        return tuple(result)


class Fragmenter:
    """Deterministic fragmentation when a transport supports it."""

    @staticmethod
    def fragment(frame: MarineFrame, max_bytes: int) -> tuple[MarineFrame, ...]:
        if max_bytes <= 0:
            raise ValueError("max_bytes must be > 0")
        raw = json.dumps(frame.payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        if len(raw) <= max_bytes:
            return (frame,)
        import base64

        chunks = [raw[i:i + max_bytes] for i in range(0, len(raw), max_bytes)]
        result: list[MarineFrame] = []
        for idx, chunk in enumerate(chunks):
            # Uniform byte-safe base64 chunks avoid malformed partial-JSON splits.
            payload = {"__marine_chunk_b64": base64.b64encode(chunk).decode("ascii")}
            result.append(
                MarineFrame.build(
                    message_id=frame.message_id, src=frame.src, dst=frame.dst,
                    kind=frame.kind, payload=payload, priority=frame.priority,
                    created_at_s=frame.created_at_s, ttl=frame.ttl,
                    transport=frame.transport, sequence=idx,
                    fragment_index=idx, fragment_count=len(chunks),
                    total_bytes=len(raw), integrity=frame.integrity,
                    frame_id=f"{frame.message_id}:{idx}:{len(chunks)}",
                )
            )
        return tuple(result)


class Reassembler:
    """Out-of-order fragment reassembly with duplicate rejection."""

    def __init__(self) -> None:
        self._parts: dict[str, dict[int, MarineFrame]] = {}
        self._expected: dict[str, int] = {}
        self._completed: set[str] = set()

    def add(self, frame: MarineFrame) -> MarineFrame | None:
        mid = frame.message_id
        if mid in self._completed:
            return None
        parts = self._parts.setdefault(mid, {})
        if frame.fragment_index in parts:
            return None  # duplicate fragment
        self._expected[mid] = frame.fragment_count
        if frame.fragment_count == 1:
            self._completed.add(mid)
            return frame
        if frame.fragment_index < 0 or frame.fragment_index >= frame.fragment_count:
            raise ValueError("fragment_index out of range")
        parts[frame.fragment_index] = frame
        if len(parts) != frame.fragment_count:
            return None
        import base64
        chunks: list[bytes] = []
        for idx in range(frame.fragment_count):
            payload = parts[idx].payload
            if "__marine_chunk_b64" not in payload:
                raise ValueError(f"fragment {idx} missing base64 chunk envelope")
            chunks.append(base64.b64decode(payload["__marine_chunk_b64"]))
        raw = b"".join(chunks)
        full = MarineFrame.build(
            message_id=mid, src=frame.src, dst=frame.dst, kind=frame.kind,
            payload=json.loads(raw.decode("utf-8")), priority=frame.priority,
            created_at_s=frame.created_at_s, ttl=frame.ttl,
            transport=frame.transport, integrity=frame.integrity,
            frame_id=f"{mid}:full",
        )
        self._completed.add(mid)
        self._parts.pop(mid, None)
        self._expected.pop(mid, None)
        return full

    def pending(self) -> dict[str, int]:
        return {mid: len(parts) for mid, parts in self._parts.items()}


class BandwidthScheduler:
    """Priority + bandwidth-aware frame scheduling (deterministic)."""

    def __init__(self) -> None:
        self._queue: list[tuple[int, float, str, MarineFrame]] = []
        self._seq = 0

    def enqueue(self, frame: MarineFrame, *, ready_at_s: float = 0.0) -> None:
        self._seq += 1
        heapq.heappush(
            self._queue,
            (frame.priority.rank, float(ready_at_s), f"{self._seq:08d}", frame),
        )

    def due(self, now_s: float) -> tuple[MarineFrame, ...]:
        ready: list[tuple[int, float, str, MarineFrame]] = []
        remaining: list[tuple[int, float, str, MarineFrame]] = []
        for entry in self._queue:
            if entry[1] <= now_s:
                ready.append(entry)
            else:
                remaining.append(entry)
        self._queue = remaining
        heapq.heapify(self._queue)
        ready.sort(key=lambda entry: (entry[0], entry[1], entry[2]))
        return tuple(entry[3] for entry in ready)

    @staticmethod
    def transmission_duration_s(frame: MarineFrame, capabilities: TransportCapabilities) -> float:
        size = len(frame.to_json().encode("utf-8"))
        if capabilities.bandwidth_bits_per_s is not None:
            return size * 8.0 / float(capabilities.bandwidth_bits_per_s)
        return 0.0

    def size(self) -> int:
        return len(self._queue)


class AckPolicy:
    """ACK/NACK generation and bounded retry scheduling."""

    def __init__(self, *, max_retries: int = 2, backoff_s: float = 0.5) -> None:
        if max_retries < 0 or backoff_s < 0:
            raise ValueError("max_retries and backoff_s must be >= 0")
        self.max_retries = max_retries
        self.backoff_s = backoff_s
        self._attempts: dict[str, int] = {}
        self._acked: set[str] = set()

    @staticmethod
    def make_ack(frame: MarineFrame, *, accepted: bool, at_s: float) -> MarineFrame:
        return MarineFrame.build(
            message_id=f"ack-{frame.message_id}",
            src=frame.dst, dst=frame.src, kind="ack",
            payload={"accepted": accepted, "ack_for": frame.frame_id},
            priority=MessagePriority.CRITICAL, created_at_s=at_s,
            transport=frame.transport, is_ack=True,
        )

    def should_retry(self, message_id: str) -> tuple[bool, float]:
        if message_id in self._acked:
            return False, 0.0
        count = self._attempts.get(message_id, 0)
        if count >= self.max_retries:
            return False, 0.0
        self._attempts[message_id] = count + 1
        return True, float(self.backoff_s) * (2 ** count)

    def mark_ack(self, message_id: str) -> None:
        self._acked.add(message_id)

    def diagnostics(self) -> dict[str, Any]:
        return {"simulated": True, "max_retries": self.max_retries,
                "acked": len(self._acked), "attempted": len(self._attempts)}


@dataclass
class MeshSendResult:
    message_id: str
    accepted: bool
    status: str  # QUEUED / DELIVERED / REJECTED / NO_ROUTE / FRAGMENTED / DUPLICATE
    reason: str = ""
    path: tuple[str, ...] = ()
    fragments: int = 1
    simulated: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "message_id": self.message_id, "accepted": self.accepted,
            "status": self.status, "reason": self.reason,
            "path": list(self.path), "fragments": self.fragments,
            "simulated": self.simulated,
        }


class MarineMeshNode:
    """Integrated MarineMesh node composing all transport-independent services."""

    def __init__(
        self,
        node_id: str,
        *,
        underwater: bool = False,
        surface_relay: bool = False,
        capabilities: dict[TransportKind, TransportCapabilities] | None = None,
        bus: MarineEventBus | None = None,
        ack_policy: AckPolicy | None = None,
        seed: int = 0,
    ) -> None:
        self.node_id = node_id
        self.underwater = underwater
        self.surface_relay = surface_relay
        self.capabilities = dict(capabilities or default_capabilities())
        self.bus = bus
        self.links = LinkQualityTracker()
        self.router = RouteDiscovery(self.links, max_hops=8)
        self.scheduler = BandwidthScheduler()
        self.fragmenter = Fragmenter()
        self.reassembler = Reassembler()
        self.ack_policy = ack_policy or AckPolicy()
        self.adapters: dict[TransportKind, SimulatedTransportAdapter] = {}
        self._seq = 0
        self._rng = __import__("random").Random(seed)
        self._seen_messages: set[str] = set()
        self._inbox: list[MarineFrame] = []
        self._delivered: list[MarineFrame] = []
        self._rejected: list[tuple[str, str]] = []
        self.router.register_node(node_id, underwater=underwater, relay=surface_relay)

    def next_message_id(self) -> str:
        self._seq += 1
        return f"mm-{self.node_id}-{self._seq:06d}"

    def add_adapter(self, kind: TransportKind, *, adapter_id: str | None = None) -> SimulatedTransportAdapter:
        adapter = SimulatedTransportAdapter(
            adapter_id or f"{self.node_id}.{kind.value}",
            self.capabilities[kind], seed=self._seq + 1, bus=self.bus,
        )
        self.adapters[kind] = adapter
        return adapter

    def start(self) -> None:
        for adapter in self.adapters.values():
            adapter.start()

    def stop(self) -> None:
        for adapter in self.adapters.values():
            adapter.stop()

    def register_peer(self, node_id: str, *, underwater: bool = False, relay: bool = False) -> None:
        self.router.register_node(node_id, underwater=underwater, relay=relay)

    def set_link(self, peer: str, state: LinkState | str, quality: float | None = None) -> None:
        self.links.set_link(self.node_id, peer, state, quality)

    def recover_all(self) -> int:
        before = self.links.diagnostics()["links"]
        for key in list(before):
            a, b = key.split("--")
            self.links.set_link(a, b, LinkState.CONNECTED)
        return sum(1 for info in before.values()
                   if info["state"] in (LinkState.LOST.value, LinkState.PARTITIONED.value, LinkState.DEGRADED.value))

    def _constraint_error(self, dst: str, transport: TransportKind, payload: dict[str, Any]) -> str:
        if str(payload.get("position_source", "")).upper() == "UNDERWATER_GNSS":
            return "underwater GNSS is never an available positioning method"
        caps = self.capabilities.get(transport)
        if caps is None:
            return f"unknown transport {transport.value}"
        if transport in (TransportKind.SURFACE_RF, TransportKind.SURFACE_RELAY):
            if self.underwater or self.router.is_underwater(dst):
                return f"{transport.value} is surface-only"
        if caps.surface_only and (self.underwater or self.router.is_underwater(dst)):
            return f"{transport.value} is surface-only"
        if self.underwater and not caps.underwater_capable and not caps.surface_only:
            return f"{transport.value} cannot originate from an underwater node"
        return ""

    def send(
        self,
        dst: str,
        payload: dict[str, Any],
        *,
        kind: str = "data",
        priority: MessagePriority = MessagePriority.NORMAL,
        transport: TransportKind | None = None,
        message_id: str | None = None,
        now_s: float = 0.0,
        integrity: str | None = None,
    ) -> MeshSendResult:
        mid = message_id or self.next_message_id()
        if mid in self._seen_messages:
            return MeshSendResult(mid, False, "DUPLICATE", "duplicate message_id")
        chosen = transport or (
            TransportKind.ACOUSTIC_MODEM if (self.underwater or self.router.is_underwater(dst))
            else TransportKind.SURFACE_RF
        )
        reason = self._constraint_error(dst, chosen, payload)
        if reason:
            self._rejected.append((mid, reason))
            self._emit(MarineEventKind.SECURITY_REJECTED, mid, reason)
            return MeshSendResult(mid, False, "REJECTED", reason)
        caps = self.capabilities[chosen]
        path = self.router.route(self.node_id, dst)
        if path is None:
            if priority in (MessagePriority.CRITICAL, MessagePriority.HIGH, MessagePriority.NORMAL):
                base = MarineFrame.build(
                    message_id=mid, src=self.node_id, dst=dst, kind=kind,
                    payload=payload, priority=priority, created_at_s=now_s,
                    transport=chosen, integrity=integrity,
                )
                self._store_frame(base, path=(), now_s=now_s)
                return MeshSendResult(mid, True, "QUEUED", "partitioned; store-and-forward", fragments=1)
            self._rejected.append((mid, "no route"))
            return MeshSendResult(mid, False, "NO_ROUTE", "no usable simulated path", path=())
        frame = MarineFrame.build(
            message_id=mid, src=self.node_id, dst=dst, kind=kind,
            payload=payload, priority=priority, created_at_s=now_s,
            transport=chosen, integrity=integrity,
        )
        if (
            caps.max_payload_bytes is not None
            and len(frame.to_json().encode("utf-8")) > caps.max_payload_bytes
        ):
            if not caps.supports_fragmentation:
                reason = "payload exceeds transport limit; fragmentation unsupported"
                self._rejected.append((mid, reason))
                return MeshSendResult(mid, False, "REJECTED", reason)
            fragments = self.fragmenter.fragment(frame, caps.max_payload_bytes)
            for frag in fragments:
                self._store_frame(frag, path=path, now_s=now_s)
            self._seen_messages.add(mid)
            return MeshSendResult(mid, True, "FRAGMENTED",
                                  f"{len(fragments)} fragments queued", path=path,
                                  fragments=len(fragments))
        duration = self.scheduler.transmission_duration_s(frame, caps)
        ready_at = now_s + max(float(caps.latency_s), duration)
        self.scheduler.enqueue(frame, ready_at_s=ready_at)
        self._seen_messages.add(mid)
        self.links.observe(self.node_id, path[1] if len(path) > 1 else dst,
                           latency_s=float(caps.latency_s), success=True)
        return MeshSendResult(mid, True, "QUEUED" if ready_at > now_s else "DELIVERED",
                              "scheduled for delivery", path=path)

    def _store_frame(self, frame: MarineFrame, *, path: tuple[str, ...], now_s: float) -> None:
        self._pending: list[tuple[MarineFrame, tuple[str, ...]]] = getattr(self, "_pending", [])
        self._pending.append((frame, path))

    def _emit(self, kind: MarineEventKind, message_id: str, detail: str) -> None:
        if self.bus is not None:
            self.bus.emit(kind, detail=detail, payload={"message_id": message_id})

    def drain(self, now_s: float, *, adapter_kind: TransportKind | None = None) -> tuple[MarineFrame, ...]:
        """Deliver due scheduled/queued frames, honoring loss and adapter state."""

        delivered: list[MarineFrame] = []
        for frame in self.scheduler.due(now_s):
            result = self._deliver_frame(frame, now_s, adapter_kind=adapter_kind)
            if result is not None:
                delivered.append(result)
        pending = getattr(self, "_pending", [])
        still: list[tuple[MarineFrame, tuple[str, ...]]] = []
        for frame, old_path in pending:
            path = self.router.route(self.node_id, frame.dst)
            if path is None:
                still.append((frame, old_path))
                continue
            result = self._deliver_frame(frame, now_s, path=path, adapter_kind=adapter_kind)
            if result is not None:
                delivered.append(result)
        self._pending = still
        return tuple(delivered)

    def _deliver_frame(
        self,
        frame: MarineFrame,
        now_s: float,
        *,
        path: tuple[str, ...] = (),
        adapter_kind: TransportKind | None = None,
    ) -> MarineFrame | None:
        caps = self.capabilities.get(adapter_kind or frame.transport)
        adapter = self.adapters.get(adapter_kind or frame.transport)
        if adapter is not None:
            ok, reason = adapter.transmit(frame, now_s)
            if not ok:
                self._rejected.append((frame.message_id, reason))
                self._emit(MarineEventKind.MESSAGE_DROPPED, frame.message_id, reason)
                return None
        if caps is not None and self._rng.random() < caps.packet_loss_prob:
            reason = "simulated packet loss"
            self._rejected.append((frame.message_id, reason))
            self._emit(MarineEventKind.MESSAGE_DROPPED, frame.message_id, reason)
            return None
        if not path:
            path = self.router.route(self.node_id, frame.dst) or (self.node_id, frame.dst)
        try:
            decoded = MarineFrame.from_dict(frame.to_dict())
        except ValueError as exc:
            self._rejected.append((frame.message_id, str(exc)))
            return None
        completed = self.reassembler.add(decoded)
        if completed is None:
            return None
        self._delivered.append(completed)
        self._inbox.append(completed)
        self._emit(MarineEventKind.MESSAGE_DELIVERED, completed.message_id,
                   f"path={'->'.join(path)}")
        return completed

    def receive(self) -> tuple[MarineFrame, ...]:
        frames = tuple(self._inbox)
        self._inbox.clear()
        return frames

    def diagnostics(self) -> dict[str, Any]:
        return {
            "simulated": True,
            "node_id": self.node_id,
            "underwater": self.underwater,
            "surface_relay": self.surface_relay,
            "protocol_version": MARINE_MESH_VERSION,
            "links": self.links.diagnostics(),
            "components": [list(c) for c in self.router.components()],
            "adapters": {k.value: a.health() for k, a in sorted(self.adapters.items())},
            "scheduler_depth": self.scheduler.size(),
            "pending_store_forward": len(getattr(self, "_pending", [])),
            "reassembly_pending": self.reassembler.pending(),
            "ack_policy": self.ack_policy.diagnostics(),
            "delivered": len(self._delivered),
            "rejected": len(self._rejected),
        }


__all__ = [
    "MARINE_MESH_VERSION",
    "AckPolicy",
    "AdapterState",
    "BandwidthScheduler",
    "Fragmenter",
    "LinkQualityTracker",
    "MarineFrame",
    "MarineMeshNode",
    "MeshSendResult",
    "Reassembler",
    "RouteDiscovery",
    "SimulatedTransportAdapter",
    "TransportAdapter",
    "TransportCapabilities",
    "default_capabilities",
]
