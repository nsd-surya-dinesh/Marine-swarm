"""Launch the SS-HD integrated demo: custom GCS + MAVLink bridge.

Everything is explicitly SIMULATED. No Webots runtime, no hardware, no physical
flight or dog-clutch validation is implied by this launcher.

    python -m hackathon.integrated_demo

This file is A0 integration glue only. It does not modify the frozen baseline:
``server.py``, ``sim.py``, ``contracts.py``, ``run_demo.py`` or ``gcs/*``.
"""

from __future__ import annotations

import argparse
import asyncio
from typing import Any

import uvicorn

from .arbitration import ArbitratedSimulator, CommandArbiter, CommandSource
from .mavlink_bridge import MavlinkBridge
from .server import DemoServer
from .sim import Simulator


class _BridgeSimAdapter:
    """Adapt the bridge's string source label to the arbiter enum.

    The MAVLink bridge intentionally has no dependency on the arbiter module so
    the two can be implemented independently. This adapter is the only place
    that translates the label. All other methods are delegated unchanged.
    """

    def __init__(self, sim: ArbitratedSimulator) -> None:
        self._sim = sim

    def apply_from(self, cmd: Any, source: Any) -> Any:
        if isinstance(source, str):
            try:
                source = CommandSource(source)
            except ValueError:
                source = CommandSource.MAVLINK_GCS
        return self._sim.apply_from(cmd, source)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sim, name)


def build_server(sim: ArbitratedSimulator, hz: float, port: int, host: str) -> tuple[uvicorn.Server, DemoServer]:
    demo = DemoServer(sim=_BridgeSimAdapter(sim), tick_hz=hz)
    config = uvicorn.Config(
        demo.app, host=host, port=port, log_level="info", loop="asyncio"
    )
    return uvicorn.Server(config), demo


def main() -> int:
    parser = argparse.ArgumentParser(description="SS-HD integrated GCS demo (SIMULATED)")
    parser.add_argument("--port", type=int, default=8767)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--hz", type=float, default=10.0)
    parser.add_argument("--mav-out", default="udpout:127.0.0.1:14550")
    parser.add_argument("--mav-in", default="udpin:127.0.0.1:14551")
    parser.add_argument("--mav-hz", type=float, default=10.0)
    parser.add_argument("--no-mavlink", action="store_true")
    args = parser.parse_args()

    # Start with no lease owner: the first command from either GCS claims
    # authority. A stale lease is auto-released after 5 s, allowing handoff.
    sim = ArbitratedSimulator(
        arbiter=CommandArbiter(Simulator(), owner=None, lease_s=5.0)
    )
    server, demo = build_server(sim, args.hz, args.port, args.host)
    bridge = None
    if not args.no_mavlink:
        bridge = MavlinkBridge(
            _BridgeSimAdapter(sim),
            out=args.mav_out,
            in_=args.mav_in,
            hz=args.mav_hz,
            ack_mirror=True,  # external GCS sees ACKs on the telemetry port
        )

    async def serve() -> None:
        if bridge is not None:
            await bridge.start()
        await demo.start()
        try:
            await server.serve()
        finally:
            await demo.stop()
            if bridge is not None:
                await bridge.stop()

    print(
        f"SS-HD integrated demo: custom GCS http://{args.host}:{args.port}/ "
        f"(SIMULATED)"
        + (f"; MAVLink {args.mav_out} <- {args.mav_in}" if bridge else "; MAVLink disabled")
    )
    asyncio.run(serve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
