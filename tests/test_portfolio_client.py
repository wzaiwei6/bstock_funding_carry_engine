from datetime import UTC, datetime
from decimal import Decimal
from typing import cast

import pytest

from bstock_funding_carry.binance.portfolio_client import (
    PortfolioClientError,
    PortfolioMarginClient,
    raw_symbol,
)
from bstock_funding_carry.brokers.base import OrderOutcomeUnknown
from bstock_funding_carry.models import MarketKind, OrderIntent, OrderState, Side

NOW = datetime(2026, 7, 17, 8, tzinfo=UTC)


class FakePortfolioApi:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.timeout = False

    def account(self) -> object:
        return {
            "uniMMR": "3.25",
            "accountEquity": "1000",
            "accountInitialMargin": "100",
            "accountMaintMargin": "40",
        }

    def balance(self) -> object:
        return [
            {
                "asset": "TSLAB",
                "totalWalletBalance": "2",
                "crossMarginFree": "1.5",
                "usdValue": "400",
            },
            {
                "asset": "USDT",
                "totalWalletBalance": "100",
                "crossMarginFree": "80",
            },
        ]

    def collateral_rates(self) -> object:
        return [{"asset": "TSLAB", "collateralRate": "0.75"}]

    def um_account(self) -> object:
        return {"positions": []}

    def um_position_risk(self, params: object) -> object:
        self.calls.append(("position", dict(cast(dict[str, object], params))))
        symbol = cast(dict[str, object], params).get("symbol", "TSLAUSDT")
        return [
            {
                "symbol": symbol,
                "positionAmt": "-1",
                "notional": "-200",
                "leverage": "2",
            }
        ]

    def set_um_leverage(self, params: object) -> object:
        self.calls.append(("leverage", dict(cast(dict[str, object], params))))
        return {"symbol": "TSLAUSDT", "leverage": 2}

    def post_margin_order(self, params: object) -> object:
        request = dict(cast(dict[str, object], params))
        self.calls.append(("post-margin", request))
        if self.timeout:
            raise TimeoutError("secret-bearing transport error")
        return _order_response(request, status="FILLED")

    def get_margin_order(self, params: object) -> object:
        request = dict(cast(dict[str, object], params))
        self.calls.append(("get-margin", request))
        return _order_response(request, status="FILLED")

    def cancel_margin_order(self, params: object) -> object:
        request = dict(cast(dict[str, object], params))
        self.calls.append(("cancel-margin", request))
        return _order_response(request, status="CANCELED", executed="0")

    def margin_open_orders(self, params: object) -> object:
        self.calls.append(("open-margin", dict(cast(dict[str, object], params))))
        return []

    def post_um_order(self, params: object) -> object:
        request = dict(cast(dict[str, object], params))
        self.calls.append(("post-um", request))
        return _order_response(request, status="NEW", executed="0")

    def get_um_order(self, params: object) -> object:
        request = dict(cast(dict[str, object], params))
        self.calls.append(("get-um", request))
        return _order_response(request, status="NEW", executed="0")

    def cancel_um_order(self, params: object) -> object:
        request = dict(cast(dict[str, object], params))
        self.calls.append(("cancel-um", request))
        return _order_response(request, status="CANCELED", executed="0")

    def um_open_orders(self, params: object) -> object:
        self.calls.append(("open-um", dict(cast(dict[str, object], params))))
        return []


def _order_response(
    request: dict[str, object],
    *,
    status: str,
    executed: str | None = None,
) -> dict[str, object]:
    quantity = str(request.get("quantity", "1"))
    client_id = str(
        request.get("newClientOrderId") or request.get("origClientOrderId") or "client-1"
    )
    executed_quantity = quantity if executed is None else executed
    return {
        "symbol": request.get("symbol", "TSLABUSDT"),
        "orderId": 42,
        "clientOrderId": client_id,
        "status": status,
        "origQty": quantity,
        "executedQty": executed_quantity,
        "avgPrice": request.get("price", "200"),
        "side": request.get("side", "BUY"),
        "updateTime": int(NOW.timestamp() * 1000),
    }


