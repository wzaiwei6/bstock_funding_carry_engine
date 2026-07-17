import sqlite3
from pathlib import Path

import pytest

from bstock_funding_carry.storage.database import SCHEMA_VERSION, Database


def test_database_initializes_and_passes_integrity_check(tmp_path: Path) -> None:
    database = Database(tmp_path / "ledger.db")
    database.initialize()

    with sqlite3.connect(database.path) as connection:
        version = connection.execute("SELECT version FROM schema_version").fetchone()

    assert version == (SCHEMA_VERSION,)
    assert database.integrity_check()


def test_transaction_rolls_back_on_error(tmp_path: Path) -> None:
    database = Database(tmp_path / "ledger.db")
    database.initialize()

    with pytest.raises(RuntimeError, match="stop"), database.transaction() as connection:
        connection.execute(
            """
            INSERT INTO incidents(
                incident_id, severity, category, message, occurred_at
            ) VALUES ('id', 'high', 'test', 'message', '2026-01-01T00:00:00+00:00')
            """
        )
        raise RuntimeError("stop")

    with database.transaction() as connection:
        count = connection.execute("SELECT COUNT(*) FROM incidents").fetchone()[0]
    assert count == 0


def test_schema_version_mismatch_fails_closed(tmp_path: Path) -> None:
    database = Database(tmp_path / "ledger.db")
    database.initialize()
    with database.transaction() as connection:
        connection.execute("UPDATE schema_version SET version=999")

    with pytest.raises(RuntimeError, match="unsupported database schema"):
        database.initialize()
