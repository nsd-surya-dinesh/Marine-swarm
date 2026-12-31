"""Emergency-stop latch and post-ESTOP reset restriction.

ESTOP has absolute precedence: it is admitted from any valid command source,
independent of lease ownership, expiry, link state or permission grants. Once
latched, only LOCAL/SYSTEM may clear it with a reset command. This is a
software state machine; no hardware safety circuit is implied.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Optional

from ..sdk.contracts import CommandSource

__all__ = ["EstopLatch", "ESTOP_RESET_SOURCES"]

ESTOP_RESET_SOURCES = frozenset({CommandSource.LOCAL, CommandSource.SYSTEM})


@dataclass(frozen=True)
class EstopRecord:
    source: CommandSource
    command_id: str
    at_s: float


class EstopLatch:
    """Latches an emergency stop and gates who may clear it."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.time
        self._record: Optional[EstopRecord] = None

    def _now(self) -> float:
        try:
            return float(self._clock())
        except Exception:
            return time.time()

    @property
    def active(self) -> bool:
        return self._record is not None

    @property
    def record(self) -> Optional[EstopRecord]:
        return self._record

    def engage(self, source: CommandSource, command_id: str, now_s: float | None = None) -> EstopRecord:
        now = self._now() if now_s is None else float(now_s)
        self._record = EstopRecord(source=source, command_id=command_id, at_s=now)
        return self._record

    @staticmethod
    def reset_allowed(source: CommandSource) -> bool:
        return source in ESTOP_RESET_SOURCES

    def clear(self, source: CommandSource) -> bool:
        """Clear the latch only for LOCAL/SYSTEM; otherwise leave it latched."""
        if not self.active or not self.reset_allowed(source):
            return False
        self._record = None
        return True

    def snapshot(self) -> dict:
        if self._record is None:
            return {"active": False, "source": None, "command_id": None, "at_s": 0.0}
        return {
            "active": True,
            "source": self._record.source.value,
            "command_id": self._record.command_id,
            "at_s": self._record.at_s,
        }
