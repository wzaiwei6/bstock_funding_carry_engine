import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from bstock_funding_carry.models import (
    Fill,
    MarketKind,
    OrderIntent,
    OrderResult,
    OrderState,
    PairedPosition,
    PairMapping,
    PositionState,
    Side,
    SymbolRules,
)
from bstock_funding_carry.storage.database import Database
from bstock_funding_carry.storage.repositories import LedgerRepository

NOW = datetime(2026, 7, 17, tzinfo=UTC)


def repository(tmp_path: Path) -> LedgerRepository:
    database = Database(tmp_path / "ledger.db")
    database.initialize()
    return LedgerRepository(database)


def intent(client_order_id: str = "client-1") -> OrderIntent:
    return OrderIntent(
        intent_id=f"intent-{client_order_id}",
        client_order_id=client_order_id,
        symbol="TSLAB/USDT",
        market=MarketKind.SPOT,
        side=Side.BUY,
        quantity=Decimal("1"),
        limit_price=Decimal("100"),
        reduce_only=False,
        created_at=NOW,
    )


def pair() -> PairMapping:
    common = {
        "quote": "USDT",
        "price_step": Decimal("0.01"),
        "quantity_step": Decimal("0.001"),
        "min_quantity": Decimal("0.001"),
        "min_notional": Decimal("5"),
    }
    return PairMapping(
        underlying="TSLA",
        spot=SymbolRules(
            symbol="TSLAB/USDT", base="TSLAB", kind=MarketKind.SPOT, **common
        ),
        perpetual=SymbolRules(
            symbol="TSLA/USDT:USDT",
            base="TSLA",
            kind=MarketKind.PERPETUAL,
            **common,
        ),
    )


def test_order_intent_client_id_is_unique(tmp_path: Path) -> None:
    ledger = repository(tmp_path)
    ledger.save_order_intent(intent(), "position-1")

    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        ledger.save_order_intent(intent(), "position-1")


def test_order_event_is_idempotent_and_fills_are_not_duplicated(tmp_path: Path) -> None:
    ledger = repository(tmp_path)
    ledger.save_order_intent(intent(), "position-1")
    fill = Fill(
        fill_id="fill-1",
        client_order_id="client-1",
        symbol="TSLAB/USDT",
        side=Side.BUY,
        quantity=Decimal("1"),
        price=Decimal("100"),
        fee_usdt=Decimal("0.1"),
        filled_at=NOW,
    )
    result = OrderResult(
        client_order_id="client-1",
        exchange_order_id="exchange-1",
        state=OrderState.FILLED,
        requested_quantity=Decimal("1"),
        fills=(fill,),
    )

    assert ledger.record_order_result("event-1", result, NOW)
    assert not ledger.record_order_result("event-1", result, NOW)

    with ledger.database.transaction() as connection:
        fill_count = connection.execute("SELECT COUNT(*) FROM fills").fetchone()[0]
    assert fill_count == 1


def test_unknown_orders_and_non_terminal_positions_are_recoverable(tmp_path: Path) -> None:
    ledger = repository(tmp_path)
    ledger.save_order_intent(intent(), "position-1")
    unknown = OrderResult(
        client_order_id="client-1",
        exchange_order_id=None,
        state=OrderState.UNKNOWN,
        requested_quantity=Decimal("1"),
        fills=(),
        message="timeout",
    )
    ledger.record_order_result("event-timeout", unknown, NOW)
    position = PairedPosition(
        position_id="position-1",
        pair=pair(),
        state=PositionState.HEDGING_PERPETUAL,
        spot_quantity=Decimal("1"),
        perpetual_quantity=Decimal("0"),
        spot_notional_usdt=Decimal("100"),
        perpetual_notional_usdt=Decimal("0"),
        opened_at=None,
        updated_at=NOW,
        expected_net_edge_bps=Decimal("20"),
    )
    ledger.upsert_position(position)

    orders = ledger.unknown_orders()
    positions = ledger.non_terminal_positions()

    assert orders[0].client_order_id == "client-1"
    assert orders[0].state is OrderState.UNKNOWN
    assert positions[0].state is PositionState.HEDGING_PERPETUAL
    assert positions[0].spot_quantity == Decimal("1")
