"""Marine GCS views and core GCSService telemetry integration."""

from __future__ import annotations

from ss_droneos.domains.marine import MarineGCSDataSource, MarineGCSView
from ss_droneos.gcs.model import NO_ENDPOINT


def test_separate_usv_rov_auv_views_and_provenance(marine_os):
    views = marine_os.marine_gcs.snapshot()
    assert views["simulated"] is True and views["hardware_claim"] is False
    assert views["command_endpoint"] == NO_ENDPOINT
    assert set(views["vehicles"]) == {"marine-usv-01", "marine-rov-01", "marine-auv-01"}

    usv = views["usv"]
    assert usv["vehicle_identity"]["vehicle_type"] == "USV"
    assert usv["position"]["surface_gnss_fix"] == "UNAVAILABLE"
    assert usv["position"]["underwater_estimated_position"] == "UNAVAILABLE"
    assert usv["position"]["underwater_gnss_used"] is False
    assert usv["vehicle_health"]["software_estop_notice"].endswith("physical power isolation.")

    rov = views["rov"]
    assert rov["vehicle_identity"]["vehicle_type"] == "ROV"
    assert rov["position"]["surface_gnss_fix"] == "UNAVAILABLE"
    assert "six_dof" in rov["diagnostics"]

    auv = views["auv"]
    assert auv["vehicle_identity"]["vehicle_type"] == "AUV"
    assert auv["position"]["surface_gnss_fix"] == "UNAVAILABLE"
    assert "auv" in auv["diagnostics"]


def test_surface_gnss_and_underwater_estimate_distinguished(marine_os):
    usv = marine_os.marine.vehicle("marine-usv-01")
    auv = marine_os.marine.vehicle("marine-auv-01")
    usv.set_gnss_fix(10.0, 20.0, 45.0)
    auv.apply_acoustic_fix((3.0, 4.0, 15.0), uncertainty_m=1.2)
    marine_os.tick(0.1)
    snapshot = marine_os.marine_gcs.snapshot()
    assert snapshot["usv"]["position"]["surface_gnss_fix"] == {
        "x_m": 10.0, "y_m": 20.0, "heading_deg": 45.0
    }
    assert snapshot["usv"]["position"]["underwater_estimated_position"] == "UNAVAILABLE"
    auv_pos = snapshot["auv"]["position"]["underwater_estimated_position"]
    assert auv_pos["depth_m"] == 15.0
    assert auv_pos["uncertainty_m"] == 1.2
    assert snapshot["auv"]["position"]["surface_gnss_fix"] == "UNAVAILABLE"


def test_unavailable_measurements_never_displayed_as_real_telemetry(marine_os):
    snapshot = marine_os.marine_gcs.snapshot()
    for view in snapshot["vehicles"].values():
        assert view["source"] == "SIMULATED"
        assert view["position"]["underwater_gnss_used"] is False
        assert view["battery"]["battery_pct"] is None
        assert isinstance(view["sensor_status"], dict)
        assert "mission_state" in view["mission_state"]
        assert "alarms" in view["alarms_and_faults"]
        assert "faults" in view["alarms_and_faults"]
        assert isinstance(view["event_log"], list)


def test_core_gcsservice_consumes_marine_telemetry(marine_os):
    snap = marine_os.gcs.snapshot().to_dict()
    assert snap["source"]["simulated_only"] is True
    assert snap["source"]["hardware_claim"] is False
    assert snap["safety"]["command_endpoint"] == NO_ENDPOINT
    assert {"marine-usv-01", "marine-rov-01", "marine-auv-01"}.issubset(
        {t["vehicle_id"] for t in snap["telemetry"]}
    )
    assert {"marine-usv-01", "marine-rov-01", "marine-auv-01"}.issubset(
        {v["vehicle_id"] for v in snap["vehicles"]}
    )
    assert any(p["name"] == "marine.domain" for p in snap["plugins"])
    assert MarineGCSDataSource(marine_os.marine).all()
