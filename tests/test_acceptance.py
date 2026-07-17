from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from bstock_funding_carry.config import RiskConfig
from bstock_funding_carry.reporting.acceptance import (
    AcceptanceEvidence,
    evaluate_acceptance,
    run_forced_risk_tests,
)

NOW = datetime(2026, 7, 17, tzinfo=UTC)


def passing_evidence() -> AcceptanceEvidence:
    return AcceptanceEvidence(
        window_start=NOW - timedelta(hours=72),
        window_end=NOW,
        heartbeat_count=73,
        unhealthy_heartbeats=0,
        maximum_heartbeat_gap_seconds=Decimal("3600"),
        allowed_heartbeat_gap_seconds=Decimal("7200"),
        completed_cycles=3,
        finalized_funding_events=6,
        net_pnl_usdt=Decimal("1"),
        unresolved_one_leg_incidents=0,
        unresolved_state_incidents=0,
        forced_risk_tests_passed=True,
    )


def test_all_strict_checks_pass_only_with_complete_evidence() -> None:
    checks = evaluate_acceptance(passing_evidence())
    assert len(checks) == 7
    assert all(check.passed for check in checks)


def test_missing_time_and_negative_pnl_fail_independently() -> None:
    evidence = passing_evidence()
    failed = replace(
        evidence,
        window_start=NOW - timedelta(hours=71),
        net_pnl_usdt=Decimal("0"),
    )
    checks = {check.check_id: check for check in evaluate_acceptance(failed)}
    assert not checks["continuous_operation"].passed
    assert not checks["cost_complete_pnl"].passed


def test_forced_risk_scenarios_cover_all_tiers() -> None:
    passed, failures = run_forced_risk_tests(RiskConfig())
    assert passed
    assert not failures
