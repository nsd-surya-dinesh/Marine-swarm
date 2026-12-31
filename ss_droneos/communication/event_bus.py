"""Bounded, synchronous, deterministic event bus.

Dispatch order is subscription order and handlers run on the publishing
thread.  A raising handler is isolated: its error is recorded and the remaining
handlers still receive the event.  The bus never raises because of a handler.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Callable

from ss_droneos.sdk.contracts import EventEnvelope

Handler = Callable[[EventEnvelope], None]


class DeliveryError(RuntimeError):
    """Raised only for malformed bus input, never for handler exceptions."""


@dataclass(frozen=True)
class HandlerError:
    """Record of an isolated handler failure."""

    topic: str
    handler: str
    error: str


class EventBus:
    """Publish/subscribe with bounded history and isolated handlers."""

    def __init__(self, max_history: int = 256) -> None:
        if max_history < 1:
            raise ValueError("max_history must be >= 1")
        self._max_history = max_history
        self._handlers: dict[str, list[Handler]] = {}
        self._history: deque[tuple[str, EventEnvelope]] = deque(maxlen=max_history)
        self._errors: list[HandlerError] = []

    @property
    def max_history(self) -> int:
        return self._max_history

    def subscribe(self, topic: str, handler: Handler) -> Handler:
        """Subscribe ``handler`` to ``topic``; order of subscription is kept."""
        key = str(topic)
        if not callable(handler):
            raise DeliveryError("handler must be callable")
        self._handlers.setdefault(key, []).append(handler)
        return handler

    def unsubscribe(self, topic: str, handler: Handler) -> bool:
        """Remove one subscription.  Returns True if something was removed."""
        handlers = self._handlers.get(str(topic))
        if not handlers:
            return False
        for index, candidate in enumerate(handlers):
            if candidate is handler:
                handlers.pop(index)
                if not handlers:
                    self._handlers.pop(str(topic), None)
                return True
        return False

    def publish(self, topic: str, event: EventEnvelope) -> int:
        """Dispatch ``event`` synchronously; return successful delivery count.

        The event is recorded in history *before* dispatch so delivery order is
        deterministic even if a handler inspects history.
        """
        if not isinstance(event, EventEnvelope):
            raise DeliveryError("event must be an EventEnvelope")
        key = str(topic)
        self._history.append((key, event))

        delivered = 0
        for handler in tuple(self._handlers.get(key, ())):
            try:
                handler(event)
            except Exception as exc:  # handler isolation: core must survive
                self._errors.append(
                    HandlerError(
                        topic=key,
                        handler=getattr(handler, "__name__", repr(handler)),
                        error=f"{type(exc).__name__}: {exc}",
                    )
                )
            else:
                delivered += 1
        return delivered

    def handlers(self, topic: str) -> tuple[Handler, ...]:
        return tuple(self._handlers.get(str(topic), ()))

    def history(self, topic: str | None = None) -> tuple[tuple[str, EventEnvelope], ...]:
        if topic is None:
            return tuple(self._history)
        key = str(topic)
        return tuple(item for item in self._history if item[0] == key)

    def clear_history(self) -> None:
        self._history.clear()

    def handler_errors(self) -> tuple[HandlerError, ...]:
        return tuple(self._errors)

    def clear_errors(self) -> None:
        self._errors.clear()

    def __len__(self) -> int:
        return len(self._history)
