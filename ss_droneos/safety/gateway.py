"""Single command gateway — the only object permitted to call a command handler.

Every operator, mission, plugin and failsafe command enters through
``CommandGateway.apply``. The gateway is a *software* authority: it stamps the
trusted source, deduplicates by ``command_id``, enforces expiry, permissions,
a single bounded lease, absolute ESTOP precedence, the post-ESTOP reset
restriction, propulsion mutual exclusion and policy-driven transition
authorization, then stamps an HMAC-SHA256 approval token on the source-stamped
copy and calls the injected ``CommandHandler`` exactly once. Every decision is
emitted as a frozen-contract ``EventEnvelope`` through a duck-typed bus.

Design invariants (see ``runs/safety_arbitration_A5.md`` and the master
architecture):

* exactly one lease owner at a time; stale leases are released before any
  decision, so a different source may take over only after expiry;
* ESTOP is admitted from any valid source regardless of lease, expiry, link,
  permission or telemetry, but is still deduplicated by ``command_id``;
* after ESTOP only LOCAL/SYSTEM may reset (the default policy also restricts
  resets to those sources at all times);
* telemetry errors/staleness **fail closed** — unlike the hackathon arbiter,
  a telemetry exception is never treated as "skip the safety check";
* link loss releases/suspends the lease and blocks controlled commands until
  an explicit re-claim;
* plugins have no bypass: they are an ordinary permission principal;
* caller-supplied payload booleans (``transition_authorized``, etc.) never
  grant authority: transitions require an explicit ``TRANSITION`` grant or a
  trusted LOCAL/SYSTEM source with a valid gateway approval token;
* every command reaching the handler carries ``payload["__ssd_approval"]``,
  an HMAC-SHA256 token over the canonical source-stamped fields, verifiable
  with the bound method ``verify_approval``.

No physical flight, propeller inhibit, clutch engagement or hardware arming
is implemented or claimed. See ``faults.SOFTWARE_ONLY_NOTE``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from enum import Enum
from typing import Any, Callable, Iterable, Optional

from ..sdk.contracts import (
    AckEnvelope,
    AckStatus,
    CommandEnvelope,
    CommandSource,
    DomainKind,
    DomainMode,
    EventEnvelope,
)
from ..security.permissions import (
    DEFAULT_GRANTS,
    TRANSITION_KIND,
    PermissionPolicy,
    plugin_principal,
)
from .estop import ESTOP_RESET_SOURCES, EstopLatch
from .faults import (
    PROPULSION_EPS_RPM,
    Reason,
    SOFTWARE_ONLY_NOTE,
)
from .lease import LeaseManager

__all__ = [
    "APPROVAL_TOKEN_KEY",
    "CommandKind",
    "CommandGateway",
    "SUPPORTED_KINDS",
    "CONTROLLED_KINDS",
    "MODE_KINDS",
    "SOFTWARE_ONLY_NOTE",
]


class CommandKind(str, Enum):
    """Kinds this gateway understands.

    This is a local validation vocabulary, not a replacement for any frozen
    contract: ``CommandEnvelope.kind`` remains a plain ``str`` and is matched
    against these values.
    """

    ARM = "ARM"
    DISARM = "DISARM"
    GROUND_MODE = "GROUND_MODE"
    FLIGHT_MODE = "FLIGHT_MODE"
    EMERGENCY_STOP = "EMERGENCY_STOP"
    RESET_SIMULATION = "RESET_SIMULATION"


SUPPORTED_KINDS = frozenset(k.value for k in CommandKind)
CONTROLLED_KINDS = frozenset(
    {
        CommandKind.ARM.value,
        CommandKind.DISARM.value,
        CommandKind.GROUND_MODE.value,
        CommandKind.FLIGHT_MODE.value,
    }
)
MODE_KINDS = frozenset(
    {CommandKind.GROUND_MODE.value, CommandKind.FLIGHT_MODE.value}
)
ESTOP_KIND = CommandKind.EMERGENCY_STOP.value
RESET_KIND = CommandKind.RESET_SIMULATION.value

APPROVAL_TOKEN_KEY = "__ssd_approval"
"""Payload key carrying the gateway's HMAC-SHA256 approval token (hex digest)."""
_APPROVAL_TOKEN_HEX_LEN = 64
_TRUSTED_APPROVAL_SOURCES = frozenset({CommandSource.LOCAL, CommandSource.SYSTEM})

