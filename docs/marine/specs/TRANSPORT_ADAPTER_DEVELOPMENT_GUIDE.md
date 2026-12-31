# Transport Adapter Development Guide

**Status:** INTERFACE SPECIFICATION / SIMULATION REFERENCE — no physical transport driver implemented or hardware-compatible claim made.

## 1. Adapter contract
Implement `ss_droneos.domains.marine.mesh.TransportAdapter`:
- `capabilities: TransportCapabilities` — declare `surface_only`, `underwater_capable`, `supports_tls`, `supports_fragmentation`, `max_payload_bytes`, `latency_s`, `bandwidth_bits_per_s`, `packet_loss_prob`, `duplex`.
- `state: AdapterState` — lifecycle `INITIALIZED → STARTED → DEGRADED → STOPPED/FAILED`.
- `start()`, `stop()`, `transmit(frame: MarineFrame, now_s: float) -> tuple[bool, str]`, `health() -> dict`.

Use `SimulatedTransportAdapter` as the reference for deterministic in-process behaviour; it opens no sockets, serial ports or radios.

## 2. Registering a simulated adapter
```python
node = MarineMeshNode("auv-1", underwater=True)
node.add_adapter(TransportKind.ACOUSTIC_MODEM)
node.register_peer("usv-1", relay=True)
node.start()
```

## 3. HAL driver registration
Hardware-bound adapters must be introduced through `hal.MarineDriver` + `DriverSpec` with `simulated=False` and `hardware_verified=True` **only after** real hardware qualification. `DriverManager` validates required config keys, starts/stops with fault isolation and emits `DRIVER_LIFECYCLE` events.

## 4. Security obligations for real transports
- Where `capabilities.supports_tls=True`, enforce `TLSTransportPolicy.required_for` before transmitting (fail closed).
- Bind AEAD `MarineSecurityManager.protect_frame` for end-to-end protection; never substitute HMAC for encryption.
- Enforce rate limiting, replay protection and certificate expiry/revocation via `MarineSecurityManager`.

## 5. Physical constraints to preserve
Underwater RF/Wi-Fi/GNSS are not dependable; acoustic links are high-latency, low-bandwidth, lossy and size-limited; surface vehicles may act as relays. Never assume uniform capabilities across transports.
