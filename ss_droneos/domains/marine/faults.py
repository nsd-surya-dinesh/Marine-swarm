"""Deterministic Marine fault injection and adversarial scenario runner.

Covers transport, security, sensor, power, mission and recovery fault classes.
Every injected fault and scenario result is explicitly labelled ``SIMULATED``.
No physical fault, radio jamming, acoustic attack or hardware failure is
performed or claimed.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import x25519

from .mesh import MarineFrame, MarineMeshNode, TransportCapabilities
from .plugin import MarineDomainPlugin
from .safety import MarinePermission, MarineRole
from .security import SecurityFailure
from .sensors import SensorBus, SensorKind, SensorPlausibilityRules, SimulatedSensor
from .simulation import SIMULATION_LABEL, ScenarioResult
from .types import LinkState, MessagePriority, MissionPhase, TransportKind


class MarineFaultKind(str, Enum):
    RF_INTERRUPTION = "RF_INTERRUPTION"
    ACOUSTIC_HIGH_LATENCY = "ACOUSTIC_HIGH_LATENCY"
    PACKET_LOSS = "PACKET_LOSS"
    DUPLICATE_MESSAGE = "DUPLICATE_MESSAGE"
    OUT_OF_ORDER_MESSAGE = "OUT_OF_ORDER_MESSAGE"
    RELAY_FAILURE = "RELAY_FAILURE"
    STORE_FORWARD_RECOVERY = "STORE_FORWARD_RECOVERY"
    AUTH_FAILURE = "AUTH_FAILURE"
    EXPIRED_CERTIFICATE = "EXPIRED_CERTIFICATE"
    REPLAY_ATTACK = "REPLAY_ATTACK"
    SENSOR_FAILURE = "SENSOR_FAILURE"
    LOW_BATTERY = "LOW_BATTERY"
    EMERGENCY_RECOVERY = "EMERGENCY_RECOVERY"
    MISSION_CANCELLATION = "MISSION_CANCELLATION"
    VEHICLE_COMM_LOSS = "VEHICLE_COMM_LOSS"


@dataclass(frozen=True)
class FaultReport:
    kind: MarineFaultKind
    target: str
    injected: bool
    detail: str = ""
    at_s: float = 0.0
    simulated: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value, "target": self.target, "injected": self.injected,
            "detail": self.detail, "at_s": self.at_s, "simulated": self.simulated,
        }


class MarineFaultInjector:
    """Applies deterministic simulated faults to a MarineDomainPlugin."""

    def __init__(self, plugin: MarineDomainPlugin, *, clock: Callable[[], float] | None = None) -> None:
        self.plugin = plugin
        self._clock = clock or plugin._clock
        self.reports: list[FaultReport] = []

    def _now(self) -> float:
        return float(self._clock())

    def _record(self, kind: MarineFaultKind, target: str, detail: str, *, injected: bool = True) -> FaultReport:
        report = FaultReport(kind, target, injected, detail, self._now())
        self.reports.append(report)
        return report

    def rf_interruption(self, vehicle_id: str = "marine-usv-01", *, peer: str = "gcs"):
        node = self.plugin.mesh_nodes.get(vehicle_id)
        if node is None:
            return self._record(MarineFaultKind.RF_INTERRUPTION, vehicle_id, "unknown node", injected=False)
        node.set_link(peer, LinkState.LOST)
        self.plugin.vehicle(vehicle_id).set_link_state(LinkState.LOST.value)
        return self._record(MarineFaultKind.RF_INTERRUPTION, vehicle_id, f"link to {peer} LOST")

    def acoustic_high_latency(self, transport: TransportKind = TransportKind.ACOUSTIC_MODEM,
                              *, latency_s: float = 3.0, bandwidth_bits_per_s: float = 80.0):
        caps = dict(self.plugin.mesh_nodes["marine-auv-01"].capabilities)
        caps[transport] = TransportCapabilities(
            transport, underwater_capable=True, latency_s=latency_s,
            bandwidth_bits_per_s=bandwidth_bits_per_s, max_payload_bytes=512,
        )
        for node in self.plugin.mesh_nodes.values():
            node.capabilities = dict(caps)
        return self._record(MarineFaultKind.ACOUSTIC_HIGH_LATENCY, transport.value,
                            f"latency={latency_s}s, bandwidth={bandwidth_bits_per_s}bit/s")

    def packet_loss(self, transport: TransportKind = TransportKind.ACOUSTIC_MODEM,
                    *, probability: float = 1.0):
        caps = dict(self.plugin.mesh_nodes["marine-auv-01"].capabilities)
        caps[transport] = TransportCapabilities(
            transport, underwater_capable=True, packet_loss_prob=probability
        )
        for node in self.plugin.mesh_nodes.values():
            node.capabilities = dict(caps)
        return self._record(MarineFaultKind.PACKET_LOSS, transport.value,
                            f"packet_loss_prob={probability}")

    def duplicate_message(self, vehicle_id: str = "marine-auv-01", *, dst: str = "gcs") -> dict[str, Any]:
        result = self.plugin.mesh_send(vehicle_id, dst, {"dup": True},
                                       priority=MessagePriority.CRITICAL)
        again = self.plugin.mesh_send(vehicle_id, dst, {"dup": True},
                                      message_id=result.message_id,
                                      priority=MessagePriority.CRITICAL)
        self._record(MarineFaultKind.DUPLICATE_MESSAGE, vehicle_id, again.status)
        return {"first": result.to_dict(), "second": again.to_dict()}

    def out_of_order_message(self, vehicle_id: str = "marine-auv-01", *, dst: str = "gcs") -> dict[str, Any]:
        from .mesh import Fragmenter

        node = self.plugin.mesh_nodes[vehicle_id]
        full = MarineFrame.build(
            message_id="ooo-batch", src=vehicle_id, dst=dst,
            payload={"seq": [0, 1, 2], "note": "out-of-order delivery"},
            created_at_s=self._now(), transport=TransportKind.ACOUSTIC_MODEM,
        )
        fragments = Fragmenter.fragment(full, max_bytes=48)
        results = [node.reassembler.add(frag) for frag in reversed(fragments)]
        self._record(MarineFaultKind.OUT_OF_ORDER_MESSAGE, vehicle_id,
                     f"{len(fragments)} fragments delivered in reverse order")
        return {"fragments": len(fragments),
                "reassembled": results[-1].to_dict() if results[-1] else None}

    def relay_failure(self, relay_id: str = "marine-usv-01"):
        for node in self.plugin.mesh_nodes.values():
            node.set_link(relay_id, LinkState.LOST)
        self._record(MarineFaultKind.RELAY_FAILURE, relay_id, "surface relay links LOST")
        return self.plugin.mesh_nodes["marine-auv-01"].router.route("marine-auv-01", "gcs")

    def store_forward_recovery(self, vehicle_id: str = "marine-auv-01", *, dst: str = "gcs") -> dict[str, Any]:
        node = self.plugin.mesh_nodes[vehicle_id]
        for peer in list(node.router._nodes):
            if peer != vehicle_id:
                node.set_link(peer, LinkState.PARTITIONED)
        queued = node.send(dst, {"recover": True}, priority=MessagePriority.HIGH, now_s=self._now())
        for other in self.plugin.mesh_nodes:
            node.set_link(other, LinkState.CONNECTED)
        node.set_link("gcs", LinkState.CONNECTED)
        delivered = node.drain(self._now() + 1.0)
        self._record(MarineFaultKind.STORE_FORWARD_RECOVERY, vehicle_id,
                     f"queued={queued.status}, delivered={len(delivered)}")
        return {"queued": queued.to_dict(), "delivered": [f.message_id for f in delivered]}

    def auth_failure(self, *, peer_id: str = "intruder", role: MarineRole = MarineRole.GUEST) -> dict[str, Any]:
        _, cert_der, _ = self.plugin.issue_peer_identity(peer_id, role)
        eph = x25519.X25519PrivateKey.generate()
        result, _ = self.plugin.security.authenticate_peer(
            local_ephemeral=x25519.X25519PrivateKey.generate(),
            peer_cert_der=cert_der,
            peer_ephemeral_pub=eph.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw),
            nonce="auth-fail", timestamp_s=self._now(),
            proof_signature=b"x" * 64,
        )
        self._record(MarineFaultKind.AUTH_FAILURE, peer_id, result.failure.value)
        return result.to_dict()

    def expired_certificate(self, *, peer_id: str = "expired-peer") -> dict[str, Any]:
        identity, cert_der, key = self.plugin.issue_peer_identity(peer_id, MarineRole.OPERATOR, validity_s=1.0)
        eph = x25519.X25519PrivateKey.generate()
        ts = self._now()
        statement = f"ssd.marine.sec/1.0|marine.domain|{peer_id}|expired-n|{ts:.6f}".encode()
        result, _ = self.plugin.security.authenticate_peer(
            local_ephemeral=x25519.X25519PrivateKey.generate(),
            peer_cert_der=cert_der,
            peer_ephemeral_pub=eph.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw),
            nonce="expired-n", timestamp_s=ts,
            proof_signature=key.sign(statement),
        )
        assert result.ok
        # Advance simulated clock beyond certificate validity.
        original_clock = self.plugin.security.authenticator._clock
        self.plugin.security.authenticator._clock = lambda: ts + 10.0
        try:
            check, _ = self.plugin.security.ca.verify_certificate(
                __import__("cryptography").x509.load_der_x509_certificate(cert_der),
                now_s=ts + 10.0,
            )
        finally:
            self.plugin.security.authenticator._clock = original_clock
        self._record(MarineFaultKind.EXPIRED_CERTIFICATE, peer_id, check.failure.value)
        return {"handshake": result.to_dict(), "expired_check": check.to_dict(), "serial": identity.serial}

    def replay_attack(self, *, peer_id: str = "replay-peer") -> dict[str, Any]:
        _, cert_der, key = self.plugin.issue_peer_identity(peer_id, MarineRole.OPERATOR)
        eph = x25519.X25519PrivateKey.generate()
        ts = self._now()
        statement = f"ssd.marine.sec/1.0|marine.domain|{peer_id}|replay-n|{ts:.6f}".encode()
        args = dict(
            local_ephemeral=x25519.X25519PrivateKey.generate(),
            peer_cert_der=cert_der,
            peer_ephemeral_pub=eph.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw),
            nonce="replay-n", timestamp_s=ts,
            proof_signature=key.sign(statement),
        )
        first, session = self.plugin.security.authenticate_peer(**args)
        replay, _ = self.plugin.security.authenticate_peer(**args)
        self._record(MarineFaultKind.REPLAY_ATTACK, peer_id, replay.failure.value)
        return {"first": first.to_dict(), "replay": replay.to_dict(),
                "session": session.session_id if session else ""}

    def sensor_failure(self, vehicle_id: str = "marine-rov-01",
                       *, kind: SensorKind = SensorKind.PRESSURE_DEPTH) -> dict[str, Any]:
        bus = self.plugin.vehicle(vehicle_id).sensors
        bus.register(SimulatedSensor(kind, lambda _: 2.0, seed=3))
        bus.sample(kind, self._now())
        bus._sensors[kind].set_override(-50.0)
        bus.sample(kind, self._now() + 1.0)
        bus.sample(kind, self._now() + 2.0)
        isolated = bus.isolation_active(kind)
        self.plugin.vehicle(vehicle_id).update_safety()
        self._record(MarineFaultKind.SENSOR_FAILURE, vehicle_id, f"{kind.value} isolated={isolated}")
        return {"isolated": isolated, "status": bus.status_map()}

    def low_battery(self, vehicle_id: str = "marine-auv-01", *, battery_pct: float = 5.0,
                    reserve_pct: float | None = None):
        vehicle = self.plugin.vehicle(vehicle_id)
        vehicle.battery_pct = float(battery_pct)
        if reserve_pct is not None:
            vehicle.config.battery_reserve_pct = float(reserve_pct)
        vehicle.update_safety()
        self._record(MarineFaultKind.LOW_BATTERY, vehicle_id, f"battery_pct={battery_pct}")
        return vehicle.safety_decision.to_dict()

    def emergency_recovery(self, vehicle_id: str = "marine-rov-01"):
        vehicle = self.plugin.vehicle(vehicle_id)
        vehicle.set_leak(True)
        vehicle.begin_recovery()
        self._record(MarineFaultKind.EMERGENCY_RECOVERY, vehicle_id,
                     f"recovery={vehicle.recovery_status.value}")
        return vehicle.diagnostics()

    def mission_cancellation(self, mission_id: str, reason: str = "simulated cancellation"):
        status = self.plugin.missions.abort(mission_id, reason)
        self._record(MarineFaultKind.MISSION_CANCELLATION, mission_id, reason)
        return status.to_dict()

    def vehicle_comm_loss(self, vehicle_id: str):
        node = self.plugin.mesh_nodes.get(vehicle_id)
        for peer in list(node.router._nodes):
            if peer != vehicle_id:
                node.set_link(peer, LinkState.LOST)
        self.plugin.vehicle(vehicle_id).set_link_state(LinkState.LOST.value)
        self._record(MarineFaultKind.VEHICLE_COMM_LOSS, vehicle_id, "all links LOST")
        return self.plugin.vehicle(vehicle_id).safety_decision.to_dict()

    def diagnostics(self) -> dict[str, Any]:
        return {"simulated": True, "count": len(self.reports),
                "reports": [r.to_dict() for r in self.reports]}


# --- Deterministic fault scenarios ----------------------------------------

FAULT_SCENARIO_IDS: tuple[str, ...] = tuple(k.value.lower() for k in MarineFaultKind)


class MarineFaultScenarioRunner:
    """Runs every deterministic fault scenario with explicit pass criteria."""

    def scenarios(self) -> tuple[str, ...]:
        return FAULT_SCENARIO_IDS

    def run(self, scenario_id: str) -> ScenarioResult:
        kind = MarineFaultKind(scenario_id.upper())
        plugin = MarineDomainPlugin(clock=lambda: 1000.0)
        plugin.start()
        injector = MarineFaultInjector(plugin, clock=lambda: 1000.0)
        criteria: dict[str, bool] = {}
        observations: dict[str, Any] = {}

        if kind is MarineFaultKind.RF_INTERRUPTION:
            injector.rf_interruption()
            criteria["link_lost"] = plugin.vehicle("marine-usv-01").link_state is LinkState.LOST
            criteria["safety_comm_loss"] = plugin.vehicle("marine-usv-01").safety_decision.comm_loss
            observations["alarms"] = list(plugin.vehicle("marine-usv-01").alarms)
        elif kind is MarineFaultKind.ACOUSTIC_HIGH_LATENCY:
            injector.acoustic_high_latency(latency_s=3.0, bandwidth_bits_per_s=80.0)
            res = plugin.mesh_send("marine-auv-01", "gcs", {"depth_m": 5.0},
                                   priority=MessagePriority.TELEMETRY, now_s=1000.0)
            criteria["queued"] = res.status == "QUEUED"
            criteria["delivered_after_delay"] = len(plugin.mesh_nodes["marine-auv-01"].drain(1100.0)) >= 1
            observations["send"] = res.to_dict()
        elif kind is MarineFaultKind.PACKET_LOSS:
            injector.packet_loss(probability=1.0)
            dropped = 0
            for idx in range(3):
                res = plugin.mesh_send("marine-auv-01", "gcs", {"seq": idx}, now_s=1000.0)
                if res.status in ("QUEUED", "DELIVERED", "REJECTED"):
                    pass
            node = plugin.mesh_nodes["marine-auv-01"]
            for frame in node.scheduler.due(1000.0):
                if node._deliver_frame(frame, 1000.0) is None:
                    dropped += 1
            criteria["all_dropped"] = dropped == 3
            observations["dropped"] = dropped
        elif kind is MarineFaultKind.DUPLICATE_MESSAGE:
            out = injector.duplicate_message()
            criteria["duplicate_rejected"] = out["second"]["status"] == "DUPLICATE"
            observations = out
        elif kind is MarineFaultKind.OUT_OF_ORDER_MESSAGE:
            out = injector.out_of_order_message()
            criteria["reassembled"] = out["reassembled"] is not None
            observations = out
        elif kind is MarineFaultKind.RELAY_FAILURE:
            path = injector.relay_failure()
            criteria["relay_excluded"] = path is None or "marine-usv-01" not in path
            observations["path"] = list(path) if path else None
        elif kind is MarineFaultKind.STORE_FORWARD_RECOVERY:
            out = injector.store_forward_recovery()
            criteria["queued_then_delivered"] = out["queued"]["status"] == "QUEUED" and len(out["delivered"]) == 1
            observations = out
        elif kind is MarineFaultKind.AUTH_FAILURE:
            out = injector.auth_failure()
            criteria["auth_rejected"] = out["ok"] is False and out["failure"] == SecurityFailure.BAD_PROOF.value
            observations = out
        elif kind is MarineFaultKind.EXPIRED_CERTIFICATE:
            out = injector.expired_certificate()
            criteria["expired_rejected"] = out["expired_check"]["failure"] == SecurityFailure.EXPIRED_CERTIFICATE.value
            observations = out
        elif kind is MarineFaultKind.REPLAY_ATTACK:
            out = injector.replay_attack()
            criteria["replay_rejected"] = out["replay"]["failure"] == SecurityFailure.REPLAY.value
            observations = out
        elif kind is MarineFaultKind.SENSOR_FAILURE:
            out = injector.sensor_failure()
            criteria["sensor_isolated"] = out["isolated"] is True
            criteria["alarm_raised"] = any("SENSOR_ISOLATED" in a for a in plugin.vehicle("marine-rov-01").alarms)
            observations = out
        elif kind is MarineFaultKind.LOW_BATTERY:
            out = injector.low_battery(battery_pct=5.0, reserve_pct=20.0)
            criteria["battery_alarm"] = "BATTERY_RESERVE_WARNING" in plugin.vehicle("marine-auv-01").alarms
            observations = out
        elif kind is MarineFaultKind.EMERGENCY_RECOVERY:
            out = injector.emergency_recovery()
            criteria["recovery_in_progress"] = out["recovery_status"] == "IN_PROGRESS"
            criteria["leak_alarm"] = "LEAK_ALARM" in plugin.vehicle("marine-rov-01").alarms
            observations = {"recovery_status": out["recovery_status"]}
        elif kind is MarineFaultKind.MISSION_CANCELLATION:
            from .mission import MarineMissionPlan, MissionStep

            plugin.missions.create(MarineMissionPlan(
                "cancel-msn", "AUV", (MissionStep("leg1"),), battery_reserve_pct=20.0))
            plugin.missions.start("cancel-msn")
            out = injector.mission_cancellation("cancel-msn")
            criteria["aborted"] = out["canonical_state"] == "ABORTED"
            observations = {"state": out["canonical_state"], "abort_reason": out["abort_reason"]}
        elif kind is MarineFaultKind.VEHICLE_COMM_LOSS:
            out = injector.vehicle_comm_loss("marine-auv-01")
            criteria["comm_loss"] = out["comm_loss"] is True
            observations = out

        return ScenarioResult(
            scenario_id=kind.value.lower(),
            category="MARINE_FAULT_INJECTION",
            description=f"Deterministic simulated fault: {kind.value}",
            passed=bool(criteria) and all(criteria.values()),
            criteria=criteria,
            observations=observations,
            telemetry_samples=len(plugin.collect_telemetry()),
        )

    def run_all(self) -> tuple[ScenarioResult, ...]:
        return tuple(self.run(sid) for sid in self.scenarios())


__all__ = [
    "FAULT_SCENARIO_IDS",
    "FaultReport",
    "MarineFaultInjector",
    "MarineFaultKind",
    "MarineFaultScenarioRunner",
]
