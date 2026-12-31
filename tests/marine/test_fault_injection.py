"""Phase 7 — Deterministic Marine fault injection scenarios (SIMULATED only)."""

from __future__ import annotations

import pytest

from ss_droneos.domains.marine.faults import (
    FAULT_SCENARIO_IDS,
    MarineFaultScenarioRunner,
)
from ss_droneos.domains.marine.simulation import SIMULATION_LABEL


def test_fault_catalog_covers_all_required_classes():
    expected = {
        "rf_interruption", "acoustic_high_latency", "packet_loss",
        "duplicate_message", "out_of_order_message", "relay_failure",
        "store_forward_recovery", "auth_failure", "expired_certificate",
        "replay_attack", "sensor_failure", "low_battery",
        "emergency_recovery", "mission_cancellation", "vehicle_comm_loss",
    }
    assert expected.issubset(set(FAULT_SCENARIO_IDS))


@pytest.mark.parametrize("scenario_id", FAULT_SCENARIO_IDS)
def test_fault_scenario_passes_and_is_labelled_simulated(scenario_id):
    result = MarineFaultScenarioRunner().run(scenario_id)
    assert result.simulated is True
    assert result.source == "SIMULATED"
    assert result.label == SIMULATION_LABEL
    assert result.criteria, "scenario must define explicit criteria"
    assert result.passed is True, f"{scenario_id} failed: {result.criteria}"


def test_fault_scenarios_deterministic():
    """Verdicts/criteria are deterministic; cryptographic keys/nonces stay random."""

    runner = MarineFaultScenarioRunner()
    first = [r.to_dict() for r in runner.run_all()]
    second = [r.to_dict() for r in runner.run_all()]
    keys = ("scenario_id", "category", "description", "simulated", "source", "label", "passed", "criteria")
    assert [{k: r[k] for k in keys} for r in first] == [{k: r[k] for k in keys} for r in second]
