"""Pure strict-paper acceptance checks and forced risk scenarios."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from bstock_funding_carry.config import RiskConfig
from bstock_funding_carry.models import AccountSnapshot, RiskTier
from bstock_funding_carry.risk.manager import RiskManager


@dataclass(frozen=True, slots=True)
class AcceptanceEvidence:
    """Aggregated paper evidence used by every acceptance check."""

    window_start: datetime | None
    window_end: datetime | None
    heartbeat_count: int
    unhealthy_heartbeats: int
    maximum_heartbeat_gap_seconds: Decimal | None
    allowed_heartbeat_gap_seconds: Decimal
    completed_cycles: int
    finalized_funding_events: int
    net_pnl_usdt: Decimal
    unresolved_one_leg_incidents: int
    unresolved_state_incidents: int
    forced_risk_tests_passed: bool
    forced_risk_failures: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AcceptanceCheck:
    """One independently auditable PASS/FAIL result."""

    check_id: str
    passed: bool
    requirement: str
    actual: str
    reason: str


def evaluate_acceptance(evidence: AcceptanceEvidence) -> tuple[AcceptanceCheck, ...]:
    """Evaluate every approved condition without weakening missing evidence."""

    duration = _duration(evidence.window_start, evidence.window_end)
    gap_valid = (
        evidence.maximum_heartbeat_gap_seconds is not None
        and evidence.maximum_heartbeat_gap_seconds <= evidence.allowed_heartbeat_gap_seconds
    )
    continuous = (
        duration >= timedelta(hours=72)
        and evidence.heartbeat_count >= 2
        and evidence.unhealthy_heartbeats == 0
        and gap_valid
    )
    return (
        AcceptanceCheck(
            "continuous_operation",
            continuous,
            "at least 72 continuous hours with no unhealthy or oversized heartbeat gap",
            (
                f"duration={_hours(duration)}h, heartbeats={evidence.heartbeat_count}, "
                f"unhealthy={evidence.unhealthy_heartbeats}, "
                f"max_gap={evidence.maximum_heartbeat_gap_seconds} seconds"
            ),
            (
                "continuous runtime evidence is complete"
                if continuous
                else "runtime evidence is incomplete"
            ),
        ),
        _minimum_check(
            "complete_cycles",
            evidence.completed_cycles,
            3,
            "complete open-to-flat paper cycles",
        ),
        _minimum_check(
            "funding_settlements",
            evidence.finalized_funding_events,
            6,
            "finalized funding settlement records",
        ),
        AcceptanceCheck(
            "cost_complete_pnl",
            evidence.net_pnl_usdt > 0,
            "aggregate net P&L after execution prices, fees, and funding must be positive",
            f"{evidence.net_pnl_usdt} USDT",
            (
                "cost-complete net P&L is positive"
                if evidence.net_pnl_usdt > 0
                else "cost-complete net P&L is not positive"
            ),
        ),
        _zero_check(
            "one_leg_exposure",
            evidence.unresolved_one_leg_incidents,
            "unresolved one-leg exposure incidents above five seconds",
        ),
        _zero_check(
            "state_integrity",
            evidence.unresolved_state_incidents,
            "unresolved state, idempotency, recovery, or unknown-order incidents",
        ),
        AcceptanceCheck(
            "forced_risk_scenarios",
            evidence.forced_risk_tests_passed,
            "all deterministic risk-tier and emergency-event scenarios must pass",
            (
                "all passed"
                if evidence.forced_risk_tests_passed
                else "; ".join(evidence.forced_risk_failures) or "failed"
            ),
            (
                "forced risk behavior matches policy"
                if evidence.forced_risk_tests_passed
                else "one or more forced risk scenarios failed"
            ),
        ),
    )


def run_forced_risk_tests(config: RiskConfig) -> tuple[bool, tuple[str, ...]]:
    """Exercise exact normal/freeze/reduce/emergency branches at report time."""

    manager = RiskManager(config)
    now = datetime.now().astimezone()
    freeze_value = (config.entry_uni_mmr + config.freeze_uni_mmr) / Decimal("2")
    reduce_value = (config.freeze_uni_mmr + config.emergency_uni_mmr) / Decimal("2")
    scenarios = (
        ("normal", config.entry_uni_mmr, (), RiskTier.NORMAL),
        ("freeze", freeze_value, (), RiskTier.FREEZE),
        ("reduce", reduce_value, (), RiskTier.REDUCE),
        ("emergency_threshold", config.emergency_uni_mmr, (), RiskTier.EMERGENCY),
        ("exchange_event", config.entry_uni_mmr, ("MARGIN_CALL",), RiskTier.EMERGENCY),
    )
    failures: list[str] = []
    for name, uni_mmr, events, expected in scenarios:
        snapshot = AccountSnapshot(
            uni_mmr=uni_mmr,
            equity_usdt=Decimal("1000"),
            maintenance_margin_usdt=Decimal("100"),
            available_balance_usdt=Decimal("500"),
            positions=(),
            observed_at=now,
        )
        actual = manager.account_decision(snapshot, (), risk_events=events).tier
        if actual is not expected:
            failures.append(f"{name}: expected {expected.value}, got {actual.value}")
    return not failures, tuple(failures)


def _minimum_check(
    check_id: str,
    actual: int,
    minimum: int,
    label: str,
) -> AcceptanceCheck:
    passed = actual >= minimum
    return AcceptanceCheck(
        check_id,
        passed,
        f"at least {minimum} {label}",
        str(actual),
        f"{label} requirement {'met' if passed else 'not met'}",
    )


def _zero_check(check_id: str, actual: int, label: str) -> AcceptanceCheck:
    passed = actual == 0
    return AcceptanceCheck(
        check_id,
        passed,
        f"zero {label}",
        str(actual),
        f"{label}: {'none' if passed else actual}",
    )


def _duration(start: datetime | None, end: datetime | None) -> timedelta:
    if start is None or end is None or end < start:
        return timedelta(0)
    return end - start


def _hours(value: timedelta) -> str:
    return str(Decimal(str(value.total_seconds())) / Decimal("3600"))