def make_intent(
    market: MarketKind = MarketKind.SPOT,
    *,
    reduce_only: bool = False,
) -> OrderIntent:
    return OrderIntent(
        intent_id=f"intent-{market.value}-{reduce_only}",
        client_order_id=f"client-{market.value}-{reduce_only}",
        symbol="TSLAB/USDT" if market is MarketKind.SPOT else "TSLA/USDT:USDT",
        market=market,
        side=Side.BUY if market is MarketKind.SPOT else Side.SELL,
        quantity=Decimal("0.5"),
        limit_price=Decimal("200"),
        reduce_only=reduce_only,
        created_at=NOW,
    )


def client(api: FakePortfolioApi | None = None) -> PortfolioMarginClient:
    return PortfolioMarginClient(api or FakePortfolioApi(), clock=lambda: NOW)


def test_account_balances_collateral_and_positions_are_normalized() -> None:
    signed = client()
    snapshot = signed.account_snapshot()
    balances = signed.balances()
    rate = signed.collateral_rate("tslab")
    assert snapshot.uni_mmr == Decimal("3.25")
    assert snapshot.available_balance_usdt == Decimal("900")
    assert snapshot.positions[0].quantity == Decimal("-1")
    assert balances[0].mark_price_usdt == Decimal("200")
    assert balances[1].mark_price_usdt == Decimal("1")
    assert rate is not None and rate.rate == Decimal("0.75")


def test_missing_required_account_field_fails_closed() -> None:
    api = FakePortfolioApi()
    api.account = lambda: {"uniMMR": "3"}  # type: ignore[method-assign]
    with pytest.raises(PortfolioClientError, match="accountEquity"):
        client(api).account_snapshot()


def test_leverage_is_capped_and_read_back() -> None:
    api = FakePortfolioApi()
    client(api).set_and_verify_um_leverage("TSLA/USDT:USDT", 2)
    assert api.calls[0] == ("leverage", {"symbol": "TSLAUSDT", "leverage": 2})
    with pytest.raises(ValueError, match="between 1 and 2"):
        client(api).set_and_verify_um_leverage("TSLA/USDT:USDT", 3)


def test_spot_order_prohibits_auto_borrow_and_parses_fill() -> None:
    api = FakePortfolioApi()
    result = client(api).submit_ioc(make_intent())
    request = api.calls[-1][1]
    assert request["sideEffectType"] == "NO_SIDE_EFFECT"
    assert "reduceOnly" not in request
    assert result.state is OrderState.FILLED
    assert result.filled_quantity == Decimal("0.5")


def test_perpetual_order_preserves_reduce_only() -> None:
    api = FakePortfolioApi()
    result = client(api).submit_ioc(make_intent(MarketKind.PERPETUAL, reduce_only=True))
    request = api.calls[-1][1]
    assert request["reduceOnly"] is True
    assert "sideEffectType" not in request
    assert result.state is OrderState.SUBMITTED


def test_post_timeout_is_unknown_and_never_retried() -> None:
    api = FakePortfolioApi()
    api.timeout = True
    with pytest.raises(OrderOutcomeUnknown, match="client-spot-False"):
        client(api).submit_ioc(make_intent())
    assert [name for name, _ in api.calls] == ["post-margin"]


def test_lookup_cancel_open_orders_and_symbol_normalization() -> None:
    api = FakePortfolioApi()
    signed = client(api)
    order = make_intent()
    assert signed.lookup_order(order) is not None
    assert signed.cancel_order(order).state is OrderState.CANCELED
    assert signed.open_orders(MarketKind.SPOT, order.symbol) == ()
    assert raw_symbol("TSLA/USDT:USDT") == "TSLAUSDT"
