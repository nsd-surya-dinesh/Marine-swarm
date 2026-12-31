"""Scenario configuration loader and deterministic scenario runner.

Scenarios configure the *existing* wrapped simulator and the adapter; they do
not define new dynamics.  ``seed`` is accepted for schema compatibility with
other backends but is a documented no-op for the deterministic hackathon sim.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Optional, Union

import yaml
from pydantic import BaseModel, ConfigDict, Field

from ss_droneos.sdk.contracts import TelemetryEnvelope, TelemetrySource

from .adapters import ClockSource, SimulationAdapter
from .faults import FaultSpec
from .recording import TelemetryRecorder

__all__ = [
    "ScenarioFault",
    "ScenarioConfig",
    "load_scenario",
    "save_scenario",
    "run_scenario",
]


class ScenarioFault(BaseModel):
    model_config = ConfigDict(extra="forbid")

    at_s: float = Field(ge=0)
    kind: str
    target_vehicle_id: str = ""
    duration_ticks: Optional[int] = None
    detail: str = ""


class ScenarioConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    duration_s: float = Field(gt=0)
    dt_s: float = Field(gt=0)
    vehicle_id: str = "ss-hd-01"
    clock_source: ClockSource = ClockSource.SIMULATION
    source: TelemetrySource = TelemetrySource.SIMULATED
    initial_link: str = "CONNECTED"
    faults: tuple[ScenarioFault, ...] = ()
    seed: Optional[int] = None

    @property
    def steps(self) -> int:
        return max(1, math.ceil(self.duration_s / self.dt_s))


def load_scenario(path: Union[str, Path]) -> ScenarioConfig:
    """Load and validate a YAML (.yaml/.yml) or JSON scenario file."""
    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError(f"scenario file not found: {source}")
    text = source.read_text(encoding="utf-8")
    suffix = source.suffix.lower()
    if suffix in {".yaml", ".yml"}:
        data = yaml.safe_load(text)
    elif suffix == ".json":
        data = json.loads(text)
    else:
        raise ValueError(f"unsupported scenario format: {suffix or '(none)'}")
    if data is None:
        raise ValueError("scenario file is empty")
    if not isinstance(data, dict):
        raise ValueError("scenario root must be a mapping")
    return ScenarioConfig.model_validate(data)


def save_scenario(config: ScenarioConfig, path: Union[str, Path]) -> Path:
    """Write a scenario config as JSON (round-trips through load_scenario)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(config.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return target


def run_scenario(
    config: ScenarioConfig,
    *,
    adapter: Optional[SimulationAdapter] = None,
    recorder: Optional[TelemetryRecorder] = None,
) -> tuple[TelemetryEnvelope, ...]:
    """Drive the wrapped simulator over the scenario and collect envelopes.

    Scheduled faults are injected before the tick at their ``at_s`` time.  The
    adapter is always stopped at the end, even if collection raises.
    """
    sim_adapter = adapter or SimulationAdapter(
        vehicle_id=config.vehicle_id,
        clock_source=config.clock_source,
        source=config.source,
    )
    collected: list[TelemetryEnvelope] = []
    fired: set[int] = set()
    sim_adapter.start()
    sim_adapter.set_link(config.initial_link)
    try:
        for step in range(config.steps):
            now_s = step * config.dt_s
            for index, fault in enumerate(config.faults):
                if index not in fired and now_s >= fault.at_s:
                    sim_adapter.inject_fault(
                        FaultSpec(
                            kind=fault.kind,
                            target_vehicle_id=fault.target_vehicle_id,
                            duration_ticks=fault.duration_ticks,
                            detail=fault.detail,
                        )
                    )
                    fired.add(index)
            sim_adapter.tick(config.dt_s, now_s=now_s)
            envelopes = sim_adapter.collect_telemetry()
            if recorder is not None:
                recorder.record_many(envelopes)
            collected.extend(envelopes)
    finally:
        sim_adapter.stop()
    return tuple(collected)
