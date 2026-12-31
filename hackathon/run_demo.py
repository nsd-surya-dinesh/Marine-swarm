"""Start the loopback SS-HD hackathon GCS demo.

    python -m hackathon.run_demo
"""

from __future__ import annotations

import argparse
import asyncio

import uvicorn

from .server import DemoServer


def main() -> int:
    parser = argparse.ArgumentParser(description="SS-HD hackathon GCS demo")
    parser.add_argument("--port", type=int, default=8767)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--hz", type=float, default=10.0)
    args = parser.parse_args()

    server = DemoServer(tick_hz=args.hz)

    config = uvicorn.Config(
        server.app, host=args.host, port=args.port, log_level="info", loop="asyncio"
    )
    instance = uvicorn.Server(config)

    async def serve() -> None:
        await server.start()
        try:
            await instance.serve()
        finally:
            await server.stop()

    print(f"SS-HD GCS demo: http://{args.host}:{args.port}/ (SIMULATED)")
    asyncio.run(serve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
