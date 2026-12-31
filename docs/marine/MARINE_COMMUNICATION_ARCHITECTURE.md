# MARINE COMMUNICATION ARCHITECTURE (AeroMesh Reference)

**Status:** In-process simulated transport manager; no sockets, radios, modems or tethers opened. All deliveries are labelled `simulated=True`.

## 1. AeroMesh reference pattern

The design follows `ss_droneos.domains.aeromesh.mesh` (`mesh/plugin.py`, `mesh/links.py`, `mesh/peers.py`, `mesh/security.py`) and the wrapped `drone_os.mesh` router:

- transport-independent `MarineMessage` / `MarineDelivery` records (analogous to `SimulatedMessage` / `SimulatedDelivery`);
- link-health overlay with `LinkState` and quality `[0, 1]` (analogous to `LinkHealthMonitor`);
- connected-component analysis for partition detection (analogous to `disconnected_from`);
- in-process message inbox and store-and-forward queue (analogous to `MeshRoutingFacade`);
- fail-closed security status reporting (`MarineMessageIntegrity.status()`), never claiming production mesh security.

## 2. Transport adapters (`TransportKind`)

| Transport | Underwater capable | Default profile | Notes |
|---|---|---|---|
| `SURFACE_RF` | No (surface only) | latency/loss/bandwidth `None` (UNKNOWN) | Rejected for underwater source or destination |
| `SURFACE_RELAY` | No (surface only) | surface-only | USV registered with `surface_relay=True` can relay underwater→GCS |
| `TETHER_ETHERNET` | Yes (wired abstraction) | limits UNKNOWN | No tether spec assumed; health tracked separately on ROV |
| `SERIAL` | Yes (wired abstraction) | limits UNKNOWN | No serial device or baud rate assumed |
| `ACOUSTIC_MODEM` | Yes | latency/loss/bandwidth UNKNOWN by default | Configurable latency, packet loss, bandwidth, max payload |
| `STORE_AND_FORWARD` | Yes | queued delivery | Used during partitions/latency |

## 3. Enforced physical constraints

1. Underwater RF / Wi-Fi / GNSS are **never** dependable communication or positioning:
   - `FORBIDDEN_UNDERWATER_TRANSPORTS` rejects `UNDERWATER_RF`, `WIFI`, `GNSS` outright;
   - `SURFACE_RF` / `SURFACE_RELAY` are rejected when either endpoint is underwater (`DeliveryStatus.REJECTED_CONSTRAINT`);
   - payload `position_source == "UNDERWATER_GNSS"` is rejected in both `MarineMeshTransport.send` and `safety.validate_command_input` and by the gateway `_domain_safety_hook`.
2. Acoustic communication honors configured latency, bandwidth transmission time (`payload_bytes * 8 / bandwidth_bits_per_s`), maximum payload size and deterministic packet loss.
3. Surface vehicles registered with `surface_relay=True` provide a route when a direct link is unavailable; `MarineDelivery.path` records the relay hop.
4. The message layer is transport-independent: command/telemetry semantics do not depend on any physical medium.

## 4. Store-and-forward, priority and delayed telemetry

- `MessagePriority` (`CRITICAL`, `HIGH`, `NORMAL`, `TELEMETRY`, `LOW`) determines drain order (`rank`, then creation time, then message id).
- Delayed `TELEMETRY` messages enter `_delayed_telemetry`; other delayed or partitioned `CRITICAL`/`HIGH`/`NORMAL` messages enter `_store_forward`.
- `drain(now_s)` delivers due messages; if still partitioned, they remain queued.
- `sync_on_reconnect(now_s)` recovers all links, increments the reconnection counter and drains queued traffic.
- Duplicate `message_id` values are rejected (`DeliveryStatus.DUPLICATE`).

## 5. Link quality, packet loss and partition detection

`MarineLinkMonitor` tracks per-link `LinkState` (`CONNECTED`, `DEGRADED`, `LOST`, `PARTITIONED`, `UNKNOWN`) and quality. `components()` computes connected components over usable (`CONNECTED`/`DEGRADED`) links; `partitions()` returns `len(components) - 1`. Packet loss is evaluated with a seeded RNG against `TransportProfile.packet_loss_prob`. All statistics are exposed through `transport.diagnostics()`.

## 6. Message integrity and security honesty

`MarineMessageIntegrity` optionally stamps an HMAC-SHA256 digest over canonical message fields (with `enforce=True` rejecting unsigned or tampered messages). This is a software integrity check only:

- `encryption`: `NOT_IMPLEMENTED`
- `mutual_authentication`: `NOT_IMPLEMENTED`
- `tls`: `NOT_IMPLEMENTED`
- `production_mesh_security`: `NOT_CLAIMED`

See `test_message_integrity.py` for the verification and tamper tests.
