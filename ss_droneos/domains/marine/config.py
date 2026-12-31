"""Strict, domain-specific Marine configuration and validation.

No physical operating limit, sensor accuracy, depth rating, thruster value or
link budget is assumed.  Every numeric field is optional (``None`` = UNKNOWN)
or an explicitly configured simulation input.  Plaintext secrets are rejected.
"""

from __future__ import annotations

import copy
import math
from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .safety import SECRET_CONFIG_KEYS, validate_marine_config
from .types import MarineVehicleType, TransportKind


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MarineTransportConfig(_Strict):
    kind: TransportKind = TransportKind.SURFACE_RF
    latency_s: float | None = None
    packet_loss_prob: float | None = None
    bandwidth_bits_per_s: float | None = None
    max_payload_bytes: int | None = None
    tls_supported: bool = False
    fragmentation_supported: bool = False
    fragment_size_bytes: int | None = None

    @field_validator("latency_s", "bandwidth_bits_per_s")
    @classmethod
    def _positive(cls, v: float | None) -> float | None:
        if v is not None and (not math.isfinite(v) or v < 0):
            raise ValueError("must be finite and >= 0 or None")
        return None if v is None else float(v)

    @field_validator("packet_loss_prob")
    @classmethod
    def _prob(cls, v: float | None) -> float | None:
        if v is not None and not (0.0 <= v <= 1.0):
            raise ValueError("packet_loss_prob must be in [0, 1] or None")
        return v

    @field_validator("max_payload_bytes", "fragment_size_bytes")
    @classmethod
    def _positive_int(cls, v: int | None) -> int | None:
        if v is not None and v <= 0:
            raise ValueError("byte limits must be > 0 or None")
        return v


class MarineSensorConfig(_Strict):
    kinds: tuple[str, ...] = ()
    sample_rate_hz: float | None = None
    noise_std: dict[str, float] = Field(default_factory=dict)

    @field_validator("noise_std")
    @classmethod
    def _noise(cls, v: dict[str, float]) -> dict[str, float]:
        for key, value in v.items():
            if not math.isfinite(float(value)) or value < 0:
                raise ValueError(f"noise_std[{key!r}] must be finite and >= 0")
        return v


class MarineSecurityConfig(_Strict):
    require_mutual_auth: bool = False
    require_encryption: bool = False
    require_tls_on_tls_transports: bool = True
    max_clock_skew_s: float = 2.0
    replay_cache_size: int = 1024
    max_messages_per_s: float | None = None
    trust_anchor_refs: tuple[str, ...] = ()
    key_store_ref: str = "UNCONFIGURED"
    certificate_ref: str = "UNCONFIGURED"

    @field_validator("max_clock_skew_s")
    @classmethod
    def _skew(cls, v: float) -> float:
        if not math.isfinite(v) or v < 0:
            raise ValueError("max_clock_skew_s must be finite and >= 0")
        return v

    @field_validator("replay_cache_size")
    @classmethod
    def _cache(cls, v: int) -> int:
        if v < 1:
            raise ValueError("replay_cache_size must be >= 1")
        return v


class MarineVehicleProfileConfig(_Strict):
    vehicle_id: str
    vehicle_type: MarineVehicleType
    transport: TransportKind | None = None
    home_position: tuple[float, float] | None = None
    configured_depth_limit_m: float | None = None
    battery_reserve_pct: float | None = None
    initial_battery_pct: float | None = None
    geofence: dict[str, Any] = Field(default_factory=dict)
    sensor_noise: dict[str, float] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("vehicle_id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("vehicle_id must be non-empty")
        return v.strip()

    @field_validator("configured_depth_limit_m")
    @classmethod
    def _depth(cls, v: float | None) -> float | None:
        if v is not None and (not math.isfinite(v) or v <= 0):
            raise ValueError("configured_depth_limit_m must be > 0 or None")
        return v

    @field_validator("battery_reserve_pct", "initial_battery_pct")
    @classmethod
    def _battery(cls, v: float | None) -> float | None:
        if v is not None and not (0.0 <= v <= 100.0):
            raise ValueError("battery percentage must be in [0, 100] or None")
        return v

    @model_validator(mode="before")
    @classmethod
    def _default_transport(cls, data: Any) -> Any:
        if isinstance(data, Mapping) and data.get("transport") is None:
            data = dict(data)
            kind = MarineVehicleType(data.get("vehicle_type", "USV"))
            data["transport"] = {
                MarineVehicleType.USV: TransportKind.SURFACE_RF,
                MarineVehicleType.ROV: TransportKind.TETHER_ETHERNET,
                MarineVehicleType.AUV: TransportKind.ACOUSTIC_MODEM,
            }[kind]
        return data

    @model_validator(mode="after")
    def _underwater_transport(self) -> "MarineVehicleProfileConfig":
        if self.transport is None:
            object.__setattr__(self, "transport", TransportKind.SURFACE_RF)
        if (
            self.vehicle_type in (MarineVehicleType.ROV, MarineVehicleType.AUV)
            and self.transport in (TransportKind.SURFACE_RF, TransportKind.SURFACE_RELAY)
        ):
            raise ValueError("underwater vehicle cannot declare surface-only primary transport")
        return self


class MarineDomainConfig(_Strict):
    config_schema: str = "ssd.marine.config/1.0"
    vehicles: tuple[MarineVehicleProfileConfig, ...] = ()
    environment: dict[str, Any] = Field(default_factory=dict)
    transports: dict[str, MarineTransportConfig] = Field(default_factory=dict)
    sensors: MarineSensorConfig = Field(default_factory=MarineSensorConfig)
    security: MarineSecurityConfig = Field(default_factory=MarineSecurityConfig)
    simulation: bool = True

    @model_validator(mode="after")
    def _unique_ids(self) -> "MarineDomainConfig":
        ids = [v.vehicle_id for v in self.vehicles]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate marine vehicle_id in configuration")
        return self


def validate_marine_domain_config(config: Mapping[str, Any]) -> tuple[bool, tuple[str, ...]]:
    """Validate untrusted config; reject plaintext secrets and invalid values."""

    ok, issues = validate_marine_config(config)
    if not ok:
        return ok, issues
    try:
        MarineDomainConfig.model_validate(dict(config))
        return True, ()
    except Exception as exc:  # noqa: BLE001 - validation boundary
        return False, (f"{type(exc).__name__}: {exc}",)


def load_marine_config(data: Mapping[str, Any] | None = None) -> MarineDomainConfig:
    """Strictly validate a complete marine configuration mapping."""

    if data is None:
        return MarineDomainConfig()
    if not isinstance(data, Mapping):
        raise TypeError("marine configuration must be a mapping")
    ok, issues = validate_marine_domain_config(data)
    if not ok:
        raise ValueError(f"invalid marine configuration: {'; '.join(issues)}")
    return MarineDomainConfig.model_validate(copy.deepcopy(dict(data)))


def redacted_config(config: MarineDomainConfig) -> dict[str, Any]:
    """Return a log-safe configuration dump with secret refs redacted."""

    data = config.model_dump(mode="json")
    security = dict(data.get("security") or {})
    for key in tuple(security):
        if key.lower() in SECRET_CONFIG_KEYS or "key" in key.lower() or "certificate" in key.lower():
            security[key] = "[REDACTED]"
    data["security"] = security
    return data


__all__ = [
    "MarineDomainConfig",
    "MarineSecurityConfig",
    "MarineSensorConfig",
    "MarineTransportConfig",
    "MarineVehicleProfileConfig",
    "load_marine_config",
    "redacted_config",
    "validate_marine_domain_config",
]
