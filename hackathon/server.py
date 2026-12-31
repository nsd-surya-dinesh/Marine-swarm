"""Loopback GCS server for the SS-HD hackathon demo.

The browser sees only simulated telemetry. The server binds to loopback and
carries no token in page HTML/JS; it is not intended for network exposure.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

from .contracts import Ack, Command, Event, Telemetry
from .sim import Simulator

GCS_DIR = Path(__file__).resolve().parent / "gcs"


class DemoServer:
    def __init__(self, sim: Optional[Simulator] = None, tick_hz: float = 10.0) -> None:
        self.sim = sim or Simulator()
        self.tick_hz = float(tick_hz)
        self._subscribers: set[WebSocket] = set()
        self._events: list[Event] = []
        self._seq = 0
        self._task: Optional[asyncio.Task] = None
        self._started_at = time.time()
        self._app = FastAPI(title="SS-HD Hackathon GCS", version="0.1.0")
        self._routes()

    @property
    def app(self) -> FastAPI:
        return self._app

    @property
    def events(self) -> list[Event]:
        return list(self._events)

    def add_event(self, kind: str, severity: str, detail: str, at_s: float) -> Event:
        self._seq += 1
        event = Event(
            event_id=f"evt-{self._seq:06d}",
            at_s=at_s,
            kind=kind,
            severity=severity,
            detail=detail,
        )
        self._events.append(event)
        if len(self._events) > 200:
            self._events.pop(0)
        return event

    def _routes(self) -> None:
        app = self._app

        @app.get("/")
        async def index() -> FileResponse:
            return FileResponse(GCS_DIR / "index.html")

        @app.get("/app.js")
        async def app_js() -> FileResponse:
            return FileResponse(GCS_DIR / "app.js", media_type="application/javascript")

        @app.get("/style.css")
        async def style() -> FileResponse:
            return FileResponse(GCS_DIR / "style.css", media_type="text/css")

        @app.get("/health")
        async def health() -> dict:
            return {
                "ok": True,
                "source_type": "SIMULATED",
                "subscribers": len(self._subscribers),
                "events": len(self._events),
            }

        @app.post("/command")
        async def command(cmd: Command) -> Ack:
            ack = self.sim.apply(cmd)
            self.add_event(
                "command",
                "INFO" if ack.accepted else "WARN",
                f"{cmd.kind.value}: {'accepted' if ack.accepted else 'rejected'} - {ack.reason}",
                ack.at_s,
            )
            await self._broadcast({"type": "event", "event": self._events[-1].model_dump()})
            return ack

        @app.post("/link")
        async def link(payload: dict) -> JSONResponse:
            state = str(payload.get("state", "CONNECTED")).upper()
            self.sim.set_link(state)
            self.add_event("link", "WARN", f"simulated link set to {state}", time.time())
            return JSONResponse({"ok": True, "state": state})

        @app.websocket("/ws")
        async def ws(websocket: WebSocket) -> None:
            await websocket.accept()
            self._subscribers.add(websocket)
            try:
                while True:
                    msg = await websocket.receive_text()
                    if msg == "ping":
                        await websocket.send_text("pong")
            except WebSocketDisconnect:
                pass
            finally:
                self._subscribers.discard(websocket)

    async def _broadcast(self, payload: dict) -> None:
        import json

        text = json.dumps(payload, default=str)
        for ws in list(self._subscribers):
            try:
                await ws.send_text(text)
            except Exception:
                self._subscribers.discard(ws)

    async def _loop(self) -> None:
        dt = 1.0 / self.tick_hz
        while True:
            now = time.time() - self._started_at
            self.sim.step(dt, now)
            telemetry: Telemetry = self.sim.telemetry(now)
            await self._broadcast({"type": "telemetry", "telemetry": telemetry.model_dump()})
            drain = getattr(self.sim, "drain_events", None)
            if callable(drain):
                for event in drain():
                    await self._broadcast({"type": "event", "event": event.model_dump()})
            await asyncio.sleep(dt)

    async def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
