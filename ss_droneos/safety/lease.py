"""Bounded command-ownership lease for the single command gateway.

Exactly one command source may hold the lease at a time. A stale lease is
auto-released before any decision, so a different source may take over only
after expiry (or an explicit release/suspend). The clock is injectable, which
makes lease expiry deterministic in tests without touching any frozen module.

This is a software authority model; it grants no hardware privilege.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Callable, Optional

from ..sdk.contracts import CommandSource

__all__ = ["CommandLease", "LeaseManager", "PRIVILEGED_SOURCES"]

PRIVILEGED_SOURCES = frozenset({CommandSource.LOCAL, CommandSource.SYSTEM})


@dataclass(frozen=True)
class CommandLease:
    """Immutable lease record held by one command source."""

    owner: CommandSource
    token: str
    expires_at: float

    def is_expired(self, now_s: float) -> bool:
        """Expiry is inclusive: at ``expires_at`` the lease is already stale."""
        return now_s >= self.expires_at


class LeaseManager:
    """Owns the single lease and decides who may issue controlled commands."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] | None = None,
        lease_s: float = 5.0,
    ) -> None:
        self._clock = clock or time.time
        self.lease_s = max(0.0, float(lease_s))
        self._lease: Optional[CommandLease] = None
        self._suspended = False

    # -- clock / state -----------------------------------------------------

    def _now(self) -> float:
        try:
            return float(self._clock())
        except Exception:
            return time.time()

    def _refresh(self, now_s: float | None = None) -> bool:
        """Auto-release a stale lease. Return True when one was released."""
        now = self._now() if now_s is None else float(now_s)
        if self._lease is not None and self._lease.is_expired(now):
            self._lease = None
            return True
        return False

    # -- public API --------------------------------------------------------

    def owner(self, now_s: float | None = None) -> Optional[CommandSource]:
        self._refresh(now_s)
        return self._lease.owner if self._lease is not None else None

    def token(self, now_s: float | None = None) -> Optional[str]:
        self._refresh(now_s)
        return self._lease.token if self._lease is not None else None

    def active(self, now_s: float | None = None) -> bool:
        return self.owner(now_s) is not None

    def allows(self, source: CommandSource, now_s: float | None = None) -> bool:
        """True when ``source`` is the sole owner or no owner is currently held."""
        self._refresh(now_s)
        return self._lease is None or self._lease.owner == source

    def claim(self, source: CommandSource, now_s: float | None = None) -> bool:
        """Claim the lease for ``source``; returns False if another owner is active."""
        now = self._now() if now_s is None else float(now_s)
        self._refresh(now)
        if self._lease is not None and self._lease.owner != source:
            return False
        self._lease = CommandLease(
            owner=source,
            token=uuid.uuid4().hex,
            expires_at=now + self.lease_s,
        )
        self._suspended = False
        return True

    def renew(self, source: CommandSource, now_s: float | None = None) -> bool:
        """Refresh expiry for the current owner only."""
        now = self._now() if now_s is None else float(now_s)
        self._refresh(now)
        if self._lease is None or self._lease.owner != source:
            return False
        self._lease = CommandLease(
            owner=source,
            token=self._lease.token,
            expires_at=now + self.lease_s,
        )
        return True

    def release(
        self,
        source: CommandSource | None = None,
        now_s: float | None = None,
        *,
        force: bool = False,
    ) -> bool:
        """Release the lease. LOCAL/SYSTEM (or ``force``) may release any lease."""
        self._refresh(now_s)
        if self._lease is None:
            return False
        privileged = source in PRIVILEGED_SOURCES if source is not None else force
        if force or source == self._lease.owner or privileged:
            self._lease = None
            return True
        return False

    def suspend(self, now_s: float | None = None) -> bool:
        """Release the lease and mark it suspended (link-loss failsafe)."""
        self._refresh(now_s)
        had_lease = self._lease is not None
        self._lease = None
        self._suspended = True
        return had_lease

    def resume(self) -> None:
        """Clear the suspended flag; ownership stays empty until an explicit claim."""
        self._suspended = False

    @property
    def suspended(self) -> bool:
        return self._suspended

    def info(self, now_s: float | None = None) -> dict:
        """Small, JSON-friendly snapshot for audit detail."""
        self._refresh(now_s)
        if self._lease is None:
            return {"owner": None, "token": None, "expires_at": 0.0, "suspended": self._suspended}
        return {
            "owner": self._lease.owner.value,
            "token": self._lease.token,
            "expires_at": self._lease.expires_at,
            "suspended": self._suspended,
        }
