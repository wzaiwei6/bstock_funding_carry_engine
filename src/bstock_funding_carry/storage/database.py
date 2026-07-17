"""Transactional SQLite database and schema management."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 1


SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS strategy_decisions (
    decision_id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    decision TEXT NOT NULL,
    reasons_json TEXT NOT NULL,
    expected_net_profit TEXT,
    net_edge_bps TEXT,
    observed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS positions (
    position_id TEXT PRIMARY KEY,
    underlying TEXT NOT NULL,
    spot_symbol TEXT NOT NULL,
    perpetual_symbol TEXT NOT NULL,
    state TEXT NOT NULL,
    spot_quantity TEXT NOT NULL,
    perpetual_quantity TEXT NOT NULL,
    spot_notional_usdt TEXT NOT NULL,
    perpetual_notional_usdt TEXT NOT NULL,
    opened_at TEXT,
    updated_at TEXT NOT NULL,
    expected_net_edge_bps TEXT NOT NULL,
    metadata_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS position_transitions (
    transition_id INTEGER PRIMARY KEY AUTOINCREMENT,
    position_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    from_state TEXT NOT NULL,
    to_state TEXT NOT NULL,
    reason TEXT NOT NULL,
    event_time TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS order_intents (
    intent_id TEXT PRIMARY KEY,
    client_order_id TEXT NOT NULL UNIQUE,
    position_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    market TEXT NOT NULL,
    side TEXT NOT NULL,
    quantity TEXT NOT NULL,
    limit_price TEXT NOT NULL,
    reduce_only INTEGER NOT NULL,
    state TEXT NOT NULL,
    exchange_order_id TEXT,
    message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS order_events (
    event_key TEXT PRIMARY KEY,
    client_order_id TEXT NOT NULL,
    state TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    event_time TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fills (
    fill_id TEXT PRIMARY KEY,
    client_order_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    quantity TEXT NOT NULL,
    price TEXT NOT NULL,
    fee_usdt TEXT NOT NULL,
    filled_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS funding_ledger (
    ledger_id TEXT PRIMARY KEY,
    position_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    rate TEXT NOT NULL,
    amount_usdt TEXT NOT NULL,
    settlement_time TEXT NOT NULL,
    mode TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runtime_heartbeats (
    heartbeat_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    healthy INTEGER NOT NULL,
    reasons_json TEXT NOT NULL,
    observed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS risk_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    uni_mmr TEXT NOT NULL,
    equity_usdt TEXT NOT NULL,
    maintenance_margin_usdt TEXT NOT NULL,
    available_balance_usdt TEXT NOT NULL,
    tier TEXT NOT NULL,
    reasons_json TEXT NOT NULL,
    observed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS incidents (
    incident_id TEXT PRIMARY KEY,
    severity TEXT NOT NULL,
    category TEXT NOT NULL,
    symbol TEXT,
    message TEXT NOT NULL,
    resolved INTEGER NOT NULL DEFAULT 0,
    occurred_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS reports (
    report_digest TEXT PRIMARY KEY,
    report_json TEXT NOT NULL,
    report_markdown TEXT NOT NULL,
    passed INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS live_approvals (
    approval_digest TEXT PRIMARY KEY,
    report_digest TEXT NOT NULL,
    git_revision TEXT NOT NULL,
    config_digest TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    revoked_at TEXT
);

CREATE TABLE IF NOT EXISTS canary_promotions (
    promotion_digest TEXT PRIMARY KEY,
    approval_digest TEXT NOT NULL,
    canary_position_id TEXT NOT NULL,
    promoted_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_positions_state ON positions(state);
CREATE INDEX IF NOT EXISTS idx_orders_state ON order_intents(state);
CREATE INDEX IF NOT EXISTS idx_transitions_position ON position_transitions(position_id);
CREATE INDEX IF NOT EXISTS idx_funding_position ON funding_ledger(position_id);
CREATE INDEX IF NOT EXISTS idx_heartbeats_time ON runtime_heartbeats(observed_at);
CREATE INDEX IF NOT EXISTS idx_incidents_resolved ON incidents(resolved);
"""


class Database:
    """Own database initialization and short-lived transactional connections."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def initialize(self) -> None:
        """Create or validate the schema atomically."""

        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as connection:
            connection.executescript(SCHEMA)
            row = connection.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO schema_version(version) VALUES (?)", (SCHEMA_VERSION,)
                )
            elif int(row["version"]) != SCHEMA_VERSION:
                raise RuntimeError(
                    f"unsupported database schema version: {row['version']}; "
                    f"expected {SCHEMA_VERSION}"
                )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Yield a connection whose changes commit or roll back as one unit."""

        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("BEGIN IMMEDIATE")
            yield connection
        except BaseException:
            connection.rollback()
            raise
        else:
            connection.commit()
        finally:
            connection.close()

    def integrity_check(self) -> bool:
        """Return whether SQLite reports a healthy database."""

        with sqlite3.connect(self.path, timeout=30) as connection:
            row = connection.execute("PRAGMA integrity_check").fetchone()
        return row is not None and row[0] == "ok"
