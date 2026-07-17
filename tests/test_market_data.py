from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from bstock_funding_carry.binance.market_data import (
    BinanceMarketData,
    MarketDataError,
    executable_price,
    is_fresh,
)
from bstock_funding_carry.models import MarketKind, Side

NOW = datetime(2026, 7, 17, 8, tzinfo=UTC)


class FakeExchange:
    def __init__(self) -> None:
        self.markets = {
            "TSLAB/USDT": {
                "symbol": "TSLAB/USDT",
                "base": "TSLAB",
                "quote": "USDT",
                "active": True,
                "precision": {"price": 0.01, "amount": 0.001},
                "limits": {"amount": {"min": 0.001}, "cost": {"min": 5}},
                "info": {
                    "filters": [
                        {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                        {
                            "filterType": "LOT_SIZE",
                            "stepSize": "0.001",
                            "minQty": "0.001",
                        },
                        {"filterType": "MIN_NOTIONAL", "minNotional": "5"},
                    ]
                },
            }
        }

    def load_markets(self, reload: bool = False) -> dict[str, dict[str, object]]:
        return self.markets

    def fetch_order_book(self, symbol: str, limit: int) -> dict[str, object]:
        return {
            "symbol": symbol,
            "timestamp": int(NOW.timestamp() * 1000),
            "bids": [["99", "1"], ["98", "2"]],
            "asks": [["101", "1"], ["102", "2"]],
        }

    def fetch_funding_rate(self, symbol: str) -> dict[str, object]:
        return {
            "symbol": symbol,
            "fundingRate": "0.001",
            "timestamp": int(NOW.timestamp() * 1000),
            "fundingTimestamp": int((NOW + timedelta(hours=8)).timestamp() * 1000),
        }

    def fetch_funding_rate_history(
        self, symbol: str, since: int | None, limit: int
    ) -> list[dict[str, object]]:
        return [
            {
                "symbol": symbol,
                "fundingRate": "0.0005",
                "timestamp": int((NOW - timedelta(hours=8)).timestamp() * 1000),
            }
        ]

    def fetch_ohlcv(
        self, symbol: str, timeframe: str, since: int | None, limit: int
    ) -> list[list[object]]:
        close = "100" if symbol.startswith("TSLAB") else "101"
        return [[int(NOW.timestamp() * 1000), "1", "1", "1", close, "1"]]


def market_data() -> BinanceMarketData:
    fake = FakeExchange()
    return BinanceMarketData(fake, fake, sleeper=lambda _: None, clock=lambda: NOW)


def test_symbol_filters_are_normalized() -> None:
    rules = market_data().symbol_rules(MarketKind.SPOT)
    assert rules[0].symbol == "TSLAB/USDT"
    assert rules[0].price_step == Decimal("0.01")
    assert rules[0].min_notional == Decimal("5")


def test_executable_price_walks_depth() -> None:
    book = market_data().order_book(MarketKind.SPOT, "TSLAB/USDT")
    execution = executable_price(book, Side.BUY, Decimal("2"))
    assert execution.complete
    assert execution.average_price == Decimal("101.5")
    assert execution.quote_value == Decimal("203")


def test_executable_price_reports_incomplete_depth() -> None:
    book = market_data().order_book(MarketKind.SPOT, "TSLAB/USDT")
    execution = executable_price(book, Side.SELL, Decimal("10"))
    assert not execution.complete
    assert execution.filled_quantity == Decimal("3")


def test_funding_and_basis_are_timestamped() -> None:
    data = market_data()
    current = data.current_funding("TSLA/USDT:USDT")
    history = data.funding_history("TSLA/USDT:USDT")
    basis = data.basis_history(
        "TSLAB/USDT", "TSLA/USDT:USDT", since=NOW - timedelta(days=1)
    )
    assert current.rate == Decimal("0.001")
    assert current.finalized is False
    assert history[0].finalized is True
    assert basis[0].basis_bps == Decimal("100.00")


def test_order_book_freshness_rejects_future_and_stale_data() -> None:
    book = market_data().order_book(MarketKind.SPOT, "TSLAB/USDT")
    assert is_fresh(book, NOW + timedelta(seconds=5), timedelta(seconds=10))
    assert not is_fresh(book, NOW + timedelta(seconds=11), timedelta(seconds=10))
    assert not is_fresh(book, NOW - timedelta(seconds=1), timedelta(seconds=10))


def test_empty_book_fails_closed() -> None:
    fake = FakeExchange()
    fake.fetch_order_book = lambda symbol, limit: {  # type: ignore[method-assign]
        "timestamp": int(NOW.timestamp() * 1000),
        "bids": [],
        "asks": [],
    }
    data = BinanceMarketData(fake, fake, sleeper=lambda _: None, clock=lambda: NOW)
    with pytest.raises(MarketDataError, match="empty two-sided"):
        data.order_book(MarketKind.SPOT, "TSLAB/USDT")

