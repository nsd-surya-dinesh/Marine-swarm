"""AeroMesh-referenced marine transport integration tests."""

from __future__ import annotations

from ss_droneos.domains.marine.communication import (
    DeliveryStatus,
    MarineMessage,
    MarineMeshTransport,
    MarineNode,
    MessagePriority,
    TransportKind,
    TransportProfile,
)


def _transport(profiles=None, **extra_profiles):
    t = MarineMeshTransport(seed=7)
    t.register_node(MarineNode("auv", underwater=True))
    t.register_node(MarineNode("rov", underwater=True))
    t.register_node(MarineNode("usv", vehicle_type="USV", surface_relay=True))
    t.register_node(MarineNode("gcs", base_station=True, surface_relay=True))
    t.profiles.update(profiles or {})
    t.profiles.update(extra_profiles)
    return t


def _msg(mid, src="auv", dst="gcs", transport=TransportKind.ACOUSTIC_MODEM,
         priority=MessagePriority.NORMAL, payload=None):
    return MarineMessage(
        message_id=mid, src=src, dst=dst, kind="data",
        payload=dict(payload or {"v": 1}), priority=priority,
        created_at_s=0.0, transport=transport,
    )


def test_all_marine_transport_adapters_available():
    expected = {
        TransportKind.SURFACE_RF, TransportKind.TETHER_ETHERNET,
        TransportKind.SERIAL, TransportKind.ACOUSTIC_MODEM,
        TransportKind.SURFACE_RELAY, TransportKind.STORE_AND_FORWARD,
    }
    assert expected.issubset(set(TransportKind))
    t = _transport()
    assert set(t.profiles) == set(TransportKind)


def test_underwater_rf_wifi_gnss_rejected():
    t = _transport()
    rf_underwater = t.send(_msg("m1", transport=TransportKind.SURFACE_RF))
    assert rf_underwater.status is DeliveryStatus.REJECTED_CONSTRAINT
    gnss_payload = t.send(_msg("m2", payload={"position_source": "UNDERWATER_GNSS"}))
    assert gnss_payload.status is DeliveryStatus.REJECTED_CONSTRAINT
    assert "underwater GNSS" in gnss_payload.reason
    surface_rf = t.send(_msg("m3", src="usv", dst="gcs", transport=TransportKind.SURFACE_RF))
    assert surface_rf.delivered is True


def test_acoustic_latency_bandwidth_and_packet_loss():
    t = _transport(
        {TransportKind.ACOUSTIC_MODEM: TransportProfile(
            TransportKind.ACOUSTIC_MODEM, underwater_capable=True,
            latency_s=1.0, packet_loss_prob=0.0, bandwidth_bits_per_s=80.0,
            max_payload_bytes=32,
        )}
    )
    delayed = t.send(_msg("ac1", payload={"data": "x" * 20}))
    assert delayed.status is DeliveryStatus.DELAYED
    assert delayed.at_s > 1.0  # bandwidth cap adds transmission time
    assert t.drain(0.5) == ()
    delivered = t.drain(10.0)
    assert delivered[0].delivered is True
    oversized = t.send(_msg("ac2", payload={"data": "x" * 200}))
    assert oversized.status is DeliveryStatus.SIZE_EXCEEDED

    lossy = _transport(
        {TransportKind.ACOUSTIC_MODEM: TransportProfile(
            TransportKind.ACOUSTIC_MODEM, underwater_capable=True, packet_loss_prob=1.0
        )}
    )
    assert lossy.send(_msg("loss1")).status is DeliveryStatus.DROPPED


def test_priority_store_and_forward_reconnection():
    t = _transport()
    for peer in ("rov", "usv", "gcs"):
        t.set_link("auv", peer, "PARTITIONED")
    assert t.partitions() == 1
    queued = t.send(_msg("q1", priority=MessagePriority.CRITICAL))
    assert queued.status is DeliveryStatus.QUEUED
    assert len(t._store_forward) == 1
    delivered = t.sync_on_reconnect(5.0)
    assert delivered[0].delivered is True
    assert t.partitions() == 0
    assert len(t.receive("gcs")) == 1


def test_priority_ordering_in_drain():
    t = _transport(
        {TransportKind.ACOUSTIC_MODEM: TransportProfile(
            TransportKind.ACOUSTIC_MODEM, underwater_capable=True, latency_s=2.0
        )}
    )
    for mid, priority in (("low", MessagePriority.LOW), ("crit", MessagePriority.CRITICAL),
                          ("tel", MessagePriority.TELEMETRY)):
        t.send(_msg(mid, priority=priority))
    results = t.drain(3.0, include_telemetry=True)
    assert [r.message_id for r in results] == ["crit", "tel", "low"]


def test_rejected_message_id_can_be_retried_but_accepted_id_is_deduplicated():
    t = _transport()
    for peer in ("rov", "usv", "gcs"):
        t.set_link("auv", peer, "PARTITIONED")
    msg = _msg("retry-1", priority=MessagePriority.LOW)
    blocked = t.send(msg)
    assert blocked.status is DeliveryStatus.NO_ROUTE
    t.recover_all_links()
    delivered = t.send(msg)
    assert delivered.status is DeliveryStatus.DELIVERED
    assert t.send(msg).status is DeliveryStatus.DUPLICATE


def test_surface_relay_path_and_partition_detection():
    t = _transport()
    t.set_link("auv", "gcs", "LOST")
    delivery = t.send(_msg("relay1"))
    assert delivery.delivered is True
    assert "usv" in delivery.path
    t.set_link("auv", "rov", "LOST")
    t.set_link("auv", "usv", "LOST")
    assert t.partitions() >= 1
