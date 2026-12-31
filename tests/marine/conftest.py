"""Shared fixtures for Marine Domain regression tests."""

from __future__ import annotations

import pytest

from ss_droneos.domains.marine import (
    MarineDomainPlugin,
    MarineVehicleConfig,
)
from ss_droneos.integration_marine import build_marine_os
from ss_droneos.sdk.contracts import DomainKind, TelemetrySource


@pytest.fixture
def marine_plugin():
    plugin = MarineDomainPlugin()
    plugin.start()
    return plugin


@pytest.fixture
def marine_os():
    os = build_marine_os()
    yield os
    os.shutdown()


def default_configs():
    return (
        MarineVehicleConfig(vehicle_id="t-usv", vehicle_type="USV"),
        MarineVehicleConfig(vehicle_id="t-rov", vehicle_type="ROV"),
        MarineVehicleConfig(vehicle_id="t-auv", vehicle_type="AUV"),
    )


def assert_simulated(envelope):
    assert envelope.source is TelemetrySource.SIMULATED
    assert envelope.domain is DomainKind.SIMULATION
    assert envelope.payload["simulated"] is True
