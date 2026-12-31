"""Health aggregation over frozen ``HealthEnvelope`` values."""

from __future__ import annotations

from collections import Counter

from ss_droneos.sdk.contracts import HealthEnvelope, HealthStatus

# Worst last.  ``OK`` is best; a ``FAULT`` dominates every other status.
STATUS_SEVERITY: dict[HealthStatus, int] = {
    HealthStatus.OK: 0,
    HealthStatus.NOT_IMPLEMENTED: 1,
    HealthStatus.UNKNOWN: 2,
    HealthStatus.DEGRADED: 3,
    HealthStatus.FAULT: 4,
}


def worst_status(envelopes: tuple[HealthEnvelope, ...] | list[HealthEnvelope]) -> HealthStatus:
    """Return the most severe status in ``envelopes`` (``OK`` when empty)."""
    if not envelopes:
        return HealthStatus.OK
    return max(
        (item.status for item in envelopes),
        key=lambda status: STATUS_SEVERITY.get(status, 2),
    )


class HealthMonitor:
    """Store the latest health of each component and summarize the worst."""

    def __init__(self) -> None:
        self._reports: dict[str, HealthEnvelope] = {}

    def report(self, envelope: HealthEnvelope) -> HealthEnvelope:
        if not isinstance(envelope, HealthEnvelope):
            raise ValueError("health report must be a HealthEnvelope")
        self._reports[envelope.component] = envelope
        return envelope

    def report_status(
        self,
        component: str,
        status: HealthStatus,
        *,
        detail: str = "",
        at_s: float | None = None,
    ) -> HealthEnvelope:
        from ss_droneos.telemetry.envelope import make_health

        envelope = make_health(component, status, detail=detail, at_s=at_s)
        return self.report(envelope)

    def get(self, component: str) -> HealthEnvelope | None:
        return self._reports.get(str(component))

    def list(self) -> tuple[HealthEnvelope, ...]:
        return tuple(self._reports.values())

    def summary(self) -> HealthStatus:
        return worst_status(list(self.list()))

    def summary_envelope(self, component: str = "SYSTEM") -> HealthEnvelope:
        """One envelope carrying the aggregate worst-state and fault detail."""
        from ss_droneos.telemetry.envelope import make_health

        status = self.summary()
        counts = Counter(item.status.value for item in self._reports.values())
        detail = ", ".join(f"{name}={count}" for name, count in sorted(counts.items()))
        return make_health(component, status, detail=detail)

    def clear(self) -> None:
        self._reports.clear()

    def __len__(self) -> int:
        return len(self._reports)
