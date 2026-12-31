"""Phase 2 — MarineMesh framing, routing, QoS, fragmentation, ACK and recovery."""

from __future__ import annotations

import json

import pytest

from ss_droneos.domains.marine.events import MarineEventBus, MarineEventKind
from ss_droneos.domains.marine.mesh import (
    MARINE_MESH_VERSION,
    AckPolicy,
    AdapterState,
    BandwidthScheduler,
    Fragmenter,
    LinkQualityTracker,
    MarineFrame,
    MarineMeshNode,
    Reassembler,
    RouteDiscovery,
    SimulatedTransportAdapter,
    TransportCapabilities,
    default_capabilities,
)
from ss_droneos.domains.marine.types import LinkState, MessagePriority, TransportKind


def test_frame_version_checksum_and_tamper_rejection():
    frame = MarineFrame.build(
        message_id="m1", src="auv", dst="gcs", payload={"depth_m": 12.0},
        transport=TransportKind.ACOUSTIC_MODEM,
    )
    decoded = MarineFrame.from_json(frame.to_json())
    assert decoded.version == MARINE_MESH_VERSION
    assert decoded.payload == {"depth_m": 12.0}
    tampered = dict(frame.to_dict())
    tampered["payload"] = {"depth_m": 99.0}
    with pytest.raises(ValueError, match="checksum"):
        MarineFrame.from_dict(tampered)
    wrong_version = dict(frame.to_dict())
    wrong_version["version"] = "other/9.9"
    with pytest.raises(ValueError, match="unsupported"):
        MarineFrame.from_dict(wrong_version)


def test_adapter_lifecycle_and_capability_asymmetry():
    caps = default_capabilities()
    assert caps[TransportKind.SURFACE_RF].surface_only is True
    assert caps[TransportKind.ACOUSTIC_MODEM].underwater_capable is True
    assert caps[TransportKind.ACOUSTIC_MODEM].supports_tls is False
    assert caps[TransportKind.SERIAL].supports_fragmentation is False
    adapter = SimulatedTransportAdapter("a1", TransportCapabilities(
        TransportKind.ACOUSTIC_MODEM, underwater_capable=True, latency_s=1.5,
        bandwidth_bits_per_s=100.0, max_payload_bytes=64,
    ))
    assert adapter.state is AdapterState.INITIALIZED
    adapter.start()
    assert adapter.state is AdapterState.STARTED
    frame = MarineFrame.build(message_id="m1", src="auv", dst="usv",
                              transport=TransportKind.ACOUSTIC_MODEM)
    assert adapter.transmit(frame, 0.0) == (True, "simulated transmit")
    assert len(adapter.drain()) == 1
    adapter.degrade()
    assert adapter.health()["state"] == "DEGRADED"
    adapter.recover()
    adapter.stop()
    assert adapter.transmit(frame, 1.0)[0] is False


def test_route_discovery_and_surface_relay():
    tracker = LinkQualityTracker()
    router = RouteDiscovery(tracker)
    for node, uw, relay in (("auv", True, False), ("usv", False, True), ("gcs", False, False)):
        router.register_node(node, underwater=uw, relay=relay)
    assert router.route("auv", "gcs") is not None
    tracker.set_link("auv", "gcs", LinkState.LOST)
    path = router.route("auv", "gcs")
    assert path == ("auv", "usv", "gcs")
    tracker.set_link("auv", "usv", LinkState.PARTITIONED)
    assert router.route("auv", "gcs") is None
    assert len(router.components()) == 2


def test_link_quality_ewma_latency():
    tracker = LinkQualityTracker(alpha=0.5)
    tracker.set_link("a", "b", LinkState.CONNECTED)
    tracker.observe("a", "b", latency_s=2.0, success=False)
    assert tracker.link_latency_s("a", "b") == 2.0
    assert tracker.link_quality("a", "b") == 0.4  # EWMA from initial 0.8 baseline
    tracker.observe("a", "b", latency_s=4.0, success=True)
    assert tracker.link_latency_s("a", "b") == 3.0
    assert tracker.link_quality("a", "b") == 0.7


