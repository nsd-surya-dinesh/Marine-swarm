# MarineMesh Protocol Specification (`ssd.marine.mesh/1.0`)

**Status:** IMPLEMENTED / TESTED / SIMULATED (in-process adapters only).

## 1. Frame format
`MarineFrame` fields: `version`, `frame_id`, `message_id`, `src`, `dst`, `kind`, `payload`, `priority`, `created_at_s`, `ttl`, `transport`, `sequence`, `checksum` (SHA-256 over canonical body, UTF-8 sorted keys/compact separators), `fragment_index`, `fragment_count`, `total_bytes`, `integrity`, `is_ack`. `from_dict`/`from_json` enforce version match and checksum verification before use.

## 2. Transport capability model (`TransportCapabilities`)
Explicit per-medium properties: `surface_only`, `underwater_capable`, `supports_tls`, `supports_fragmentation`, `max_payload_bytes`, `latency_s`, `bandwidth_bits_per_s`, `packet_loss_prob`, `duplex`. Defaults are inert (no invented link budgets); acoustic profiles model high latency, low bandwidth, size limits and loss; surface RF is surface-only. Underwater RF/Wi-Fi/GNSS constants rejected by `_constraint_error`.

## 3. Services
- **Adapter lifecycle:** `SimulatedTransportAdapter` (`INITIALIZED`, `STARTED`, `DEGRADED`, `STOPPED`, `FAILED`) implementing `TransportAdapter` protocol.
- **Route discovery:** `RouteDiscovery` Dijkstra over `LinkQualityTracker` usable links with cost `1/quality + ewma_latency`, limited by `max_hops`, supporting surface relay hops.
- **QoS & bandwidth scheduling:** `MessagePriority` rank (`CRITICAL` 0 … `LOW` 4); `BandwidthScheduler` priority + ready-time ordering with transmission duration `size_bytes*8/bandwidth_bits_per_s`.
- **Fragmentation/reassembly:** `Fragmenter` emits uniform base64 byte-safe fragments when `supports_fragmentation=True`; `Reassembler` handles out-of-order arrival, duplicate-fragment rejection and exact reconstruction.
- **ACK/retry:** `AckPolicy.make_ack`, bounded exponential backoff, ACK tracking.
- **Store-and-forward/dedup:** `CRITICAL/HIGH/NORMAL` messages queued during partitions; `_seen_messages` records accepted/queued IDs only so rejected/dropped messages can be retried. Lower-priority messages get `NO_ROUTE`.
- **Link quality:** `LinkQualityTracker` EWMA latency and quality, link states, components.

## 4. Validation evidence
`tests/marine/test_marine_mesh.py` (8 tests), `tests/marine/test_fault_injection.py` (17 tests incl. duplicate, out-of-order, relay failure, store-forward recovery), `tests/marine/test_marine_communication.py`.
