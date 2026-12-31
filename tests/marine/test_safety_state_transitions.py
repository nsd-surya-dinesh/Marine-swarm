"""Marine safety, cybersecurity and state-transition tests."""

from __future__ import annotations

from ss_droneos.domains.marine.safety import (
    MarinePermission,
    MarineRole,
    MarineSafetySupervisor,
    MarineWatchdog,
    Principal,
    StaticTokenAuthenticator,
    validate_command_input,
    validate_marine_config,
)
from ss_droneos.domains.marine.types import FaultSeverity, LinkState, MarineFault, MarineSafetyState


def test_authentication_and_role_authorization():
    auth = StaticTokenAuthenticator(b"session-secret", clock=lambda: 100.0)
    token = auth.issue("op1", MarineRole.OPERATOR, ttl_s=60.0)
    supervisor = MarineSafetySupervisor(authenticator=auth, clock=lambda: 100.0)
    principal = supervisor.authenticate(token, 100.0)
    assert principal is not None and principal.actor == "op1"
    assert supervisor.authorize(principal, MarinePermission.ESTOP) is True
    assert supervisor.authorize(principal, MarinePermission.ESTOP_RESET) is False
    assert supervisor.authenticate(token, 200.0) is None
    assert supervisor.authenticate("forged.token.value", 100.0) is None
    assert supervisor.authorize(None, MarinePermission.COMMAND_CONTROL) is False


def test_software_estop_latch_and_reset_authority():
    auth = StaticTokenAuthenticator(b"k", clock=lambda: 0.0)
    supervisor = MarineSafetySupervisor(authenticator=auth, clock=lambda: 0.0)
    operator = Principal("op", MarineRole.OPERATOR)
    supervisor2 = supervisor
    assert supervisor2.engage_estop(operator, "test") is True
    assert supervisor2.state is MarineSafetyState.ESTOP_SOFTWARE
    assert supervisor2.reset_estop(operator) is False
    super_principal = Principal("sup", MarineRole.SUPERVISOR)
    assert supervisor2.reset_estop(super_principal) is True
    assert supervisor2.state is MarineSafetyState.NOMINAL
    assert any(r.action == "engage_estop_software" for r in supervisor2.audit_log())


def test_secure_config_and_input_validation():
    ok, issues = validate_marine_config({"depth": 10.0, "nested": {"current": 0.5}})
    assert ok is True and issues == ()
    ok, issues = validate_marine_config({"api_key": "plaintext"})
    assert ok is False and any("plaintext secret" in i for i in issues)
    ok, issues = validate_marine_config({"value": float("nan")})
    assert ok is False and any("non-finite" in i for i in issues)
    ok, issues = validate_command_input({"depth_m": 10.0})
    assert ok is True
    ok, issues = validate_command_input({"__ssd_approval": "forged"})
    assert ok is False
    ok, issues = validate_command_input({"position_source": "UNDERWATER_GNSS"})
    assert ok is False
    ok, issues = validate_command_input({"depth_m": float("inf")})
    assert ok is False


def test_watchdog_and_comm_loss_degraded_state():
    watchdog = MarineWatchdog(timeout_s=2.0)
    supervisor = MarineSafetySupervisor(watchdog=watchdog, clock=lambda: 0.0)
    supervisor.heartbeat(0.0)
    nominal = supervisor.evaluate(now_s=1.0, link_state=LinkState.CONNECTED)
    assert nominal.state is MarineSafetyState.NOMINAL
    expired = supervisor.evaluate(now_s=5.0, link_state=LinkState.CONNECTED)
    assert expired.watchdog_expired is True
    assert expired.comm_loss is True
    assert "WATCHDOG_EXPIRED" in expired.alarms
    supervisor.on_comm_restored()
    supervisor.heartbeat(5.0)
    recovered = supervisor.evaluate(now_s=5.1, link_state=LinkState.CONNECTED)
    assert recovered.degraded is False


def test_safety_decisions_for_battery_depth_geofence_leak():
    supervisor = MarineSafetySupervisor(clock=lambda: 0.0)
    battery = supervisor.evaluate(
        now_s=0.0, battery_pct=15.0, battery_reserve_pct=20.0, mission_active=True
    )
    assert "BATTERY_RESERVE_WARNING" in battery.alarms
    assert battery.abort_recommended is True
    depth = supervisor.evaluate(now_s=0.0, depth_limit_breached=True)
    assert depth.abort_recommended is True
    geofence = supervisor.evaluate(now_s=0.0, geofence_breached=True)
    assert geofence.abort_recommended is True
    leak = supervisor.evaluate(now_s=0.0, leak_detected=True)
    assert leak.recovery_recommended is True
    supervisor.report_fault(
        MarineFault("TEST_CRIT", FaultSeverity.CRITICAL, "test", "critical simulated fault")
    )
    fault_state = supervisor.evaluate(now_s=0.0)
    assert fault_state.state is MarineSafetyState.FAULT
