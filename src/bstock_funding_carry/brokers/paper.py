"""Order-book-backed paper IOC broker."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal

from bstock_funding_carry.models import (
    ZERO,
    FeeSchedule,
    Fill,
    MarketKind,
    OrderBook,
    OrderIntent,
    OrderResult,
    OrderState,
    Side,
    utc_now,
)

TEN_THOUSAND = Decimal("10000")
BookProvider = Callable[[MarketKind, str], OrderBook]


class PaperBroker:
    """Simulate protected IOC orders against a current real or fixture book."""

    def __init__(
        self,
        book_provider: BookProvider,
        fees: FeeSchedule,
        *,
        extra_slippage_bps: Decimal = Decimal("2"),
        latency_ms: int = 250,
        sleeper: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        if extra_slippage_bps < 0 or not extra_slippage_bps.is_finite():
            raise ValueError("extra paper slippage must be non-negative and finite")
        if latency_ms < 0:
            raise ValueError("paper latency cannot be negative")
        self._book_provider = book_provider
        self._fees = fees
        self._extra_slippage_bps = extra_slippage_bps
        self._latency_ms = latency_ms
        self._sleeper = sleeper
        self._clock = clock
        self._orders: dict[str, OrderResult] = {}

    def submit_ioc(self, intent: OrderIntent) -> OrderResult:
        """Fill accessible book levels and cancel any IOC remainder."""

        previous = self._orders.get(intent.client_order_id)
        if previous is not None:
            return previous
        self._sleeper(self._latency_ms / 1000)
        book = self._book_provider(intent.market, intent.symbol)
        levels = book.asks if intent.side is Side.BUY else book.bids
        remaining = intent.quantity
        raw_value = ZERO
        filled = ZERO
        for level in levels:
            if intent.side is Side.BUY and level.price > intent.limit_price:
                break
            if intent.side is Side.SELL and level.price < intent.limit_price:
                break
            take = min(level.quantity, remaining)
            raw_value += take * level.price
            filled += take
            remaining -= take
            if remaining == 0:
                break
        fills: tuple[Fill, ...] = ()
        if filled > 0:
            raw_average = raw_value / filled
            slippage_factor = self._extra_slippage_bps / TEN_THOUSAND
            adjusted_price = (
                raw_average * (Decimal("1") + slippage_factor)
                if intent.side is Side.BUY
                else raw_average * (Decimal("1") - slippage_factor)
            )
            price_within_limit = (
                adjusted_price <= intent.limit_price
                if intent.side is Side.BUY
                else adjusted_price >= intent.limit_price
            )
            if price_within_limit:
                fee_rate = (
                    self._fees.spot_taker_rate
                    if intent.market is MarketKind.SPOT
                    else self._fees.perpetual_taker_rate
                )
                fill = Fill(
                    fill_id=_fill_id(intent.client_order_id),
                    client_order_id=intent.client_order_id,
                    symbol=intent.symbol,
                    side=intent.side,
                    quantity=filled,
                    price=adjusted_price,
                    fee_usdt=filled * adjusted_price * fee_rate,
                    filled_at=self._clock(),
                )
                fills = (fill,)
            else:
                filled = ZERO
        state = (
            OrderState.FILLED
            if filled == intent.quantity
            else OrderState.PARTIALLY_FILLED
            if filled > 0
            else OrderState.CANCELED
        )
        result = OrderResult(
            client_order_id=intent.client_order_id,
            exchange_order_id=f"paper-{intent.client_order_id}",
            state=state,
            requested_quantity=intent.quantity,
            fills=fills,
            message=None if filled == intent.quantity else "IOC remainder canceled",
        )
        self._orders[intent.client_order_id] = result
        return result

    def lookup_order(self, client_order_id: str) -> OrderResult | None:
        return self._orders.get(client_order_id)

    def cancel_order(self, client_order_id: str) -> OrderResult:
        result = self._orders.get(client_order_id)
        if result is None:
            raise LookupError(f"unknown paper order: {client_order_id}")
        if result.state in {OrderState.FILLED, OrderState.CANCELED, OrderState.REJECTED}:
            return result
        canceled = OrderResult(
            client_order_id=result.client_order_id,
            exchange_order_id=result.exchange_order_id,
            state=OrderState.CANCELED,
            requested_quantity=result.requested_quantity,
            fills=result.fills,
            message="paper order canceled",
        )
        self._orders[client_order_id] = canceled
        return canceled


def _fill_id(client_order_id: str) -> str:
    digest = hashlib.sha256(client_order_id.encode()).hexdigest()[:20]
    return f"paper-fill-{digest}"