_LINK_LOSS_STATES = frozenset({"LOST", "DISCONNECTED", "DEGRADED"})
_LINK_RESTORE_STATES = frozenset({"CONNECTED", "CONNECTING"})
_LINK_EVENT_PREFIXES = ("link", "connection")


class CommandGateway:
    """The sole admission point for commands to a vehicle adapter."""

    def __init__(
        self,
        handler: Any = None,
        *,
        bus: Any | None = None,
        telemetry_fn: Callable[[], Any] | None = None,
        policy: PermissionPolicy | None = None,
        clock: Callable[[], float] | None = None,
        lease_s: float = 5.0,
        stale_after_s: float = 2.0,
        max_seen: int = 1024,
        approval_secret: bytes | None = None,
        extra_command_kinds: Iterable[str] = (),
        domain_safety_hook: Callable[[str, Any], Optional[str]] | None = None,
    ) -> None:
        """Create the single command admission authority.

        ``extra_command_kinds`` lets a domain composition root register
        additional command vocabulary without editing this universal module;
        reserved core kinds cannot be overridden and new kinds still pass the
        same deny-by-default permission policy, lease, ESTOP and HMAC approval
        checks. ``domain_safety_hook(kind, telemetry)`` may return a rejection
        reason string for domain-specific interlocks; it is additional to, and
        can never weaken, the built-in safety checks.
        """
        if approval_secret is None:
            self._approval_secret = secrets.token_bytes(32)
        elif isinstance(approval_secret, (bytes, bytearray)) and len(approval_secret) > 0:
            self._approval_secret = bytes(approval_secret)
        else:
            raise ValueError("approval_secret must be non-empty bytes or None")
        self._handler = handler
        self._bus = bus
        self._telemetry_fn = telemetry_fn
        self._policy = policy if policy is not None else PermissionPolicy(DEFAULT_GRANTS)
        self._clock = clock or time.time
        self._lease = LeaseManager(clock=self._clock, lease_s=lease_s)
        self._estop = EstopLatch(clock=self._clock)
        self._stale_after_s = max(0.0, float(stale_after_s))
        self._max_seen = max(1, int(max_seen))
        self._seen: dict[str, float] = {}
        self._link_lost = False
        self._seq = 0
        self._events: list[EventEnvelope] = []
        extra = frozenset(str(kind) for kind in extra_command_kinds)
        if any(
            not kind.isidentifier() or not kind.isupper() or kind in SUPPORTED_KINDS
            for kind in extra
        ):
            raise ValueError("extra_command_kinds must be new uppercase identifiers")
        self._extra_kinds = extra
        self._supported_kinds = frozenset(SUPPORTED_KINDS) | extra
        self._domain_safety_hook = domain_safety_hook

    @property
    def supported_kinds(self) -> frozenset[str]:
        """Core command kinds plus any domain-registered extensions."""
        return self._supported_kinds

    # -- time helpers ------------------------------------------------------

    def _now(self) -> float:
        try:
            return float(self._clock())
        except Exception:
            return time.time()

    # -- public inspection -------------------------------------------------

    def owner(self) -> Optional[CommandSource]:
        return self._lease.owner(self._now())

    def estop_active(self) -> bool:
        return self._estop.active

    def link_lost(self) -> bool:
        return self._link_lost

    def seen_count(self) -> int:
        return len(self._seen)

    def emitted_events(self) -> tuple[EventEnvelope, ...]:
        return tuple(self._events)

    def verify_approval(self, cmd: CommandEnvelope) -> bool:
        """Verify the HMAC-SHA256 approval token stamped by this gateway.

        Recomputes the digest over the canonical source-stamped fields of
        ``cmd`` (``__ssd_approval`` excluded from payload) and compares it in
        constant time with ``hmac.compare_digest``. Intended to be bound as the
        ``approval_verifier`` for the vehicle adapter (A3) and integration root
        (A0). Returns ``False`` for unsigned, forged, tampered or malformed
        envelopes; never raises.
        """
        try:
            payload = getattr(cmd, "payload", None)
            if not isinstance(payload, dict) or APPROVAL_TOKEN_KEY not in payload:
                return False
            raw_kind = getattr(cmd, "kind", None)
            kind = str(getattr(raw_kind, "value", raw_kind) or "")
            canonical = self._canonical_approval(
                command_id=str(getattr(cmd, "command_id", "") or ""),
                kind=kind,
                source=self._source(getattr(cmd, "source", None)),
                target_vehicle_id=str(getattr(cmd, "target_vehicle_id", "") or ""),
                target_domain=getattr(cmd, "target_domain", DomainKind.UNKNOWN),
                issued_at=float(getattr(cmd, "issued_at", 0.0) or 0.0),
                expires_at=float(getattr(cmd, "expires_at", 0.0) or 0.0),
                payload=payload,
            )
            return self._approval_matches(canonical, payload[APPROVAL_TOKEN_KEY])
        except (TypeError, ValueError, AttributeError, OverflowError):
            return False

    @property
    def policy(self) -> PermissionPolicy:
        return self._policy

    # -- link-loss failsafe -------------------------------------------------

    def on_link_loss(self, detail: str = "") -> None:
        """Release/suspend the lease and block controlled commands.

        ESTOP and LOCAL/SYSTEM RESET remain admitted. Reacquisition requires a
        new command from a source that finds no active owner.
        """
        had_owner = self._lease.suspend(self._now())
        self._link_lost = True
        self._emit(
            kind="safety.link.lost",
            severity="WARN",
            source=CommandSource.SYSTEM,
            detail=detail or "link lost; command lease suspended",
            at_s=self._now(),
            extra={"released_owner": had_owner},
        )

    def on_link_restored(self, detail: str = "") -> None:
        """Clear the link-lost flag; ownership stays empty until re-claimed."""
        self._link_lost = False
        self._lease.resume()
        self._emit(
            kind="safety.link.restored",
            severity="INFO",
            source=CommandSource.SYSTEM,
            detail=detail or "link restored; control must be re-claimed",
            at_s=self._now(),
        )

    def on_link_state(self, state: str, detail: str = "") -> None:
        """Convenience adapter for a link-state string from any transport."""
        value = str(getattr(state, "value", state)).upper()
        if value in _LINK_LOSS_STATES:
            self.on_link_loss(detail)
        elif value in _LINK_RESTORE_STATES:
            self.on_link_restored(detail)

    def handle_event(self, event: Any) -> None:
        """Duck-typed bus subscriber for link events (no A1/A2 import)."""
        kind = str(getattr(event, "kind", "")).lower()
        if not any(kind.startswith(prefix) for prefix in _LINK_EVENT_PREFIXES):
            return
        detail = str(getattr(event, "detail", ""))
        if "lost" in kind or "lost" in detail.lower():
            self.on_link_loss(detail)
        elif "restor" in kind or "connect" in kind:
            self.on_link_restored(detail)

    # Naming aliases used by different transports; all share one implementation.
    on_link_event = handle_event
    handle_link_event = handle_event
    notify_link_loss = on_link_loss

    # -- main ingress ------------------------------------------------------

    def apply(
        self,
        cmd: CommandEnvelope,
        *,
        source: CommandSource | str | None = None,
        plugin_id: str | None = None,
    ) -> AckEnvelope:
        """Admit one command. Never raises for an expected rejection.

        ``source`` is the authoritative ingress source stamped by a trusted
        adapter. When omitted, ``cmd.source`` is used. ``plugin_id`` (also
        accepted from ``cmd.payload``) selects a plugin permission principal;
        plugins receive no implicit authority.
        """
        now = self._now()
        cid = str(getattr(cmd, "command_id", "") or "")
        raw_kind = getattr(cmd, "kind", None)
        kind = str(getattr(raw_kind, "value", raw_kind) or "")
        if kind == "RESET":  # tolerated alias used by the AeroMesh adapter
            kind = RESET_KIND

        # 1. Source validation (frozen CommandSource vocabulary only).
        raw_source = source if source is not None else getattr(cmd, "source", None)
        try:
            src = self._source(raw_source)
        except (ValueError, TypeError):
            return self._reject(
                cid,
                Reason.UNSUPPORTED_SOURCE,
                now,
                CommandSource.SYSTEM,
                f"unsupported source {raw_source!r}",
                kind=kind,
            )

        # Plugin identity is accepted from the explicit argument or the payload.
        if plugin_id is None:
            plugin_id = str((getattr(cmd, "payload", {}) or {}).get("plugin_id", "") or "") or None
        principal = plugin_principal(plugin_id) if plugin_id else src.value

        # 2. Replay protection: the first command to reach a handler wins.
        if cid in self._seen:
            return self._reject(
                cid, Reason.DUPLICATE_COMMAND_ID, now, src,
                f"command_id {cid!r} already processed", kind=kind,
                principal=principal,
            )

        # 3. Unknown/unsupported command kinds are explicitly acknowledged.
        if kind not in self._supported_kinds:
            return self._reject(
                cid, Reason.UNSUPPORTED_COMMAND, now, src,
                f"unsupported command kind {raw_kind!r}", kind=kind,
                principal=principal,
            )

        # 4. ESTOP: absolute precedence from any valid source. It bypasses
        #    lease, expiry, link, permission and telemetry, but not dedup.
        if kind == ESTOP_KIND:
            return self._estop_path(cmd, src, cid, kind, principal, now)

        # 5. Expiry (fail closed).
        expires_at = float(getattr(cmd, "expires_at", 0.0) or 0.0)
        if expires_at > 0 and now > expires_at:
            return self._reject(
                cid, Reason.COMMAND_EXPIRED, now, src,
                f"command expired at {expires_at:.3f}s (now {now:.3f}s)",
                kind=kind, principal=principal,
            )

        # 6. Permission check — deny by default, no plugin bypass.
        allowed, denial = self._policy.check(principal, kind)
        if not allowed:
            return self._reject(
                cid, Reason.PERMISSION_DENIED, now, src, denial,
                kind=kind, principal=principal,
            )

        # 7. RESET after ESTOP: only LOCAL/SYSTEM may clear the latch. The
        #    default policy also denies RESET to GCS/plugin principals.
        if kind == RESET_KIND and self._estop.active and src not in ESTOP_RESET_SOURCES:
            return self._reject(
                cid, Reason.SOURCE_NOT_AUTHORIZED, now, src,
                "only LOCAL/SYSTEM may reset after EMERGENCY_STOP",
                kind=kind, principal=principal,
            )

        # 8. A latched ESTOP is the dominant safety state: it blocks all
        #    non-RESET commands ahead of link loss so operators see the reason
        #    that actually requires action (RESET), not a secondary link gate.
        if self._estop.active and kind != RESET_KIND:
            return self._reject(
                cid, Reason.EMERGENCY_STOP_ACTIVE, now, src,
                "EMERGENCY_STOP is latched; RESET required",
                kind=kind, principal=principal,
            )

        # 9. Link loss blocks everything except ESTOP (handled) and RESET.
        if self._link_lost and kind != RESET_KIND:
            return self._reject(
                cid, Reason.LINK_LOST, now, src,
                "link lost; re-claim control before issuing commands",
                kind=kind, principal=principal,
            )

        # 10. Single-owner lease for controlled commands.
        if kind in CONTROLLED_KINDS and not self._lease.allows(src, now):
            return self._reject(
                cid, Reason.NOT_CONTROL_OWNER, now, src,
                f"{self._lease.owner(now)} holds the command lease",
                kind=kind, principal=principal,
            )

        # 11. Telemetry: exceptions and staleness fail closed. No safety check
        #     is ever silently skipped because telemetry was unavailable.
        telemetry: Any = None
        if self._telemetry_fn is not None:
            telemetry, telemetry_error = self._read_telemetry(now)
            if telemetry_error is not None:
                reason = (
                    Reason.STALE_TELEMETRY
                    if telemetry_error.startswith("STALE_TELEMETRY")
                    else Reason.TELEMETRY_UNAVAILABLE
                )
                return self._reject(
                    cid, reason, now, src, telemetry_error,
                    kind=kind, principal=principal,
                )
        elif kind in MODE_KINDS:
            return self._reject(
                cid, Reason.TELEMETRY_UNAVAILABLE, now, src,
                "no telemetry source configured; propulsion gate cannot be evaluated",
                kind=kind, principal=principal,
            )

        # 12. Mode changes require transition authorization and must never
        #     enable air and land propulsion simultaneously.
        if kind in MODE_KINDS:
            if not self._transition_authorized(cmd, src, principal, plugin_id, kind, now):
                return self._reject(
                    cid, Reason.TRANSITION_NOT_AUTHORIZED, now, src,
                    f"transition to {kind} is not authorized",
                    kind=kind, principal=principal,
                )
            try:
                mutex_reason = self._propulsion_gate_reason(kind, telemetry)
            except Exception as exc:  # noqa: BLE001 - fail closed on any telemetry fault
                return self._reject(
                    cid, Reason.TELEMETRY_UNAVAILABLE, now, src,
                    f"propulsion gate telemetry evaluation failed: "
                    f"{type(exc).__name__}: {exc}",
                    kind=kind, principal=principal,
                )
            if mutex_reason is not None:
                return self._reject(
                    cid, mutex_reason, now, src,
                    self._mutex_detail(mutex_reason, kind),
                    kind=kind, principal=principal,
                )

        # 12b. Optional additive domain safety interlock (fail closed).
        if self._domain_safety_hook is not None:
            try:
                hook_reason = self._domain_safety_hook(kind, telemetry)
            except Exception as exc:  # noqa: BLE001 - fail closed on hook fault
                return self._reject(
                    cid, Reason.TELEMETRY_UNAVAILABLE, now, src,
                    f"domain safety hook failed: {type(exc).__name__}: {exc}",
                    kind=kind, principal=principal,
                )
            if hook_reason is not None:
                return self._reject(
                    cid, Reason.DOMAIN_SAFETY_REJECTED, now, src,
                    str(hook_reason), kind=kind, principal=principal,
                )

        # 13. The gateway is the only caller of the injected handler. The
        #     handler receives the source-stamped copy, never the caller's
        #     potentially forged envelope.
        stamped = self._stamp_command(cmd, src, principal, plugin_id, now, kind)
        try:
            handler_ack = self._handler.handle_command(stamped)
        except Exception as exc:
            return self._reject(
                cid, Reason.HANDLER_ERROR, now, src,
                f"command handler raised {type(exc).__name__}: {exc}",
                kind=kind, principal=principal,
            )
        if handler_ack is None:
            return self._reject(
                cid, Reason.HANDLER_ERROR, now, src,
                "command handler returned no acknowledgement",
                kind=kind, principal=principal,
            )

        # Record the command as processed now that it reached the handler.
        self._remember(cid, now)
        ack = self._stamp_ack(handler_ack, src, now, cid)
        accepted = bool(ack.accepted)

        if accepted:
            if kind in CONTROLLED_KINDS:
                if self._lease.owner(now) is None:
                    self._lease.claim(src, now)
                else:
                    self._lease.renew(src, now)
            elif kind == RESET_KIND:
                self._estop.clear(src)
                self._emit(
                    kind="safety.estop.cleared", severity="INFO", source=src,
                    detail=f"reset {cid} cleared EMERGENCY_STOP", at_s=now,
                    extra={"command_id": cid},
                )

        self._emit(
            kind="command.gateway.accepted" if accepted else "command.gateway.rejected",
            severity="INFO" if accepted else "WARN",
            source=src,
            detail=self._detail(
                cid, kind, src, principal, plugin_id, ack.status.value, ack.reason, now
            ),
            at_s=now,
            extra={
                "command_id": cid, "kind": kind, "accepted": accepted,
                "status": ack.status.value, "reason": ack.reason,
                "owner": self._lease.owner(now).value if self._lease.owner(now) else None,
                "estop": self._estop.active, "principal": principal,
            },
        )
        return ack

    # Convenience aliases; all roads lead to ``apply``.
    submit = apply
    receive = apply

    # -- individual paths --------------------------------------------------

    def _estop_path(
        self,
        cmd: CommandEnvelope,
        src: CommandSource,
        cid: str,
        kind: str,
        principal: str,
        now: float,
    ) -> AckEnvelope:
        stamped = self._stamp_command(cmd, src, principal, None, now, kind)
        try:
            handler_ack = self._handler.handle_command(stamped)
        except Exception as exc:
            return self._reject(
                cid, Reason.HANDLER_ERROR, now, src,
                f"command handler raised {type(exc).__name__}: {exc}",
                kind=kind, principal=principal,
            )
        if handler_ack is None:
            return self._reject(
                cid, Reason.HANDLER_ERROR, now, src,
                "command handler returned no acknowledgement",
                kind=kind, principal=principal,
            )
        self._remember(cid, now)
        ack = self._stamp_ack(handler_ack, src, now, cid)
        if ack.accepted:
            self._estop.engage(src, cid, now)
        self._emit(
            kind="safety.estop.engaged" if ack.accepted else "command.gateway.rejected",
            severity="CRITICAL" if ack.accepted else "WARN",
            source=src,
            detail=self._detail(
                cid, kind, src, principal, None, ack.status.value, ack.reason, now
            ),
            at_s=now,
            extra={
                "command_id": cid, "kind": kind, "accepted": bool(ack.accepted),
                "reason": ack.reason, "principal": principal,
            },
        )
        return ack

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _source(value: object) -> CommandSource:
        if isinstance(value, CommandSource):
            return value
        return CommandSource(str(getattr(value, "value", value)))

    def _remember(self, cid: str, now: float) -> None:
        self._seen[cid] = now
        while len(self._seen) > self._max_seen:
            self._seen.pop(next(iter(self._seen)))

    @staticmethod
    def _canonical_approval(
        *,
        command_id: str,
        kind: str,
        source: Any,
        target_vehicle_id: str,
        target_domain: Any,
        issued_at: float,
        expires_at: float,
        payload: dict[str, Any],
    ) -> bytes:
        """Canonical UTF-8 bytes signed by the gateway approval HMAC.

        Covers exactly the frozen command fields plus the stamped payload
        (excluding ``__ssd_approval``). ``sort_keys`` and compact separators
        make the encoding deterministic across dict insertion orders.
        """
        canonical = {
            "command_id": str(command_id),
            "kind": str(kind),
            "source": str(getattr(source, "value", source)),
            "target_vehicle_id": str(target_vehicle_id),
            "target_domain": str(getattr(target_domain, "value", target_domain)),
            "issued_at": float(issued_at),
            "expires_at": float(expires_at),
            "payload": {k: v for k, v in payload.items() if k != APPROVAL_TOKEN_KEY},
        }
        return json.dumps(
            canonical, sort_keys=True, separators=(",", ":"), default=str
        ).encode("utf-8")

    def _approval_token(self, canonical: bytes) -> str:
        return hmac.new(self._approval_secret, canonical, hashlib.sha256).hexdigest()

    def _approval_matches(self, canonical: bytes, token: Any) -> bool:
        if not isinstance(token, str) or len(token) != _APPROVAL_TOKEN_HEX_LEN:
            return False
        expected = self._approval_token(canonical)
        try:
            return hmac.compare_digest(expected, token)
        except TypeError:  # non-ASCII token cannot be constant-time compared
            return False

    def _stamped_approval_fields(
        self,
        cmd: CommandEnvelope,
        src: CommandSource,
        plugin_id: str | None,
        now: float,
        kind: str,
    ) -> tuple[dict[str, Any], bytes]:
        """Return the stamped payload copy and its canonical approval bytes.

        Shared by ``_stamp_command`` and pre-approval checks so the exact same
        canonical fields are signed and verified. The caller's command payload
        is never mutated.
        """
        payload = dict(getattr(cmd, "payload", {}) or {})
        if plugin_id is None:
            plugin_id = str(payload.get("plugin_id", "") or "") or None
        if plugin_id:
            payload["plugin_id"] = plugin_id
        owner = self._lease.owner(now)
        payload["gateway_owner"] = owner.value if owner else None
        canonical = self._canonical_approval(
            command_id=str(getattr(cmd, "command_id", "") or ""),
            kind=kind,
            source=src,
            target_vehicle_id=str(getattr(cmd, "target_vehicle_id", "") or ""),
            target_domain=getattr(cmd, "target_domain", DomainKind.UNKNOWN),
            issued_at=float(getattr(cmd, "issued_at", now) or 0.0),
            expires_at=float(getattr(cmd, "expires_at", 0.0) or 0.0),
            payload=payload,
        )
        return payload, canonical

    def _stamp_command(
        self,
        cmd: CommandEnvelope,
        src: CommandSource,
        principal: str,
        plugin_id: str | None,
        now: float,
        kind: str,
    ) -> CommandEnvelope:
        payload, canonical = self._stamped_approval_fields(
            cmd, src, plugin_id, now, kind
        )
        payload[APPROVAL_TOKEN_KEY] = self._approval_token(canonical)
        return CommandEnvelope(
            command_id=str(getattr(cmd, "command_id", "") or ""),
            kind=kind,
            source=src,
            target_vehicle_id=str(getattr(cmd, "target_vehicle_id", "") or ""),
            target_domain=getattr(cmd, "target_domain", DomainKind.UNKNOWN),
            issued_at=float(getattr(cmd, "issued_at", now) or 0.0),
            expires_at=float(getattr(cmd, "expires_at", 0.0) or 0.0),
            payload=payload,
        )

    @staticmethod
    def _stamp_ack(
        handler_ack: Any, src: CommandSource, now: float, cid: str
    ) -> AckEnvelope:
        accepted = bool(getattr(handler_ack, "accepted", False))
        status = getattr(handler_ack, "status", None)
        if status is None:
            status = AckStatus.ACCEPTED if accepted else AckStatus.REJECTED
        return AckEnvelope(
            command_id=str(getattr(handler_ack, "command_id", cid) or cid),
            accepted=accepted,
            status=status,
            at_s=float(getattr(handler_ack, "at_s", now) or now),
            reason=str(getattr(handler_ack, "reason", "") or ""),
            source=src,
        )

    def _read_telemetry(self, now: float) -> tuple[Any | None, str | None]:
        """Return ``(telemetry, error)``. Any exception is fail-closed."""
        try:
            telemetry = self._telemetry_fn()
        except Exception as exc:  # noqa: BLE001 - deliberate fail-closed boundary
            return None, f"TELEMETRY_UNAVAILABLE: {type(exc).__name__}: {exc}"
        if telemetry is None:
            return None, "TELEMETRY_UNAVAILABLE: telemetry source returned None"
        try:
            timestamp = float(getattr(telemetry, "timestamp", 0.0) or 0.0)
        except Exception:  # noqa: BLE001 - a raising property is a telemetry fault
            return None, "TELEMETRY_UNAVAILABLE: telemetry timestamp is not readable"
        age = now - timestamp
        if age > self._stale_after_s or age < -self._stale_after_s:
            return None, f"STALE_TELEMETRY: telemetry is {age:.3f}s from now"
        return telemetry, None

    def _transition_authorized(
        self,
        cmd: CommandEnvelope,
        src: CommandSource,
        principal: str,
        plugin_id: str | None,
        kind: str,
        now: float,
    ) -> bool:
        """Authorize a mode transition without trusting caller payload flags.

        ``transition_authorized`` / ``transition_approved`` / ``authorized`` and
        any other caller-supplied booleans are untrusted payload data and are
        NEVER consulted. Authorization requires either:

        * an explicit ``TRANSITION`` grant for the effective principal in
          ``self._policy``; or
        * a trusted LOCAL/SYSTEM source whose command already carries a valid
          HMAC-SHA256 approval token from this gateway's authority (matching
          the canonical source-stamped fields and secret).
        """
        if kind not in MODE_KINDS:
            return False
        if self._policy.allows(principal, TRANSITION_KIND):
            return True
        if src not in _TRUSTED_APPROVAL_SOURCES:
            return False
        try:
            _, canonical = self._stamped_approval_fields(cmd, src, plugin_id, now, kind)
            token = (getattr(cmd, "payload", None) or {}).get(APPROVAL_TOKEN_KEY)
            return self._approval_matches(canonical, token)
        except (TypeError, ValueError, AttributeError, OverflowError):
            return False

    @staticmethod
    def _payload_flag(payload: dict, keys: tuple[str, ...], default: bool) -> bool:
        for key in keys:
            if key in payload:
                return bool(payload[key])
        return default

    @staticmethod
    def _mode_of(telemetry: Any) -> str:
        mode = getattr(telemetry, "operating_mode", DomainMode.UNKNOWN)
        return str(getattr(mode, "value", mode))

    def _propulsion_gate_reason(self, kind: str, telemetry: Any) -> Optional[Reason]:
        """Software interlock: never allow both propulsion branches enabled."""
        mode_value = self._mode_of(telemetry)
        payload = dict(getattr(telemetry, "payload", {}) or {})
        air_on = self._payload_flag(
            payload,
            ("flight_propulsion_enabled", "flight_propulsion", "air_propulsion_enabled"),
            mode_value == DomainMode.AIR.value,
        )
        land_on = self._payload_flag(
            payload,
            ("ground_propulsion_enabled", "ground_propulsion", "land_propulsion_enabled"),
            mode_value in (DomainMode.LAND.value, DomainMode.TERRAIN.value),
        )
        if air_on and land_on:
            return Reason.PROPULSION_MUTEX

        rpms = tuple(float(x) for x in (getattr(telemetry, "motor_rpms", ()) or ()))
        states = tuple(
            str(getattr(state, "value", state))
            for state in (getattr(telemetry, "motor_states", ()) or ())
        )
        spinning = any(rpm > PROPULSION_EPS_RPM for rpm in rpms)
        active_motor = any(
            state not in ("STOPPED", "IDLE", "UNKNOWN", "") for state in states
        )

        if kind == CommandKind.FLIGHT_MODE.value and land_on and (spinning or active_motor):
            return Reason.PROPULSION_NOT_STOPPED
        if kind == CommandKind.GROUND_MODE.value and air_on and (spinning or active_motor):
            return Reason.PROPULSION_NOT_STOPPED
        return None

    @staticmethod
    def _mutex_detail(reason: Reason, kind: str) -> str:
        if reason is Reason.PROPULSION_MUTEX:
            return "air and land propulsion must never be enabled simultaneously"
        branch = "ground" if kind == CommandKind.FLIGHT_MODE.value else "flight"
        return f"{branch} propulsion must be stopped before {kind}"

    # -- rejection + audit --------------------------------------------------

    def _reject(
        self,
        cid: str,
        reason: Reason,
        now: float,
        src: CommandSource,
        detail: str,
        *,
        kind: str = "",
        principal: str = "",
    ) -> AckEnvelope:
        reason_text = f"{reason.value}: {detail}" if detail else reason.value
        status = (
            AckStatus.UNSUPPORTED
            if reason is Reason.UNSUPPORTED_COMMAND
            else AckStatus.EXPIRED
            if reason is Reason.COMMAND_EXPIRED
            else AckStatus.REJECTED
        )
        self._emit(
            kind="command.gateway.rejected", severity="WARN", source=src,
            detail=self._detail(cid, kind, src, principal, None, status.value, reason_text, now),
            at_s=now,
            extra={
                "command_id": cid, "kind": kind, "accepted": False,
                "status": status.value, "reason": reason_text,
                "principal": principal,
            },
        )
        return AckEnvelope(
            command_id=cid, accepted=False, status=status,
            at_s=now, reason=reason_text, source=src,
        )

    @staticmethod
    def _detail(
        cid: str,
        kind: str,
        src: CommandSource,
        principal: str,
        plugin_id: str | None,
        status: str,
        reason: str,
        now: float,
    ) -> str:
        return json.dumps(
            {
                "command_id": cid, "kind": kind, "source": src.value,
                "principal": principal, "plugin_id": plugin_id,
                "status": status, "reason": reason, "at_s": now,
            },
            sort_keys=True,
            default=str,
        )

    def _emit(
        self,
        *,
        kind: str,
        severity: str,
        source: CommandSource,
        detail: str,
        at_s: float,
        extra: dict | None = None,
    ) -> None:
        self._seq += 1
        event = EventEnvelope(
            event_id=f"gateway-{self._seq:06d}",
            at_s=at_s,
            kind=kind,
            severity=severity,
            detail=detail,
            source=source.value,
        )
        self._events.append(event)
        if self._bus is None:
            return
        publish = getattr(self._bus, "publish", None) or getattr(self._bus, "emit", None)
        if callable(publish):
            try:
                publish(event)
            except Exception:
                # Audit is best-effort; a broken bus must not block a safety
                # decision, nor may it be mistaken for a successful delivery.
                pass
