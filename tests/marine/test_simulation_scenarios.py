"""Deterministic simulation scenario suite — every result labelled SIMULATED."""

from __future__ import annotations

import pytest

from ss_droneos.domains.marine.simulation import (
    AEROMESH_SCENARIOS,
    ALL_SCENARIOS,
    AUV_SCENARIOS,
    ROV_SCENARIOS,
    SIMULATION_LABEL,
    USV_SCENARIOS,
    MarineScenarioRunner,
)


def test_scenario_catalog_covers_all_required_categories():
    assert len(USV_SCENARIOS) == 6
    assert len(ROV_SCENARIOS) == 7
    assert len(AUV_SCENARIOS) == 7
    assert len(AEROMESH_SCENARIOS) == 4
    assert len(ALL_SCENARIOS) == 24


@pytest.mark.parametrize("spec", ALL_SCENARIOS, ids=lambda s: s.scenario_id)
def test_scenario_passes_and_is_labelled_simulated(spec):
    result = MarineScenarioRunner().run(spec.scenario_id)
    assert result.simulated is True
    assert result.source == "SIMULATED"
    assert result.label == SIMULATION_LABEL
    assert result.criteria, "scenario must define explicit criteria"
    assert result.passed is True, f"{spec.scenario_id} failed: {result.criteria}"


def test_scenarios_deterministic():
    runner = MarineScenarioRunner()
    first = [r.to_dict() for r in runner.run_all()]
    second = [r.to_dict() for r in runner.run_all()]
    assert first == second
