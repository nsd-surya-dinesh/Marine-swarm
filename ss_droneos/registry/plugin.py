"""Plugin registry and immutable lifecycle snapshots.

This is the storage layer used by ``PluginManager``.  It owns no lifecycle
logic: it only keeps records and produces immutable snapshots on demand.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ss_droneos.sdk.contracts import (
    Capability,
    DomainKind,
    DomainPlugin,
    LifecycleState,
    PluginManifest,
)


@dataclass(frozen=True)
class PluginSnapshot:
    """Immutable, shareable view of a plugin's lifecycle state."""

    name: str
    version: str
    domain: DomainKind
    state: LifecycleState
    schema_version: str
    permissions: tuple[str, ...]
    capabilities: tuple[Capability, ...]
    requires: tuple[str, ...]
    error: str = ""
    error_source: str = ""
    detail: str = ""


@dataclass
class PluginRecord:
    """Mutable internal record.  Only ``PluginManager`` mutates ``state``."""

    manifest: PluginManifest
    plugin: DomainPlugin | None = None
    state: LifecycleState = LifecycleState.DISCOVERED
    error: str = ""
    error_source: str = ""
    detail: str = ""
    started_at: float | None = None
    transitions: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.manifest.name

    @property
    def version(self) -> str:
        return self.manifest.version

    @property
    def domain(self) -> DomainKind:
        return self.manifest.domain

    def snapshot(self) -> PluginSnapshot:
        return PluginSnapshot(
            name=self.manifest.name,
            version=self.manifest.version,
            domain=self.manifest.domain,
            state=self.state,
            schema_version=self.manifest.schema_version,
            permissions=tuple(self.manifest.permissions),
            capabilities=tuple(self.manifest.capabilities),
            requires=tuple(self.manifest.requires),
            error=self.error,
            error_source=self.error_source,
            detail=self.detail,
        )


class PluginRegistry:
    """Keyed storage for plugin records, keyed by plugin name."""

    def __init__(self) -> None:
        self._records: dict[str, PluginRecord] = {}

    def add(self, record: PluginRecord) -> PluginRecord:
        self._records[record.name] = record
        return record

    def get(self, name: str) -> PluginRecord | None:
        return self._records.get(str(name))

    def remove(self, name: str) -> PluginRecord | None:
        return self._records.pop(str(name), None)

    def records(self) -> tuple[PluginRecord, ...]:
        return tuple(self._records.values())

    def snapshots(self) -> tuple[PluginSnapshot, ...]:
        return tuple(record.snapshot() for record in self._records.values())

    def clear(self) -> None:
        self._records.clear()

    def __len__(self) -> int:
        return len(self._records)
