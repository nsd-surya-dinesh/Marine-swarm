"""Configuration for the new OS core.

Independent of ``drone_os.config``.  Defaults are intentionally inert and
fully valid; loading a dict or a YAML path merges over those defaults without
mutating them.  A missing file is an explicit error rather than a silent
fallback to a different configuration source.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Mapping

import yaml
from pydantic import BaseModel, ConfigDict, Field

from ss_droneos.sdk.contracts import DomainKind, TelemetrySource


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EventBusConfig(_Strict):
    max_history: int = Field(default=256, ge=1)


class PluginPolicyConfig(_Strict):
    allowed_permissions: tuple[str, ...] = (
        "telemetry.read",
        "telemetry.publish",
        "event.publish",
        "health.report",
        "command.describe",
        "command.execute",
        "command.arm",
        "command.mode_set",
        "mesh.peers.read",
        "mesh.broadcast",
        "gateway.approved_commands_only",
    )
    required_permissions: tuple[str, ...] = ()
    supported_domains: tuple[DomainKind, ...] = (
        DomainKind.AIR,
        DomainKind.LAND,
        DomainKind.TERRAIN,
        DomainKind.MESH,
        DomainKind.SIMULATION,
        DomainKind.CUSTOM_GCS,
    )


class TelemetryConfig(_Strict):
    default_source: TelemetrySource = TelemetrySource.SIMULATED


class CoreConfig(_Strict):
    """Top-level OS configuration; every section has working defaults."""

    event_bus: EventBusConfig = Field(default_factory=EventBusConfig)
    plugin_policy: PluginPolicyConfig = Field(default_factory=PluginPolicyConfig)
    telemetry: TelemetryConfig = Field(default_factory=TelemetryConfig)

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


DEFAULT_CONFIG: dict[str, Any] = {
    "event_bus": {"max_history": 256},
    "plugin_policy": {
        "allowed_permissions": [
            "telemetry.read",
            "telemetry.publish",
            "event.publish",
            "health.report",
            "command.describe",
            "command.execute",
            "command.arm",
            "command.mode_set",
            "mesh.peers.read",
            "mesh.broadcast",
            "gateway.approved_commands_only",
        ],
        "required_permissions": [],
        "supported_domains": [
            "AIR",
            "LAND",
            "TERRAIN",
            "MESH",
            "SIMULATION",
            "CUSTOM_GCS",
        ],
    },
    "telemetry": {"default_source": "SIMULATED"},
}


def default_config() -> dict[str, Any]:
    """Return a fresh deep copy so callers cannot corrupt the defaults."""
    return copy.deepcopy(DEFAULT_CONFIG)


def deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """Recursively merge ``override`` into ``base`` without mutating either."""
    merged: dict[str, Any] = copy.deepcopy(dict(base))
    for key, value in override.items():
        if isinstance(value, Mapping) and isinstance(merged.get(key), Mapping):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def load_config(source: Mapping[str, Any] | str | Path | None = None) -> CoreConfig:
    """Validate configuration from a mapping, a YAML path, or defaults.

    ``load_config()`` always yields the untouched default configuration;
    partial inputs are merged section-by-section over those defaults.
    """
    if source is None:
        data = default_config()
    elif isinstance(source, (str, Path)):
        path = Path(source)
        if not path.exists():
            raise FileNotFoundError(f"configuration file not found: {path}")
        with path.open("r", encoding="utf-8") as fh:
            loaded = yaml.safe_load(fh) or {}
        if not isinstance(loaded, Mapping):
            raise ValueError(f"configuration file must contain a mapping: {path}")
        data = deep_merge(default_config(), loaded)
    elif isinstance(source, Mapping):
        data = deep_merge(default_config(), source)
    else:
        raise TypeError("source must be a mapping, a YAML path, or None")

    config = CoreConfig.model_validate(data)
    if config.telemetry.default_source is TelemetrySource.UNKNOWN:
        raise ValueError("telemetry.default_source must not be UNKNOWN")
    return config
