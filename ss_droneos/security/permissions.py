"""Deny-by-default permission policy for command sources and plugins.

There is no plugin bypass: a plugin is just another principal keyed as
``plugin:<id>`` and is subject to the same explicit grants as a command source.
An unknown principal, or a principal without an explicit grant for a command
kind, is always denied.

ESTOP is intentionally not special-cased here; ``CommandGateway`` admits it
before consulting this policy, preserving its absolute precedence. The policy
therefore stays a pure deny-by-default authority map.
"""

from __future__ import annotations

from typing import Iterable, Mapping

__all__ = [
    "PermissionPolicy",
    "plugin_principal",
    "DEFAULT_GRANTS",
    "CONTROL_KINDS",
    "TRANSITION_KIND",
]

CONTROL_KINDS = ("ARM", "DISARM", "GROUND_MODE", "FLIGHT_MODE")
TRANSITION_KIND = "TRANSITION"
"""Policy grant key for mode-transition authority.

``TRANSITION`` is a real permission grant, NOT a command payload flag. A caller
cannot authorize a mode change by placing ``transition_authorized`` (or any
similar boolean) in ``CommandEnvelope.payload``; only an explicit grant for the
effective principal — or a trusted LOCAL/SYSTEM source carrying a valid gateway
approval token — authorizes a transition.
"""
_ALL_SOURCE_KINDS = frozenset(CONTROL_KINDS)


def plugin_principal(plugin_id: str) -> str:
    """Canonical principal key for a plugin (never collides with a source)."""
    return f"plugin:{plugin_id}"


DEFAULT_GRANTS: dict[str, frozenset[str]] = {
    "LOCAL": frozenset({*_ALL_SOURCE_KINDS, "RESET_SIMULATION", TRANSITION_KIND}),
    "SYSTEM": frozenset({*_ALL_SOURCE_KINDS, "RESET_SIMULATION", TRANSITION_KIND}),
    "CUSTOM_GCS": frozenset({*_ALL_SOURCE_KINDS, TRANSITION_KIND}),
    "MISSION_AUTONOMY": frozenset({"ARM", "DISARM", TRANSITION_KIND}),
    # EXTERNAL_GCS is deliberately ungranted: external ingress is untrusted
    # until an operator grants explicit permissions. ESTOP still works because
    # the gateway bypasses this policy for that one command kind.
}


class PermissionPolicy:
    """Immutable-by-convention deny-by-default grant table.

    Construct with ``PermissionPolicy()`` for a strict empty policy, or use
    :meth:`default` for the recommended baseline grants. Both deny any
    principal/kind pair that has not been explicitly granted.
    """

    def __init__(self, grants: Mapping[str, Iterable[str]] | None = None) -> None:
        self._grants: dict[str, frozenset[str]] = {
            str(principal): frozenset(str(kind) for kind in kinds)
            for principal, kinds in (grants or {}).items()
        }

    # -- constructors ------------------------------------------------------

    @classmethod
    def default(cls) -> "PermissionPolicy":
        return cls(DEFAULT_GRANTS)

    @classmethod
    def deny_all(cls) -> "PermissionPolicy":
        return cls()

    # -- principal helpers -------------------------------------------------

    @staticmethod
    def principal(value: object) -> str:
        """Normalise an enum/string principal to a stable policy key."""
        return str(getattr(value, "value", value))

    # -- queries -----------------------------------------------------------

    def __call__(self) -> "PermissionPolicy":
        """Allow ``gateway.policy()`` callers while preserving the property."""

        return self

    def allows(self, principal: object, command_kind: str) -> bool:
        key = self.principal(principal)
        granted = self._grants.get(key)
        if granted is None:
            return False
        kind = self.principal(command_kind)
        return kind in granted or "*" in granted

    def check(self, principal: object, command_kind: str) -> tuple[bool, str]:
        """Return ``(allowed, reason)`` with an explicit reason on denial."""
        if self.allows(principal, command_kind):
            return True, ""
        key = self.principal(principal)
        kind = self.principal(command_kind)
        return False, f"PERMISSION_DENIED: {key} is not granted {kind}"

    # -- mutation ----------------------------------------------------------

    def grant(self, principal: object, kinds: Iterable[str]) -> None:
        key = self.principal(principal)
        existing = set(self._grants.get(key, frozenset()))
        existing.update(self.principal(k) for k in kinds)
        self._grants[key] = frozenset(existing)

    def revoke(self, principal: object, kinds: Iterable[str]) -> None:
        key = self.principal(principal)
        existing = set(self._grants.get(key, frozenset()))
        existing.difference_update(self.principal(k) for k in kinds)
        self._grants[key] = frozenset(existing)

    def grant_plugin(self, plugin_id: str, permissions: Iterable[str]) -> None:
        """Grant permissions to a plugin identity; no implicit inheritance."""
        self.grant(plugin_principal(plugin_id), permissions)

    def revoke_plugin(self, plugin_id: str) -> None:
        self._grants.pop(plugin_principal(plugin_id), None)

    # -- inspection --------------------------------------------------------

    def grants_for(self, principal: object) -> frozenset[str]:
        return self._grants.get(self.principal(principal), frozenset())

    def as_dict(self) -> dict[str, tuple[str, ...]]:
        return {key: tuple(sorted(kinds)) for key, kinds in self._grants.items()}
