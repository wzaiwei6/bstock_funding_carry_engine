from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from bstock_funding_carry.config import (
    AppConfig,
    BinanceCredentials,
    ExecutionConfig,
    LiveConfig,
    NotificationConfig,
    RiskConfig,
    StrategyConfig,
)
from bstock_funding_carry.models import RunMode
from bstock_funding_carry.reporting.report import generate_acceptance_report
from bstock_funding_carry.storage.database import Database

NOW = datetime(2026, 7, 17, 12, tzinfo=UTC)


def app_config(tmp_path: Path) -> AppConfig:
    return AppConfig(
        run_mode=RunMode.PAPER,
        database_path=tmp_path / "ledger.db",
        report_directory=tmp_path / "reports",
        strategy=StrategyConfig(scan_interval_seconds=3600),
        risk=RiskConfig(),
        execution=ExecutionConfig(),
        live=LiveConfig(
            enabled=True,
            capital_budget_usdt=Decimal("100"),
            approval_manifest_path=tmp_path / "live-approval.json",
            canary_promotion_path=tmp_path / "live-promotion.json",
        ),
        notifications=NotificationConfig(),
        credentials=BinanceCredentials(),
    )


def populate_passing_ledger(config: AppConfig) -> None:
    database = Database(config.database_path)
    database.initialize()
    start = NOW - timedelta(hours=72)
    with database.transaction() as connection:
        for index in range(73):
            observed = start + timedelta(hours=index)
            connection.execute(
                "INSERT INTO runtime_heartbeats VALUES (?, 'paper', 1, '[]', ?)",
                (f"heartbeat-{index}", observed.isoformat()),
            )
        for index in range(3):
            position_id = f"paper-position-{index}"
            connection.execute(
                """
                INSERT INTO positions VALUES (
                    ?, 'TSLA', 'TSLAB/USDT', 'TSLA/USDT:USDT', 'flat',
                    '0', '0', '0', '0', ?, ?, '20', '{}'
                )
                """,
                (position_id, start.isoformat(), NOW.isoformat()),
            )
            connection.execute(
                """
                INSERT INTO position_transitions(
                    position_id, symbol, from_state, to_state, reason, event_time
                ) VALUES (?, 'TSLA', 'hedging_perpetual', 'open', 'test', ?)
                """,
                (position_id, (start + timedelta(hours=index)).isoformat()),
            )
            connection.execute(
                """
                INSERT INTO position_transitions(
                    position_id, symbol, from_state, to_state, reason, event_time
                ) VALUES (?, 'TSLA', 'closing_spot', 'flat', 'test', ?)
                """,
                (position_id, (start + timedelta(hours=index + 1)).isoformat()),
            )
            trades = (
                ("spot", "buy", "100"),
                ("spot", "sell", "101"),
                ("perpetual", "sell", "100"),
                ("perpetual", "buy", "99"),
            )
            for trade_index, (market, side, price) in enumerate(trades):
                client_id = f"client-{index}-{trade_index}"
                connection.execute(
                    """
                    INSERT INTO order_intents VALUES (
                        ?, ?, ?, 'TSLA', ?, ?, '1', ?, 0, 'filled', 'exchange', NULL, ?, ?
                    )
                    """,
                    (
                        f"intent-{index}-{trade_index}",
                        client_id,
                        position_id,
                        market,
                        side,
                        price,
                        start.isoformat(),
                        start.isoformat(),
                    ),
                )
                connection.execute(
                    "INSERT INTO fills VALUES (?, ?, 'TSLA', ?, '1', ?, '0.1', ?)",
                    (
                        f"fill-{index}-{trade_index}",
                        client_id,
                        side,
                        price,
                        (start + timedelta(hours=index, minutes=trade_index)).isoformat(),
                    ),
                )
        for index in range(6):
            connection.execute(
                "INSERT INTO funding_ledger VALUES (?, 'position-0', 'TSLA', '0.001', "
                "'0.1', ?, 'paper')",
                (f"funding-{index}", (start + timedelta(hours=index * 8)).isoformat()),
            )
        connection.execute(
            "INSERT INTO strategy_decisions VALUES "
            "('decision-1', 'TSLA', 'selected', '[]', '1', '100', ?)",
            (start.isoformat(),),
        )
        connection.execute(
            "INSERT INTO risk_snapshots VALUES "
            "('risk-1', '3.1', '1000', '100', '500', 'normal', '[]', ?)",
            (start.isoformat(),),
        )


def test_matching_markdown_and_json_report_pass_strict_checks(tmp_path: Path) -> None:
    config = app_config(tmp_path)
    populate_passing_ledger(config)
    artifacts = generate_acceptance_report(config, Path.cwd(), clock=lambda: NOW)
    payload = json.loads(artifacts.json_path.read_text(encoding="utf-8"))
    markdown = artifacts.markdown_path.read_text(encoding="utf-8")
    assert artifacts.report.passed
    assert payload["report_digest"] == artifacts.report.report_digest
    assert payload["code_digest"] == artifacts.report.code_digest
    assert artifacts.report.code_digest != "UNVERIFIED"
    assert artifacts.report.report_digest in markdown
    assert artifacts.report.code_digest in markdown
    assert "**Overall result:** `PASS`" in markdown
    assert artifacts.report.pnl.net_pnl_usdt > 0


def test_empty_ledger_report_fails_without_inventing_evidence(tmp_path: Path) -> None:
    config = app_config(tmp_path)
    artifacts = generate_acceptance_report(config, Path.cwd(), clock=lambda: NOW)
    assert not artifacts.report.passed
    assert all(check.actual for check in artifacts.report.checks)
