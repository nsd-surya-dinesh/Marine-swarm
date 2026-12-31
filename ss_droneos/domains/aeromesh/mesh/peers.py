"""Simulated peer registry for the AeroMesh MESH plugin.

Every peer registered here is an in-process simulation object.  No radio,
socket, network device or real vehicle is contacted and no real radio link is
established.  Peer ids are normalised to strings so string and integer ids from
different callers cannot accidentally create duplicate nodes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from drone_os.core.models import Vec3


def normalize_peer_id(value: str | int) -> str:
    """Return a canonical string id for ``str``/``int`` input.

    ``bool`` is rejected explicitly (it is an ``int`` subclass in Python but is
    not a meaningful mesh identity).  Blank strings are rejected so whitespace
    cannot create phantom peers.
    """

    if isinstance(value, bool):
        raise TypeError("bool is not a valid mesh peer id")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        normalized = value.strip()
        if not normalized:
            raise ValueError("mesh peer id must be a non-empty string")
        return normalized
    raise TypeError(f"mesh peer id must be str or int, got {type(value).__name__}")


def _as_vec3(position: Vec3 | tuple[float, float, float]) -> Vec3:
    if isinstance(position, Vec3):
        return position
    if isinstance(position, (tuple, list)) and len(position) == 3:
        return Vec3(float(position[0]), float(position[1]), float(position[2]))
    raise TypeError("position must be a Vec3 or a 3-tuple of floats")


@dataclass(frozen=True, slots=True)
class SimPeer:
    """One simulated mesh peer with an ENU position in metres."""

    peer_id: str
    position: Vec3
    role: str = "SIMULATED"
    simulated: bool = True


class PeerRegistry:
    """Registry of simulated peers keyed by normalised string id.

    Re-registering an existing id updates its position/role rather than
    creating a duplicate.  Ordering is deterministic (sorted ids) so callers
    can build reproducible topology snapshots.
    """

    def __init__(self) -> None:
        self._peers: dict[str, SimPeer] = {}

    def register(
        self,
        peer_id: str | int,
        position: Vec3 | tuple[float, float, float],
        *,
        role: str = "SIMULATED",
    ) -> str:
        """Register (or update) a simulated peer and return its normalised id."""

        key = normalize_peer_id(peer_id)
        self._peers[key] = SimPeer(peer_id=key, position=_as_vec3(position), role=role)
        return key

    def register_many(
        self, peers: Mapping[str | int, Vec3 | tuple[float, float, float]]
    ) -> tuple[str, ...]:
        """Register several peers and return their sorted normalised ids."""

        for peer_id, position in peers.items():
            self.register(peer_id, position)
        return self.ids()

    def unregister(self, peer_id: str | int) -> bool:
        """Remove a peer; return True when something was removed."""

        return self._peers.pop(normalize_peer_id(peer_id), None) is not None

    def get(self, peer_id: str | int) -> SimPeer | None:
        return self._peers.get(normalize_peer_id(peer_id))

    def ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._peers))

    def positions(self) -> dict[str, Vec3]:
        return {key: peer.position for key, peer in sorted(self._peers.items())}

    def peers(self) -> tuple[SimPeer, ...]:
        return tuple(self._peers[key] for key in self.ids())

    def clear(self) -> None:
        self._peers.clear()

    def __contains__(self, peer_id: object) -> bool:
        if not isinstance(peer_id, (str, int)) or isinstance(peer_id, bool):
            return False
        return normalize_peer_id(peer_id) in self._peers

    def __len__(self) -> int:
        return len(self._peers)

    def summary(self) -> dict[str, object]:
        return {
            "simulated": True,
            "peer_count": len(self._peers),
            "peer_ids": self.ids(),
        }


__all__ = ["PeerRegistry", "SimPeer", "normalize_peer_id"]
