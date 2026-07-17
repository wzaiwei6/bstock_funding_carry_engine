from datetime import UTC, datetime
from decimal import Decimal

from bstock_funding_carry.brokers.paper import PaperBroker
from bstock_funding_carry.models import (
    BookLevel,
    FeeSchedule,
    MarketKind,
    OrderBook,
    OrderIntent,
    OrderState,
    Side,
)

NOW = datetime(2026, 7, 17, tzinfo=UTC)


def book(kind: MarketKind, symbol: str) -> OrderBook:
    del kind
    return OrderBook(
        symbol=symbol,
        bids=(BookLevel(Decimal("99"), Decimal("1")),),
        asks=(BookLevel(Decimal("101"), Decimal("1")),),
        exchange_time=NOW,
        received_at=NOW,
    )


def broker() -> PaperBroker:
    return PaperBroker(
        book,
        FeeSchedule(Decimal("0.001"), Decimal("0.0005"), "test"),
        extra_slippage_bps=Decimal("0"),
        latency_ms=0,
        sleeper=lambda _: None,
        clock=lambda: NOW,
    )


def intent(quantity: str, limit_price: str = "102") -> OrderIntent:
    return OrderIntent(
        intent_id="intent-1",
        client_order_id=f"client-{quantity}-{limit_price}",
        symbol="TSLAB/USDT",
        market=MarketKind.SPOT,
        side=Side.BUY,
        quantity=Decimal(quantity),
        limit_price=Decimal(limit_price),
        reduce_only=False,
        created_at=NOW,
    )


def test_paper_ioc_full_and_partial_fills() -> None:
    full = broker().submit_ioc(intent("1"))
    partial = broker().submit_ioc(intent("2"))
    assert full.state is OrderState.FILLED
    assert full.average_price == Decimal("101")
    assert partial.state is OrderState.PARTIALLY_FILLED
    assert partial.filled_quantity == Decimal("1")


def test_paper_ioc_respects_limit_and_is_idempotent() -> None:
    paper = broker()
    order = intent("1", "100")
    first = paper.submit_ioc(order)
    second = paper.submit_ioc(order)
    assert first.state is OrderState.CANCELED
    assert second is first

