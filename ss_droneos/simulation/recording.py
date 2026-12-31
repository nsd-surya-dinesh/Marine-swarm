"""JSONL recording and replay of frozen TelemetryEnvelope objects.

Only the frozen SDK envelope is serialised; no domain-specific parallel shape
is introduced.  One line == one ``TelemetryEnvelope.model_dump(mode='json')``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import IO, Iterable, Iterator, Optional

from pydantic import ValidationError

from ss_droneos.sdk.contracts import TelemetryEnvelope

__all__ = ["RECORDING_VERSION", "TelemetryRecorder", "iter_telemetry", "replay_telemetry"]

RECORDING_VERSION = "1.0"


class TelemetryRecorder:
    """Append telemetry envelopes to a newline-delimited JSON file."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._handle: Optional[IO[str]] = None
        self._count = 0

    @property
    def count(self) -> int:
        return self._count

    @property
    def is_open(self) -> bool:
        return self._handle is not None

    def open(self) -> None:
        if self._handle is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = self.path.open("w", encoding="utf-8", newline="\n")
        self._count = 0

    def record(self, envelope: TelemetryEnvelope) -> None:
        if self._handle is None:
            raise RuntimeError("recorder is not open")
        line = json.dumps(
            envelope.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        )
        self._handle.write(line + "\n")
        self._count += 1

    def record_many(self, envelopes: Iterable[TelemetryEnvelope]) -> int:
        before = self._count
        for envelope in envelopes:
            self.record(envelope)
        return self._count - before

    def close(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None

    def __enter__(self) -> "TelemetryRecorder":
        self.open()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()


def iter_telemetry(path: str | Path) -> Iterator[TelemetryEnvelope]:
    """Yield envelopes from a JSONL recording, validating each line."""
    source = Path(path)
    with source.open("r", encoding="utf-8") as handle:
        for line_no, raw in enumerate(handle, start=1):
            line = raw.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid JSONL at line {line_no}: {exc}") from exc
            try:
                yield TelemetryEnvelope.model_validate(data)
            except ValidationError as exc:
                raise ValueError(f"invalid TelemetryEnvelope at line {line_no}: {exc}") from exc


def replay_telemetry(path: str | Path) -> tuple[TelemetryEnvelope, ...]:
    """Replay a recording into an immutable sequence of envelopes."""
    return tuple(iter_telemetry(path))
