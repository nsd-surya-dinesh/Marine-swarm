"""Capability discovery registry built on the frozen ``Capability`` model."""

from __future__ import annotations

from dataclasses import dataclass

from ss_droneos.sdk.contracts import Capability, DomainKind


def _coerce_domain(domain: DomainKind | str) -> DomainKind:
    if isinstance(domain, DomainKind):
        return domain
    try:
        return DomainKind(str(domain))
    except ValueError as exc:  # pragma: no cover - defensive
        raise ValueError(f"unknown domain kind: {domain!r}") from exc


@dataclass(frozen=True)
class CapabilityEntry:
    """A discovered capability plus the plugin that advertised it."""

    capability: Capability
    provider: str = ""


class CapabilityRegistry:
    """Store capabilities keyed by ``(name, domain)`` and query them."""

    def __init__(self) -> None:
        self._entries: dict[tuple[str, DomainKind], CapabilityEntry] = {}

    @staticmethod
    def _key(name: str, domain: DomainKind | str) -> tuple[str, DomainKind]:
        return (str(name), _coerce_domain(domain))

    def register(self, capability: Capability, provider: str = "") -> Capability:
        key = self._key(capability.name, capability.domain)
        self._entries[key] = CapabilityEntry(capability=capability, provider=provider)
        return capability

    def register_many(
        self, capabilities: tuple[Capability, ...] | list[Capability], provider: str = ""
    ) -> tuple[Capability, ...]:
        for capability in capabilities:
            self.register(capability, provider=provider)
        return tuple(capabilities)

    def unregister(self, name: str, domain: DomainKind | str | None = None) -> bool:
        """Remove one capability, or every capability sharing ``name``."""
        if domain is None:
            doomed = [key for key in self._entries if key[0] == str(name)]
        else:
            doomed = [self._key(name, domain)]
        removed = False
        for key in doomed:
            if self._entries.pop(key, None) is not None:
                removed = True
        return removed

    def get(self, name: str, domain: DomainKind | str | None = None) -> Capability | None:
        entry = self.get_entry(name, domain)
        return None if entry is None else entry.capability

    def get_entry(
        self, name: str, domain: DomainKind | str | None = None
    ) -> CapabilityEntry | None:
        if domain is not None:
            return self._entries.get(self._key(name, domain))
        for key, entry in self._entries.items():
            if key[0] == str(name):
                return entry
        return None

    def query(
        self,
        name: str | None = None,
        domain: DomainKind | str | None = None,
    ) -> tuple[Capability, ...]:
        """Return capabilities matching the supplied name and/or domain."""
        wanted_domain = None if domain is None else _coerce_domain(domain)
        found: list[Capability] = []
        for (cap_name, cap_domain), entry in self._entries.items():
            if name is not None and cap_name != str(name):
                continue
            if wanted_domain is not None and cap_domain != wanted_domain:
                continue
            found.append(entry.capability)
        return tuple(found)

    def entries(
        self,
        name: str | None = None,
        domain: DomainKind | str | None = None,
    ) -> tuple[CapabilityEntry, ...]:
        wanted_domain = None if domain is None else _coerce_domain(domain)
        found: list[CapabilityEntry] = []
        for (cap_name, cap_domain), entry in self._entries.items():
            if name is not None and cap_name != str(name):
                continue
            if wanted_domain is not None and cap_domain != wanted_domain:
                continue
            found.append(entry)
        return tuple(found)

    def provider_of(self, name: str, domain: DomainKind | str) -> str | None:
        entry = self.get_entry(name, domain)
        return None if entry is None else entry.provider

    def list(self) -> tuple[Capability, ...]:
        return tuple(entry.capability for entry in self._entries.values())

    def clear(self) -> None:
        self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)