def test_fragmentation_and_out_of_order_reassembly():
    frame = MarineFrame.build(
        message_id="big", src="auv", dst="usv",
        payload={"survey": "x" * 200}, transport=TransportKind.ACOUSTIC_MODEM,
    )
    fragments = Fragmenter.fragment(frame, max_bytes=80)
    assert len(fragments) > 1
    reassembler = Reassembler()
    assert reassembler.add(fragments[-1]) is None
    assert reassembler.add(fragments[0]) is None
    assert reassembler.add(fragments[0]) is None  # duplicate fragment ignored
    assert reassembler.pending() == {"big": 2}
    # Out-of-order delivery (reverse) still reassembles exactly.
    r2 = Reassembler()
    rebuilt = None
    for frag in reversed(fragments):
        rebuilt = r2.add(frag)
    assert rebuilt is not None
    assert rebuilt.payload == frame.payload
    assert r2.pending() == {}
    assert r2.add(fragments[0]) is None  # completed message deduplicated


def test_bandwidth_scheduler_priority_and_timing():
    scheduler = BandwidthScheduler()
    low = MarineFrame.build(message_id="m1", src="a", dst="b", priority=MessagePriority.LOW)
    crit = MarineFrame.build(message_id="m2", src="a", dst="b", priority=MessagePriority.CRITICAL)
    tel = MarineFrame.build(message_id="m3", src="a", dst="b", priority=MessagePriority.TELEMETRY)
    for frame in (low, crit, tel):
        scheduler.enqueue(frame, ready_at_s=1.0)
    assert scheduler.due(0.5) == ()
    due = scheduler.due(1.0)
    assert [f.message_id for f in due] == ["m2", "m3", "m1"]
    caps = TransportCapabilities(TransportKind.ACOUSTIC_MODEM, bandwidth_bits_per_s=80.0)
    assert BandwidthScheduler.transmission_duration_s(crit, caps) > 0.0


def test_ack_policy_retry_and_ack():
    policy = AckPolicy(max_retries=2, backoff_s=0.5)
    frame = MarineFrame.build(message_id="m1", src="a", dst="b")
    ack = AckPolicy.make_ack(frame, accepted=True, at_s=1.0)
    assert ack.is_ack is True and ack.payload["ack_for"] == frame.frame_id
    assert policy.should_retry("m1") == (True, 0.5)
    assert policy.should_retry("m1") == (True, 1.0)
    assert policy.should_retry("m1") == (False, 0.0)
    policy.mark_ack("m1")
    assert policy.should_retry("m1") == (False, 0.0)


def test_mesh_node_end_to_end_constraints_and_recovery():
    bus = MarineEventBus()
    node = MarineMeshNode("auv", underwater=True, bus=bus, seed=3)
    node.add_adapter(TransportKind.ACOUSTIC_MODEM)
    node.register_peer("usv", relay=True)
    node.register_peer("gcs")
    node.start()

    gnss = node.send("gcs", {"position_source": "UNDERWATER_GNSS"})
    assert gnss.status == "REJECTED"
    rf = node.send("gcs", {}, transport=TransportKind.SURFACE_RF)
    assert rf.status == "REJECTED"

    caps = dict(default_capabilities())
    caps[TransportKind.ACOUSTIC_MODEM] = TransportCapabilities(
        TransportKind.ACOUSTIC_MODEM, underwater_capable=True,
        latency_s=2.0, bandwidth_bits_per_s=800.0, max_payload_bytes=512,
    )
    slow = MarineMeshNode("auv-slow", underwater=True, capabilities=caps, seed=1)
    slow.add_adapter(TransportKind.ACOUSTIC_MODEM)
    slow.register_peer("gcs")
    slow.start()
    result = slow.send("gcs", {"depth_m": 5.0}, transport=TransportKind.ACOUSTIC_MODEM,
                       priority=MessagePriority.TELEMETRY, now_s=0.0)
    assert result.status == "QUEUED"
    assert slow.drain(0.5) == ()
    delivered = slow.drain(5.0)
    assert len(delivered) == 1
    assert delivered[0].payload == {"depth_m": 5.0}

    # Duplicate delivery rejected via dedup
    duplicate = slow.send("gcs", {"depth_m": 5.0}, message_id=result.message_id)
    assert duplicate.status == "DUPLICATE"

    # Partition then recover
    node.set_link("usv", LinkState.PARTITIONED)
    node.set_link("gcs", LinkState.PARTITIONED)
    queued = node.send("gcs", {"alert": "comm_loss"}, priority=MessagePriority.HIGH, now_s=0.0)
    assert queued.status == "QUEUED"
    assert node.recover_all() >= 1
    recovered = node.drain(1.0)
    assert any(f.message_id == queued.message_id for f in recovered)
    assert len(bus.history(MarineEventKind.MESSAGE_DELIVERED)) >= 1
    assert node.diagnostics()["protocol_version"] == MARINE_MESH_VERSION
