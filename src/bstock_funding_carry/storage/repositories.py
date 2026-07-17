"""Typed repositories for the local strategy audit ledger."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from bstock_funding_carry.models import (
    AccountSnapshot,
    EdgeEstimate,
    Fill,
    OrderIntent,
    OrderResult,
    OrderState,
    PairedPosition,
    PositionState,
    RiskDecision,
    RunMode,
)
from bstock_funding_carry.storage.database import Database


@dataclass(frozen=True, slots=True)
class StoredOrder:
    """Minimal persisted order view for reconciliation."""

    intent_id: str
    client_order_id: str
    position_id: str
    symbol: str
    state: OrderState
    exchange_order_id: str | None
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class StoredPosition:
    """Minimal persisted paired-position view for recovery."""

    position_id: str
    underlying: str
    spot_symbol: str
    perpetual_symbol: str
    state: PositionState
    spot_quantity: Decimal
    perpetual_quantity: Decimal
    spot_notional_usdt: Decimal
    perpetual_notional_usdt: Decimal
    updated_at: datetime


class LedgerRepository:
    """Persist trading intent and evidence without exchange side effects."""

    def __init__(self, database: Database) -> None:
        self.database = database

    def record_decision(self, decision_id: str, estimate: EdgeEstimate, decision: str) -> None:
        reasons = json.dumps(estimate.rejection_reasons, separators=(",", ":"))
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO strategy_decisions(
                    decision_id, symbol, decision, reasons_json, expected_net_profit,
                    net_edge_bps, observed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    decision_id,
                    estimate.pair.perpetual.symbol,
                    decision,
                    reasons,
                    str(estimate.expected_net_profit),
                    str(estimate.net_edge_bps),
                    _timestamp(estimate.calculated_at),
                ),
            )

    def upsert_position(self, position: PairedPosition) -> None:
        metadata = json.dumps(position.metadata, sort_keys=True, separators=(",", ":"))
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO positions(
                    position_id, underlying, spot_symbol, perpetual_symbol, state,
                    spot_quantity, perpetual_quantity, spot_notional_usdt,
                    perpetual_notional_usdt, opened_at, updated_at,
                    expected_net_edge_bps, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(position_id) DO UPDATE SET
                    state=excluded.state,
                    spot_quantity=excluded.spot_quantity,
                    perpetual_quantity=excluded.perpetual_quantity,
                    spot_notional_usdt=excluded.spot_notional_usdt,
                    perpetual_notional_usdt=excluded.perpetual_notional_usdt,
                    opened_at=excluded.opened_at,
                    updated_at=excluded.updated_at,
                    expected_net_edge_bps=excluded.expected_net_edge_bps,
                    metadata_json=excluded.metadata_json
                """,
                (
                    position.position_id,
                    position.pair.underlying,
                    position.pair.spot.symbol,
                    position.pair.perpetual.symbol,
                    position.state.value,
                    str(position.spot_quantity),
                    str(position.perpetual_quantity),
                    str(position.spot_notional_usdt),
                    str(position.perpetual_notional_usdt),
                    _optional_timestamp(position.opened_at),
                    _timestamp(position.updated_at),
                    str(position.expected_net_edge_bps),
                    metadata,
                ),
            )

    def record_transition(
        self,
        position_id: str,
        symbol: str,
        from_state: PositionState,
        to_state: PositionState,
        reason: str,
        event_time: datetime,
    ) -> None:
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO position_transitions(
                    position_id, symbol, from_state, to_state, reason, event_time
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    position_id,
                    symbol,
                    from_state.value,
                    to_state.value,
                    reason,
                    _timestamp(event_time),
                ),
            )

    def save_order_intent(self, intent: OrderIntent, position_id: str) -> None:
        """Persist intent exactly once before an exchange call."""

        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO order_intents(
                    intent_id, client_order_id, position_id, symbol, market, side,
                    quantity, limit_price, reduce_only, state, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    intent.intent_id,
                    intent.client_order_id,
                    position_id,
                    intent.symbol,
                    intent.market.value,
                    intent.side.value,
                    str(intent.quantity),
                    str(intent.limit_price),
                    int(intent.reduce_only),
                    OrderState.INTENT.value,
                    _timestamp(intent.created_at),
                    _timestamp(intent.created_at),
                ),
            )

    def record_order_result(
        self,
        event_key: str,
        result: OrderResult,
        event_time: datetime,
    ) -> bool:
        """Apply an idempotent order event and its fills."""

        payload = json.dumps(
            {
                "exchange_order_id": result.exchange_order_id,
                "message": result.message,
                "filled_quantity": str(result.filled_quantity),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        with self.database.transaction() as connection:
            inserted = connection.execute(
                """
                INSERT OR IGNORE INTO order_events(
                    event_key, client_order_id, state, payload_json, event_time
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    event_key,
                    result.client_order_id,
                    result.state.value,
                    payload,
                    _timestamp(event_time),
                ),
            ).rowcount
            if inserted == 0:
                return False
            updated = connection.execute(
                """
                UPDATE order_intents
                SET state=?, exchange_order_id=?, message=?, updated_at=?
                WHERE client_order_id=?
                """,
                (
                    result.state.value,
                    result.exchange_order_id,
                    result.message,
                    _timestamp(event_time),
                    result.client_order_id,
                ),
            ).rowcount
            if updated != 1:
                raise LookupError(f"unknown client order ID: {result.client_order_id}")
            for fill in result.fills:
                self._insert_fill(connection, fill)
        return True

    def _insert_fill(self, connection: sqlite3.Connection, fill: Fill) -> None:
        connection.execute(
            """
            INSERT OR IGNORE INTO fills(
                fill_id, client_order_id, symbol, side, quantity, price, fee_usdt, filled_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                fill.fill_id,
                fill.client_order_id,
                fill.symbol,
                fill.side.value,
                str(fill.quantity),
                str(fill.price),
                str(fill.fee_usdt),
                _timestamp(fill.filled_at),
            ),
        )

    def unknown_orders(self) -> tuple[StoredOrder, ...]:
        with self.database.transaction() as connection:
            rows = connection.execute(
                """
                SELECT intent_id, client_order_id, position_id, symbol, state,
                       exchange_order_id, updated_at
                FROM order_intents WHERE state=? ORDER BY updated_at
                """,
                (OrderState.UNKNOWN.value,),
            ).fetchall()
        return tuple(
            StoredOrder(
                intent_id=str(row["intent_id"]),
                client_order_id=str(row["client_order_id"]),
                position_id=str(row["position_id"]),
                symbol=str(row["symbol"]),
                state=OrderState(str(row["state"])),
                exchange_order_id=(
                    None if row["exchange_order_id"] is None else str(row["exchange_order_id"])
                ),
                updated_at=_parse_timestamp(str(row["updated_at"])),
            )
            for row in rows
        )

    def non_terminal_positions(self) -> tuple[StoredPosition, ...]:
        with self.database.transaction() as connection:
            rows = connection.execute(
                """
                SELECT position_id, underlying, spot_symbol, perpetual_symbol, state,
                       spot_quantity, perpetual_quantity, spot_notional_usdt,
                       perpetual_notional_usdt, updated_at
                FROM positions WHERE state != ? ORDER BY updated_at
                """,
                (PositionState.FLAT.value,),
            ).fetchall()
        return tuple(
            StoredPosition(
                position_id=str(row["position_id"]),
                underlying=str(row["underlying"]),
                spot_symbol=str(row["spot_symbol"]),
                perpetual_symbol=str(row["perpetual_symbol"]),
                state=PositionState(str(row["state"])),
                spot_quantity=Decimal(str(row["spot_quantity"])),
                perpetual_quantity=Decimal(str(row["perpetual_quantity"])),
                spot_notional_usdt=Decimal(str(row["spot_notional_usdt"])),
                perpetual_notional_usdt=Decimal(str(row["perpetual_notional_usdt"])),
                updated_at=_parse_timestamp(str(row["updated_at"])),
            )
            for row in rows
        )

    def record_risk_snapshot(
        self,
        snapshot_id: str,
        snapshot: AccountSnapshot,
        decision: RiskDecision,
    ) -> None:
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO risk_snapshots(
                    snapshot_id, uni_mmr, equity_usdt, maintenance_margin_usdt,
                    available_balance_usdt, tier, reasons_json, observed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot_id,
                    str(snapshot.uni_mmr),
                    str(snapshot.equity_usdt),
                    str(snapshot.maintenance_margin_usdt),
                    str(snapshot.available_balance_usdt),
                    decision.tier.value,
                    json.dumps(decision.reasons, separators=(",", ":")),
                    _timestamp(snapshot.observed_at),
                ),
            )

    def record_funding(
        self,
        ledger_id: str,
        position_id: str,
        symbol: str,
        rate: Decimal,
        amount_usdt: Decimal,
        settlement_time: datetime,
        mode: RunMode,
    ) -> None:
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO funding_ledger(
                    ledger_id, position_id, symbol, rate, amount_usdt, settlement_time, mode
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ledger_id,
                    position_id,
                    symbol,
                    str(rate),
                    str(amount_usdt),
                    _timestamp(settlement_time),
                    mode.value,
                ),
            )

    def record_heartbeat(
        self,
        heartbeat_id: str,
        mode: RunMode,
        healthy: bool,
        reasons: tuple[str, ...],
        observed_at: datetime,
    ) -> None:
        """Record one scheduler cycle for strict continuity checks."""

        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO runtime_heartbeats(
                    heartbeat_id, mode, healthy, reasons_json, observed_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    heartbeat_id,
                    mode.value,
                    int(healthy),
                    json.dumps(reasons, separators=(",", ":")),
                    _timestamp(observed_at),
                ),
            )

    def record_report(
        self,
        report_digest: str,
        report_json: str,
        report_markdown: str,
        passed: bool,
        created_at: datetime,
    ) -> None:
        """Persist an immutable acceptance artifact."""

        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO reports(
                    report_digest, report_json, report_markdown, passed, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    report_digest,
                    report_json,
                    report_markdown,
                    int(passed),
                    _timestamp(created_at),
                ),
            )

    def record_live_approval(
        self,
        approval_digest: str,
        report_digest: str,
        git_revision: str,
        config_digest: str,
        approved_at: datetime,
    ) -> None:
        """Persist a manual live approval bound to report, code, and config."""

        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO live_approvals(
                    approval_digest, report_digest, git_revision, config_digest, approved_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    approval_digest,
                    report_digest,
                    git_revision,
                    config_digest,
                    _timestamp(approved_at),
                ),
            )

    def record_canary_promotion(
        self,
        promotion_digest: str,
        approval_digest: str,
        canary_position_id: str,
        promoted_at: datetime,
    ) -> None:
        """Persist an explicit clean-canary promotion."""

        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO canary_promotions(
                    promotion_digest, approval_digest, canary_position_id, promoted_at
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    promotion_digest,
                    approval_digest,
                    canary_position_id,
                    _timestamp(promoted_at),
                ),
            )

    def record_incident(
        self,
        incident_id: str,
        severity: str,
        category: str,
        message: str,
        occurred_at: datetime,
        symbol: str | None = None,
    ) -> None:
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT OR IGNORE INTO incidents(
                    incident_id, severity, category, symbol, message, occurred_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (incident_id, severity, category, symbol, message, _timestamp(occurred_at)),
            )


def _timestamp(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(UTC).isoformat()


def _optional_timestamp(value: datetime | None) -> str | None:
    return None if value is None else _timestamp(value)


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("persisted timestamp is not timezone-aware")
    return parsed.astimezone(UTC)
