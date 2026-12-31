"""Consensus-Based Bundle Algorithm (CBBA) style task allocation.

Scope
-----
This module is a *planning-only* component.  It converts a fleet snapshot and a
set of points of interest into **proposals**; it never talks to an autopilot, a
HAL backend, the mission controller, or the safety kernel.  A caller (outside
this module) is responsible for validating and executing any proposal.

Mathematical model
------------------
Let ``i`` index agents (UAVs) and ``j`` index tasks (PoIs).  An agent owns an
ordered bundle ``B_i = (j_1, ..., j_k)``.  For a prefix ``(j_1, ..., j_m)`` the
engine computes, using the existing shared :class:`~drone_os.core.models.BatteryModel`

    travel_time(i, m) = sum_{r=1..m} d(p_{r-1}, p_{j_r}) / v_i + m * t_obs
    energy(i, m)      = sum_{r=1..m} E_fly(d(p_{r-1}, p_{j_r}), v_i)
                        + m * P_hover * t_obs / 3600
                        + E_return(p_{j_m}, home_i, v_i)

with ``p_0 = position_i``.  ``d`` is a 3-D ENU distance, ``v_i`` the cruise
speed, and ``t_obs`` the observation dwell time.  For a single-task bundle this
is exactly :meth:`TaskAllocator.estimate_mission_energy` (delegated to directly
by :meth:`CBBAEngine.estimate_mission_energy`); longer bundles extend the same
model over a path without redefining it.

The reserve is ``R_i = max(reserve_fraction_i, engine_floor) * capacity_i``.
A bundle prefix is *feasible* iff ``remaining_i - energy(i, m) >= R_i`` and
``remaining_i > R_i``.  The marginal cost of appending task ``j`` is
``ΔE = energy(i, m+1) - energy(i, m)`` and the marginal bid is

    bid(i, j | B_i) = priority_j * urgency_j
                      / (1 + eta_ij / T_travel)
                      / (1 + ΔE / E_scale)
                      * headroom_i

where ``urgency_j = 1.5`` for urgent tasks (else 1.0), ``eta_ij`` is the ETA to
reach ``j`` along the bundle, ``T_travel`` and ``E_scale`` are smoothing
constants, and

    headroom_i = clamp((remaining_i - energy - R_i)
                       / max(remaining_i - R_i, eps), 0, 1)

is 1 when no reserve is consumed and 0 at the reserve boundary.  Infeasible
prefixes get bid 0 and are never bundled.

Algorithm
---------
1. Seed bundles from any supplied ``current`` assignments, after validating
   feasibility.  Infeasible seeds are reported as unassigned.
2. Repeat for at most ``max_rounds``:
   * *Bundle construction*: each agent greedily appends the highest-bidding
     task not already in its bundle (ties broken by ``task_id``), subject to
     ``max_bundle_size``.  A full bundle may swap out its weakest task only if
     the challenger scores strictly higher; an inherited (``current``) task is
     additionally protected unless the challenger is urgent and beats it by
     ``preemption_priority_gap``.  This is the dynamic urgent-insertion path.
   * *Consensus*: for every task, the agent with the highest claim wins (ties
     broken by ``uav_id``).  Losers drop the task and are locked out of
     re-bidding it during this allocation call, guaranteeing termination.
   * Stop when bundles are unchanged between rounds.
3. Emit one :class:`TaskProposal` per winning (agent, task) pair, record
   reassignments where a ``current`` task changed owner or was displaced, and
   list tasks with no winner as unassigned.

Assumptions
-----------
* Inputs are *protocol-shaped*: any object exposing the attributes used by
  :class:`AgentState.from_uav` / :class:`TaskInfo.from_task` is accepted, so the
  engine is testable without a live :class:`~drone_os.core.fleet_state.FleetState`.
* All positions are local ENU metres; no geodetic conversion happens here.
* Conflict resolution is centralised (the consensus step sees all bids).  This
  is equivalent to running the CBBA consensus rounds to convergence over a
  fully connected mesh; it does not model message loss or latency.
* Determinism: agents, tasks and all tie-breaks are sorted by id, so permuting
  input order yields byte-identical proposals.
* One task is assigned to at most one agent.  With the default
  ``max_bundle_size=1`` one agent also owns at most one task, matching the
  existing :class:`~drone_os.swarm.task_allocator.AllocationResult` shape.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from ..config import SafetyConfig
from ..core.models import BatteryModel, BatteryState, PoI, UAVState, Vec3
from .task_allocator import AllocationResult, Assignment, TaskAllocator

__all__ = [
    "AgentSpec",
    "AgentState",
    "TaskInfo",
    "TaskBundle",
    "TaskProposal",
    "AllocationProposal",
    "CBBAEngine",
    "proposals_to_allocation_result",
]

_URGENCY_MULTIPLIER = 1.5
_EPS = 1e-9


# ---------------------------------------------------------------------------
# Geometry / energy adapters
# ---------------------------------------------------------------------------


def _as_vec3(value: Any) -> Vec3:
    """Coerce a Vec3-like value (Vec3, tuple/list, or x/y/z object) to Vec3."""
    if isinstance(value, Vec3):
        return value
    if value is None:
        return Vec3()
    if isinstance(value, (tuple, list)):
        coords = [float(v) for v in value[:3]]
        return Vec3(*(coords + [0.0] * (3 - len(coords))))
    return Vec3(
        float(getattr(value, "x", 0.0)),
        float(getattr(value, "y", 0.0)),
        float(getattr(value, "z", 0.0)),
    )


@dataclass(frozen=True)
class AgentSpec:
    """Minimal static UAV data required by the energy model."""

    cruise_speed_mps: float = 12.0
    reserve_fraction: float = 0.25
    capacity_wh: float = 300.0
    hover_power_w: float = 350.0
    cruise_power_w: float = 480.0
    role: str = "scout"

    @property
    def battery_model(self) -> BatteryModel:
        return BatteryModel(
            capacity_wh=self.capacity_wh,
            hover_power_w=self.hover_power_w,
            cruise_power_w=self.cruise_power_w,
            reserve_fraction=self.reserve_fraction,
            cruise_speed_mps=self.cruise_speed_mps,
        )


@dataclass(frozen=True)
class AgentState:
    """Typed, protocol-agnostic view of one UAV used by the CBBA engine.

    ``from_uav`` accepts a real :class:`~drone_os.core.models.UAVState` as well
    as any light-weight test double exposing the same attributes.
    """

    uav_id: str
    spec: AgentSpec
    position: Vec3
    home: Vec3
    battery: BatteryState
    battery_model: BatteryModel
    available: bool = True

    @classmethod
    def from_uav(cls, uav: Any) -> "AgentState":
        uid = str(getattr(uav, "uav_id", getattr(uav, "id", "unknown")))
        spec = getattr(uav, "spec", None)
        raw_battery = getattr(uav, "battery", None)
        if raw_battery is None:
            raise ValueError(f"UAV {uid} has no battery state")

        capacity_wh = float(
            getattr(spec, "capacity_wh", getattr(raw_battery, "capacity_wh", 300.0))
        )
        reserve_fraction = float(getattr(spec, "reserve_fraction", 0.25))
        cruise_speed_mps = float(getattr(spec, "cruise_speed_mps", 12.0))
        hover_power_w = float(getattr(spec, "hover_power_w", 350.0))
        cruise_power_w = float(getattr(spec, "cruise_power_w", 480.0))
        role_raw = getattr(getattr(spec, "role", "scout"), "value", None) or getattr(
            spec, "role", "scout"
        )

        if isinstance(raw_battery, BatteryState):
            battery = raw_battery
        else:
            battery = BatteryState(
                capacity_wh=capacity_wh,
                remaining_wh=float(getattr(raw_battery, "remaining_wh", 0.0)),
                nominal_voltage_v=float(
                    getattr(raw_battery, "nominal_voltage_v", 22.2)
                ),
            )

        battery_model = getattr(uav, "battery_model", None)
        if battery_model is None:
            battery_model = getattr(spec, "battery_model", None)
        if battery_model is None:
            battery_model = BatteryModel(
                capacity_wh=battery.capacity_wh,
                hover_power_w=hover_power_w,
                cruise_power_w=cruise_power_w,
                reserve_fraction=reserve_fraction,
                cruise_speed_mps=cruise_speed_mps,
            )

        mode = getattr(uav, "mode", None)
        mode_value = getattr(mode, "value", None) if mode is not None else None
        mode_str = str(mode_value if mode_value is not None else (mode or ""))
        charging = bool(getattr(uav, "charging", False)) or mode_str == "charging"
        available = mode_str not in {"fault", "charging"} and not charging

        return cls(
            uav_id=uid,
            spec=AgentSpec(
                cruise_speed_mps=cruise_speed_mps,
                reserve_fraction=reserve_fraction,
                capacity_wh=battery.capacity_wh,
                hover_power_w=hover_power_w,
                cruise_power_w=cruise_power_w,
                role=str(role_raw),
            ),
            position=_as_vec3(getattr(uav, "position", None)),
            home=_as_vec3(getattr(uav, "home", None)),
            battery=battery,
            battery_model=battery_model,
            available=available,
        )

    def reserve_wh(self, floor_fraction: float) -> float:
        """Stricter of the airframe reserve and the engine-wide floor."""
        return self.battery.reserve_wh(max(self.spec.reserve_fraction, floor_fraction))


@dataclass(frozen=True)
class TaskInfo:
    """Typed view of a PoI-like task with an ENU position."""

    task_id: str
    position: Vec3
    priority: int = 5
    urgent: bool = False

    @classmethod
    def from_task(
        cls,
        task: Any,
        position: Any,
        urgent_ids: frozenset[str] = frozenset(),
    ) -> "TaskInfo":
        task_id = str(getattr(task, "id", getattr(task, "poi_id", None)))
        if task_id == "None":
            raise ValueError("task-like object has no id or poi_id")
        if position is None:
            raise ValueError(f"task {task_id} has no ENU position")
        return cls(
            task_id=task_id,
            position=_as_vec3(position),
            priority=int(getattr(task, "priority", 5)),
            urgent=bool(getattr(task, "urgent", False)) or task_id in urgent_ids,
        )


# ---------------------------------------------------------------------------
# Proposal data structures
# ---------------------------------------------------------------------------


@dataclass
class TaskBundle:
    """Ordered task bundle owned by one agent during/after consensus."""

    agent_id: str
    task_ids: list[str] = field(default_factory=list)
    score: float = 0.0
    eta_s: float = 0.0
    energy_wh: float = 0.0
    seeded: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent_id": self.agent_id,
            "task_ids": list(self.task_ids),
            "score": round(self.score, 6),
            "eta_s": round(self.eta_s, 3),
            "energy_wh": round(self.energy_wh, 3),
        }


@dataclass(frozen=True)
class TaskProposal:
    """A single proposed (agent, task) assignment.  Contains no commands."""

    uav_id: str
    task_id: str
    score: float
    eta_s: float
    mission_energy_wh: float
    rank: int = 0
    feasible: bool = True
    reassigned_from: str | None = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "uav_id": self.uav_id,
            "task_id": self.task_id,
            "score": round(self.score, 6),
            "eta_s": round(self.eta_s, 3),
            "mission_energy_wh": round(self.mission_energy_wh, 3),
            "rank": self.rank,
            "feasible": self.feasible,
            "reassigned_from": self.reassigned_from,
            "reason": self.reason,
        }


@dataclass
class AllocationProposal:
    """Complete read-only result of one CBBA allocation round."""

    proposals: tuple[TaskProposal, ...] = ()
    bundles: dict[str, TaskBundle] = field(default_factory=dict)
    unassigned: dict[str, str] = field(default_factory=dict)
    reassignments: tuple[tuple[str, str, str | None], ...] = ()
    rounds: int = 0

    def by_uav(self) -> dict[str, TaskProposal]:
        """Primary (rank 0) proposal per UAV, keyed by UAV id."""
        primary: dict[str, TaskProposal] = {}
        for proposal in self.proposals:
            current = primary.get(proposal.uav_id)
            if current is None or proposal.rank < current.rank:
                primary[proposal.uav_id] = proposal
        return dict(sorted(primary.items()))

    def to_dict(self) -> dict[str, Any]:
        return {
            "proposals": [p.to_dict() for p in self.proposals],
            "bundles": {k: v.to_dict() for k, v in sorted(self.bundles.items())},
            "unassigned": dict(sorted(self.unassigned.items())),
            "reassignments": [list(r) for r in self.reassignments],
            "rounds": self.rounds,
        }


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


class CBBAEngine:
    """Deterministic, consensus-style task allocation over protocol inputs."""

    def __init__(
        self,
        *,
        reserve_fraction: float | None = None,
        observation_time_s: float = 10.0,
        travel_time_scale_s: float = 120.0,
        energy_cost_scale_wh: float = 60.0,
        max_bundle_size: int = 1,
        preemption_priority_gap: int = 1,
        max_rounds: int = 25,
    ) -> None:
        if max_bundle_size < 1:
            raise ValueError("max_bundle_size must be >= 1")
        if max_rounds < 1:
            raise ValueError("max_rounds must be >= 1")
        self.reserve_fraction = reserve_fraction
        self.observation_time_s = float(observation_time_s)
        self.travel_time_scale_s = float(travel_time_scale_s)
        self.energy_cost_scale_wh = float(energy_cost_scale_wh)
        self.max_bundle_size = int(max_bundle_size)
        self.preemption_priority_gap = int(preemption_priority_gap)
        self.max_rounds = int(max_rounds)

        # Reuse the existing allocator/energy model instead of reimplementing it.
        self._planner = TaskAllocator(
            SafetyConfig(
                battery_reserve_fraction=(
                    0.25 if reserve_fraction is None else float(reserve_fraction)
                )
            ),
            observation_time_s=self.observation_time_s,
        )

    @property
    def _reserve_floor(self) -> float:
        return 0.0 if self.reserve_fraction is None else float(self.reserve_fraction)

    # -- public energy helper ---------------------------------------------

    def estimate_mission_energy(self, agent: AgentState, task_position: Vec3) -> float:
        """Single-task go/observe/return energy, via :class:`TaskAllocator`."""
        return self._planner.estimate_mission_energy(agent, task_position)

    # -- input normalisation ----------------------------------------------

    @staticmethod
    def _normalize_tasks(
        tasks: Sequence[Any] | Mapping[str, Any],
        task_positions: Mapping[str, Any] | None,
        urgent_ids: frozenset[str],
    ) -> list[TaskInfo]:
        if isinstance(tasks, Mapping):
            items = list(tasks.items())
        else:
            items = [
                (str(getattr(t, "id", getattr(t, "poi_id", None))), t) for t in tasks
            ]
        positions = dict(task_positions or {})
        infos: list[TaskInfo] = []
        for key, task in items:
            tid = str(key)
            position = positions.get(tid)
            if position is None:
                position = getattr(task, "position", None)
            if isinstance(task, PoI) and position is None:
                raise ValueError(
                    f"PoI {tid} needs an ENU position (pass task_positions)"
                )
            infos.append(TaskInfo.from_task(task, position, urgent_ids))
        return sorted(infos, key=lambda t: t.task_id)

    # -- internal scoring --------------------------------------------------

    def _path_metrics(
        self,
        agent: AgentState,
        task_ids: Sequence[str],
        positions: Mapping[str, Vec3],
    ) -> tuple[float, float]:
        """Cumulative (travel_s, energy_wh) for executing a bundle prefix."""
        travel_s = 0.0
        energy_wh = 0.0
        previous = agent.position
        speed = max(1.0, agent.spec.cruise_speed_mps)
        model = agent.battery_model
        for tid in task_ids:
            position = positions[tid]
            distance = previous.distance_to(position)
            travel_s += distance / speed + self.observation_time_s
            energy_wh += model.energy_for_distance_wh(distance, speed)
            energy_wh += model.power_w(0.0) * self.observation_time_s / 3600.0
            previous = position
        if task_ids:
            energy_wh += model.estimate_return_wh(previous, agent.home, speed)
        return travel_s, energy_wh

    def _feasible(self, agent: AgentState, energy_wh: float) -> bool:
        reserve = agent.reserve_wh(self._reserve_floor)
        remaining = agent.battery.remaining_wh
        return remaining > reserve and remaining - energy_wh >= reserve

    def _score_parts(
        self,
        agent: AgentState,
        prefix: Sequence[str],
        tasks: Mapping[str, TaskInfo],
        positions: Mapping[str, Vec3],
    ) -> tuple[float, float, float]:
        """Return (bid, eta_s, energy_wh) for appending prefix[-1]."""
        if not prefix:
            return 0.0, 0.0, 0.0
        travel_s, energy_wh = self._path_metrics(agent, prefix, positions)
        _, prev_energy = self._path_metrics(agent, prefix[:-1], positions)
        marginal_energy = max(0.0, energy_wh - prev_energy)
        if not self._feasible(agent, energy_wh):
            return 0.0, travel_s, energy_wh

        remaining = agent.battery.remaining_wh
        reserve = agent.reserve_wh(self._reserve_floor)
        headroom = min(
            1.0,
            max(
                0.0,
                (remaining - energy_wh - reserve) / max(remaining - reserve, _EPS),
            ),
        )
        task = tasks[prefix[-1]]
        urgency = _URGENCY_MULTIPLIER if task.urgent else 1.0
        bid = (
            task.priority
            * urgency
            / (1.0 + travel_s / self.travel_time_scale_s)
            / (1.0 + marginal_energy / self.energy_cost_scale_wh)
            * headroom
        )
        return bid, travel_s, energy_wh

    def _bundle_scores(
        self,
        agent: AgentState,
        bundle: TaskBundle,
        tasks: Mapping[str, TaskInfo],
        positions: Mapping[str, Vec3],
    ) -> dict[str, float]:
        scores: dict[str, float] = {}
        for index, tid in enumerate(bundle.task_ids):
            bid, _, _ = self._score_parts(
                agent, bundle.task_ids[: index + 1], tasks, positions
            )
            scores[tid] = bid
        return scores

    def _candidate(
        self,
        agent: AgentState,
        bundle: TaskBundle,
        task: TaskInfo,
        tasks: Mapping[str, TaskInfo],
        positions: Mapping[str, Vec3],
    ) -> tuple[float, float, float]:
        prefix = [*bundle.task_ids, task.task_id]
        bid, eta_s, energy_wh = self._score_parts(agent, prefix, tasks, positions)
        return bid, eta_s, energy_wh

    # -- main entry point --------------------------------------------------

    def allocate(
        self,
        uavs: Sequence[Any],
        tasks: Sequence[Any] | Mapping[str, Any],
        *,
        task_positions: Mapping[str, Any] | None = None,
        current: Mapping[str, str] | None = None,
        urgent_task_ids: Sequence[str] | frozenset[str] = (),
    ) -> AllocationProposal:
        """Run CBBA and return an :class:`AllocationProposal` (never commands)."""
        agents = sorted(
            (AgentState.from_uav(u) for u in uavs), key=lambda a: a.uav_id
        )
        agents_by_id = {a.uav_id: a for a in agents}
        task_infos = self._normalize_tasks(
            tasks, task_positions, frozenset(str(t) for t in urgent_task_ids)
        )
        tasks_by_id = {t.task_id: t for t in task_infos}
        positions = {t.task_id: t.position for t in task_infos}

        bundles = {a.uav_id: TaskBundle(agent_id=a.uav_id) for a in agents}
        unassigned: dict[str, str] = {}
        previous = dict(current or {})
        displaced_by: dict[tuple[str, str], str] = {}
        lockout: set[tuple[str, str]] = set()

        if not agents or not any(a.available for a in agents):
            reason = "no available UAV"
            for tid in sorted(tasks_by_id):
                unassigned[tid] = reason
            return AllocationProposal(unassigned=unassigned, rounds=0)

        # Seed valid current assignments.
        for uav_id, tid in sorted(previous.items()):
            if tid not in tasks_by_id:
                continue
            agent = agents_by_id.get(uav_id)
            if agent is None or not agent.available:
                unassigned.setdefault(tid, "assigned UAV unavailable")
                continue
            _, energy_wh = self._path_metrics(agent, [tid], positions)
            if not self._feasible(agent, energy_wh):
                unassigned.setdefault(
                    tid, "insufficient energy for mission with battery reserve"
                )
                continue
            bundle = bundles[uav_id]
            bundle.task_ids.append(tid)
            bundle.seeded.append(tid)
            bid, eta_s, _ = self._score_parts(agent, [tid], tasks_by_id, positions)
            bundle.score += bid
            bundle.eta_s += eta_s

        rounds_run = 0
        for rounds_run in range(1, self.max_rounds + 1):
            before = {uid: tuple(b.task_ids) for uid, b in bundles.items()}

            # Phase 1 - bundle construction (greedy marginal bids / swaps).
            for agent in agents:  # sorted by uav_id
                bundle = bundles[agent.uav_id]
                # A full bundle may still swap in a strictly better task; this
                # is the urgent-insertion / reassignment path.  Bound the passes
                # by the number of tasks since every accepted swap improves a
                # strictly increasing score and therefore terminates.
                for _ in range(max(1, len(task_infos))):
                    incumbent_scores = self._bundle_scores(
                        agent, bundle, tasks_by_id, positions
                    )
                    lowest: tuple[str, float] | None = None
                    if len(bundle.task_ids) >= self.max_bundle_size and incumbent_scores:
                        lowest = min(
                            incumbent_scores.items(), key=lambda kv: (kv[1], kv[0])
                        )
                    best: tuple[tuple[float, str], TaskInfo, str | None, float] | None = None
                    for task in task_infos:  # sorted by task_id
                        if task.task_id in bundle.task_ids:
                            continue
                        if (agent.uav_id, task.task_id) in lockout:
                            continue
                        bid, _, _ = self._candidate(
                            agent, bundle, task, tasks_by_id, positions
                        )
                        if bid <= 0.0:
                            continue
                        replace_id: str | None = None
                        if lowest is not None:
                            lowest_tid, lowest_score = lowest
                            if lowest_tid in bundle.seeded:
                                incumbent = tasks_by_id[lowest_tid]
                                allowed = (
                                    task.urgent
                                    and task.priority
                                    >= incumbent.priority + self.preemption_priority_gap
                                    and bid > lowest_score + _EPS
                                )
                            else:
                                allowed = bid > lowest_score + _EPS
                            if not allowed:
                                continue
                            replace_id = lowest_tid
                        key = (-bid, task.task_id)
                        if best is None or key < best[0]:
                            best = (key, task, replace_id, bid)
                    if best is None:
                        break
                    _, chosen, replace_id, _ = best
                    if replace_id is not None:
                        bundle.task_ids.remove(replace_id)
                        if replace_id in bundle.seeded:
                            bundle.seeded.remove(replace_id)
                        displaced_by[(agent.uav_id, chosen.task_id)] = replace_id
                    bundle.task_ids.append(chosen.task_id)

            # Phase 2 - consensus (highest claim wins, deterministic tie-break).
            claims: dict[str, list[tuple[float, str]]] = {}
            for agent in agents:
                for tid, score in self._bundle_scores(
                    agent, bundles[agent.uav_id], tasks_by_id, positions
                ).items():
                    claims.setdefault(tid, []).append((score, agent.uav_id))

            winners: dict[str, str] = {}
            for tid in sorted(claims):
                winners[tid] = min(
                    claims[tid], key=lambda claim: (-claim[0], claim[1])
                )[1]

            for agent in agents:
                bundle = bundles[agent.uav_id]
                kept = [
                    tid
                    for tid in bundle.task_ids
                    if winners.get(tid) == agent.uav_id
                ]
                for tid in bundle.task_ids:
                    if tid not in kept:
                        lockout.add((agent.uav_id, tid))
                if kept != bundle.task_ids:
                    bundle.task_ids = kept
                    bundle.seeded = [t for t in bundle.seeded if t in kept]

            after = {uid: tuple(b.task_ids) for uid, b in bundles.items()}
            if after == before:
                break

        # Finalise: winners are conflict-free after consensus.
        final_claims: dict[str, list[tuple[float, str]]] = {}
        for agent in agents:
            for tid, score in self._bundle_scores(
                agent, bundles[agent.uav_id], tasks_by_id, positions
            ).items():
                final_claims.setdefault(tid, []).append((score, agent.uav_id))

        proposals: list[TaskProposal] = []
        winner_scores: dict[str, float] = {}
        for tid, claims_for_task in final_claims.items():
            winner_scores[tid] = max(score for score, _ in claims_for_task)

        for agent in agents:  # sorted
            bundle = bundles[agent.uav_id]
            travel_total = 0.0
            energy_total = 0.0
            for rank, tid in enumerate(bundle.task_ids):
                travel_total, energy_total = self._path_metrics(
                    agent, bundle.task_ids[: rank + 1], positions
                )
                replaced = displaced_by.get((agent.uav_id, tid))
                old_task = previous.get(agent.uav_id)
                if replaced is None and old_task in tasks_by_id:
                    old_in_bundle = old_task in bundle.task_ids
                    if not old_in_bundle and tid != old_task:
                        replaced = old_task
                bundle.score = winner_scores.get(tid, 0.0)
                bundle.eta_s = travel_total
                bundle.energy_wh = energy_total
                proposals.append(
                    TaskProposal(
                        uav_id=agent.uav_id,
                        task_id=tid,
                        score=winner_scores.get(tid, 0.0),
                        eta_s=travel_total,
                        mission_energy_wh=energy_total,
                        rank=rank,
                        feasible=True,
                        reassigned_from=replaced if replaced != tid else None,
                        reason="reassigned" if replaced else "",
                    )
                )

        proposals.sort(key=lambda p: (p.uav_id, p.rank, p.task_id))

        # Unassigned tasks: distinguish "nobody capable" from "lost auction".
        claimed_tasks = set(final_claims)
        for tid in sorted(tasks_by_id):
            if tid in claimed_tasks:
                continue
            capable = any(
                self._candidate(
                    agent,
                    TaskBundle(agent_id=agent.uav_id),
                    tasks_by_id[tid],
                    tasks_by_id,
                    positions,
                )[0]
                > 0.0
                for agent in agents
                if agent.available
            )
            unassigned[tid] = (
                "all capable UAVs committed to higher-scoring tasks"
                if capable
                else "no UAV can reach with reserve"
            )

        # Reassignments relative to the supplied current assignment.
        final_primary = {p.uav_id: p.task_id for p in proposals if p.rank == 0}
        reassignments: list[tuple[str, str, str | None]] = []
        for uav_id, old_tid in sorted(previous.items()):
            if old_tid not in tasks_by_id:
                continue
            new_tid = final_primary.get(uav_id)
            if new_tid != old_tid:
                reassignments.append((uav_id, old_tid, new_tid))

        return AllocationProposal(
            proposals=tuple(proposals),
            bundles={uid: bundles[uid] for uid in sorted(bundles)},
            unassigned=dict(sorted(unassigned.items())),
            reassignments=tuple(reassignments),
            rounds=rounds_run,
        )

    # -- dynamic urgent insertion ----------------------------------------

    def reallocate_for_urgent(
        self,
        uavs: Sequence[Any],
        tasks: Sequence[Any] | Mapping[str, Any],
        urgent_tasks: Sequence[Any] | Mapping[str, Any],
        *,
        task_positions: Mapping[str, Any] | None = None,
        current: Mapping[str, str] | None = None,
    ) -> AllocationProposal:
        """Re-run allocation after injecting new tasks marked as urgent.

        Existing assignments (``current``) seed the bundles, so any change is
        reported through ``reassignments`` / ``TaskProposal.reassigned_from``.
        """
        if isinstance(tasks, Mapping):
            combined = list(tasks.values())
        else:
            combined = list(tasks)
        if isinstance(urgent_tasks, Mapping):
            injected = list(urgent_tasks.values())
        else:
            injected = list(urgent_tasks)

        positions = dict(task_positions or {})
        urgent_ids: set[str] = set()
        for task in injected:
            tid = str(getattr(task, "id", getattr(task, "poi_id", None)))
            # Honour the task's own urgency flag; a caller that needs to force
            # urgency for an otherwise normal task can use
            # ``allocate(..., urgent_task_ids=[...])`` directly.
            if bool(getattr(task, "urgent", False)):
                urgent_ids.add(tid)
            pos = getattr(task, "position", None)
            if pos is not None:
                positions.setdefault(tid, pos)

        return self.allocate(
            uavs,
            [*combined, *injected],
            task_positions=positions,
            current=current,
            urgent_task_ids=frozenset(urgent_ids),
        )


# ---------------------------------------------------------------------------
# Interop with the existing AllocationResult
# ---------------------------------------------------------------------------


def proposals_to_allocation_result(proposal: AllocationProposal) -> AllocationResult:
    """Adapt proposals to the existing ``AllocationResult`` shape.

    ``AllocationResult`` stores one PoI per UAV, so only each UAV's primary
    (rank 0) proposal is kept; additional bundle entries are intentionally not
    representable.  This function does not modify any existing module.
    """
    result = AllocationResult()
    for task_proposal in proposal.by_uav().values():
        result.assignments[task_proposal.uav_id] = Assignment(
            uav_id=task_proposal.uav_id,
            poi_id=task_proposal.task_id,
            score=task_proposal.score,
            eta_s=task_proposal.eta_s,
            mission_energy_wh=task_proposal.mission_energy_wh,
            feasible=task_proposal.feasible,
            reason=task_proposal.reason,
        )
    result.unassigned.update(proposal.unassigned)
    for uav_id, old_tid, new_tid in proposal.reassignments:
        if new_tid is not None:
            result.preemptions.append((uav_id, old_tid, new_tid))
    return result
