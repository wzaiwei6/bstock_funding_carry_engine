import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from test_report import NOW, app_config, populate_passing_ledger

from bstock_funding_carry.models import MarketKind, OrderIntent, Side
from bstock_funding_carry.reporting.approval import (
    approve_live,
    evaluate_live_gate,
    promote_live,
)
from bstock_funding_carry.reporting.report import generate_acceptance_report


def intent() -> OrderIntent:
    return OrderIntent(
        "intent-live",
        "client-live",
        "TSLAB/USDT",
        MarketKind.SPOT,
        Side.BUY,
        Decimal("0.5"),
        Decimal("200"),
        False,
        datetime(2026, 7, 17, tzinfo=UTC),
    )


def test_passing_report_binds_approval_and_canary_gate(tmp_path: Path) -> None:
    config = app_config(tmp_path)
    populate_passing_ledger(config)
    report = generate_acceptance_report(config, Path.cwd(), clock=lambda: NOW)
    approval = approve_live(config, report.json_path, Path.cwd(), clock=lambda: NOW)
    gate = evaluate_live_gate(
        config,
        Path.cwd(),
        intent(),
        open_position_count=1,
    )
    assert approval.path.exists()
    assert gate.allowed
    assert not gate.canary_promoted


def test_tampered_or_failing_report_cannot_be_approved(tmp_path: Path) -> None:
    config = app_config(tmp_path)
    report = generate_acceptance_report(config, Path.cwd(), clock=lambda: NOW)
    with pytest.raises(ValueError, match="passing"):
        approve_live(config, report.json_path, Path.cwd(), clock=lambda: NOW)
    payload = json.loads(report.json_path.read_text(encoding="utf-8"))
    payload["passed"] = True
    report.json_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="digest"):
        approve_live(config, report.json_path, Path.cwd(), clock=lambda: NOW)


def test_clean_canary_requires_manual_promotion(tmp_path: Path) -> None:
    config = app_config(tmp_path)
    populate_passing_ledger(config)
    report = generate_acceptance_report(config, Path.cwd(), clock=lambda: NOW)
    approve_live(config, report.json_path, Path.cwd(), clock=lambda: NOW)
    promotion = promote_live(config, "position-0", Path.cwd(), clock=lambda: NOW)
    gate = evaluate_live_gate(
        config,
        Path.cwd(),
        intent(),
        open_position_count=1,
    )
    assert promotion.path.exists()
    assert gate.allowed and gate.canary_promoted


def test_missing_approval_blocks_entry_but_not_owned_risk_exit(tmp_path: Path) -> None:
    config = app_config(tmp_path)
    blocked = evaluate_live_gate(config, Path.cwd(), intent(), open_position_count=0)
    assert not blocked.allowed
    exit_intent = OrderIntent(
        "intent-exit",
        "client-exit",
        "TSLAB/USDT",
        MarketKind.SPOT,
        Side.SELL,
        Decimal("0.5"),
        Decimal("190"),
        False,
        datetime(2026, 7, 17, tzinfo=UTC),
    )
    risk_exit = evaluate_live_gate(config, Path.cwd(), exit_intent, open_position_count=1)
    assert risk_exit.allowed
