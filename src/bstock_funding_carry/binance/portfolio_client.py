"""Fail-closed signed Binance Portfolio Margin REST adapter.

The raw method names in :class:`CcxtPortfolioApi` were audited against the
official Binance Portfolio Margin API catalog and CCXT 4.5.66 on 2026-07-17.
Only the narrow endpoints required by this strategy are exposed here.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol, cast

import ccxt  # type: ignore[import-untyped]

from bstock_funding_carry.brokers.base import OrderOutcomeUnknown
from bstock_funding_carry.config import BinanceCredentials
from bstock_funding_carry.models import (
    ZERO,
    AccountSnapshot,
    AssetBalance,
    CollateralRate,
    ExchangePosition,
    Fill,
    MarketKind,
    OrderIntent,
    OrderResult,
    OrderState,
    utc_now,
)


class PortfolioClientError(RuntimeError):
    """A signed response is missing required risk or order fields."""


class PortfolioApi(Protocol):
    """Narrow raw Portfolio Margin REST surface used by the strategy."""

    def account(self) -> object: ...

    def balance(self) -> object: ...

    def collateral_rates(self) -> object: ...

    def um_account(self) -> object: ...

    def um_position_risk(self, params: Mapping[str, object]) -> object: ...

    def set_um_leverage(self, params: Mapping[str, object]) -> object: ...

    def post_margin_order(self, params: Mapping[str, object]) -> object: ...

    def get_margin_order(self, params: Mapping[str, object]) -> object: ...

    def cancel_margin_order(self, params: Mapping[str, object]) -> object: ...

    def margin_open_orders(self, params: Mapping[str, object]) -> object: ...

    def post_um_order(self, params: Mapping[str, object]) -> object: ...

    def get_um_order(self, params: Mapping[str, object]) -> object: ...

    def cancel_um_order(self, params: Mapping[str, object]) -> object: ...

    def um_open_orders(self, params: Mapping[str, object]) -> object: ...


class CcxtPortfolioApi:
    """Convert dynamic CCXT PAPI methods to a typed, secret-safe interface."""

    def __init__(self, exchange: Any) -> None:
        self._exchange = exchange

    def __repr__(self) -> str:
        return "CcxtPortfolioApi(exchange='<redacted>')"

    def account(self) -> object:
        return cast(object, self._exchange.papiGetAccount({}))

    def balance(self) -> object:
        return cast(object, self._exchange.papiGetBalance({}))

    def collateral_rates(self) -> object:
        return cast(object, self._exchange.sapiGetPortfolioCollateralRate({}))

    def um_account(self) -> object:
        return cast(object, self._exchange.papiGetUmAccount({}))

    def um_position_risk(self, params: Mapping[str, object]) -> object:
        return cast(object, self._exchange.papiGetUmPositionRisk(dict(params)))

    def set_um_leverage(self, params: Mapping[str, object]) -> object:
        return cast(object, self._exchange.papiPostUmLeverage(dict(params)))

    def post_margin_order(self, params: Mapping[str, object]) -> object:
        return cast(object, self._exchange.papiPostMarginOrder(dict(params)))

    def get_margin_order(self, params: Mapping[str, object]) -> object:
        return cast(object, self._exchange.papiGetMarginOrder(dict(params)))

    def cancel_margin_order(self, params: Mapping[str, object]) -> object:
        return cast(object, self._exchange.papiDeleteMarginOrder(dict(params)))

    def margin_open_orders(self, params: Mapping[str, object]) -> object:
        return cast(object, self._exchange.papiGetMarginOpenOrders(dict(params)))

    def post_um_order(self, params: Mapping[str, object]) -> object:
        return cast(object, self._exchange.papiPostUmOrder(dict(params)))

    def get_um_order(self, params: Mapping[str, object]) -> object:
        return cast(object, self._exchange.papiGetUmOrder(dict(params)))

    def cancel_um_order(self, params: Mapping[str, object]) -> object:
        return cast(object, self._exchange.papiDeleteUmOrder(dict(params)))

    def um_open_orders(self, params: Mapping[str, object]) -> object:
        return cast(object, self._exchange.papiGetUmOpenOrders(dict(params)))


def default_portfolio_api(credentials: BinanceCredentials) -> PortfolioApi:
    """Create a rate-limited signed CCXT PAPI client without exposing secrets."""

    if not credentials.configured:
        raise ValueError("Binance Portfolio Margin credentials are not configured")
    exchange = ccxt.binance(
        {
            "apiKey": credentials.api_key,
            "secret": credentials.api_secret,
            "enableRateLimit": True,
            "options": {
                "defaultType": "spot",
                "portfolioMargin": True,
                "adjustForTimeDifference": True,
            },
        }
    )
    return CcxtPortfolioApi(exchange)


class PortfolioMarginClient:
    """Normalize signed account, leverage, position, and order operations."""

    def __init__(
        self,
        api: PortfolioApi,
        *,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._api = api
        self._clock = clock

    def __repr__(self) -> str:
        return "PortfolioMarginClient(api='<redacted>')"

    def account_snapshot(self) -> AccountSnapshot:
        """Read the account-wide risk values and current UM positions."""

        account = _mapping(self._api.account(), "portfolio account")
        equity = _required_decimal(account, "accountEquity")
        initial_margin = _required_decimal(account, "accountInitialMargin")
        return AccountSnapshot(
            uni_mmr=_required_decimal(account, "uniMMR"),
            equity_usdt=equity,
            maintenance_margin_usdt=_required_decimal(account, "accountMaintMargin"),
            available_balance_usdt=equity - initial_margin,
            positions=self.positions(),
            observed_at=self._clock(),
        )

    def balances(self) -> tuple[AssetBalance, ...]:
        """Return Portfolio Margin balances with conservative mark-price handling."""

        rows = _sequence(self._api.balance(), "portfolio balances")
        balances: list[AssetBalance] = []
        for raw in rows:
            row = _mapping(raw, "portfolio balance row")
            asset = _required_text(row, "asset")
            total = _first_decimal(row, ("totalWalletBalance", "total"))
            available = _first_decimal(row, ("crossMarginFree", "availableBalance", "free"))
            usd_value = _optional_decimal(row.get("usdValue"))
            if usd_value is not None and total != ZERO:
                mark = abs(usd_value / total)
            elif asset in {"USDT", "USDC", "FDUSD"}:
                mark = Decimal("1")
            else:
                mark = ZERO
            balances.append(
                AssetBalance(
                    asset=asset,
                    total=total,
                    available=available,
                    mark_price_usdt=mark,
                )
            )
        return tuple(balances)

    def collateral_rate(self, asset: str) -> CollateralRate | None:
        """Read the official flat PM collateral rate; missing data stays missing."""

        normalized = asset.upper()
        for raw in _sequence(self._api.collateral_rates(), "collateral rates"):
            row = _mapping(raw, "collateral rate row")
            if _required_text(row, "asset").upper() != normalized:
                continue
            rate = _first_decimal(row, ("collateralRate", "discountRate"))
            return CollateralRate(asset=normalized, rate=rate, observed_at=self._clock())
        return None

    def positions(self, symbol: str | None = None) -> tuple[ExchangePosition, ...]:
        """Return non-zero USD-M positions for conflict and risk checks."""

        params: dict[str, object] = {}
        if symbol is not None:
            params["symbol"] = raw_symbol(symbol)
        rows = _sequence(self._api.um_position_risk(params), "UM position risk")
        positions: list[ExchangePosition] = []
        for raw in rows:
            row = _mapping(raw, "UM position row")
            quantity = _first_decimal(row, ("positionAmt", "positionAmount"))
            if quantity == ZERO:
                continue
            notional = _optional_decimal(row.get("notional"))
            if notional is None:
                mark = _required_decimal(row, "markPrice")
                notional = quantity * mark
            positions.append(
                ExchangePosition(
                    symbol=_required_text(row, "symbol"),
                    quantity=quantity,
                    notional_usdt=notional,
                )
            )
        return tuple(positions)

    def set_and_verify_um_leverage(self, symbol: str, leverage: int = 2) -> None:
        """Set leverage and independently read it back before an owned-symbol entry."""

        if leverage < 1 or leverage > 2:
            raise ValueError("strategy UM leverage must be between 1 and 2")
        exchange_symbol = raw_symbol(symbol)
        response = _mapping(
            self._api.set_um_leverage({"symbol": exchange_symbol, "leverage": leverage}),
            "UM leverage response",
        )
        if _required_int(response, "leverage") != leverage:
            raise PortfolioClientError("UM leverage acknowledgement did not match request")
        rows = _sequence(
            self._api.um_position_risk({"symbol": exchange_symbol}),
            "UM leverage readback",
        )
        for raw in rows:
            row = _mapping(raw, "UM leverage row")
            if _required_text(row, "symbol") != exchange_symbol:
                continue
            if _required_int(row, "leverage") != leverage:
                raise PortfolioClientError("UM leverage readback did not match request")
            return
        raise PortfolioClientError("UM leverage readback omitted the requested symbol")

    def submit_ioc(self, intent: OrderIntent) -> OrderResult:
        """Submit one IOC order; a timeout is unknown and is never retried here."""

        params = self._order_params(intent)
        try:
            if intent.market is MarketKind.SPOT:
                raw = self._api.post_margin_order(params)
            else:
                raw = self._api.post_um_order(params)
        except (ccxt.RequestTimeout, TimeoutError) as exc:
            raise OrderOutcomeUnknown(
                f"order outcome unknown for client ID {intent.client_order_id}"
            ) from exc
        return _order_result(raw, intent, self._clock())

    def lookup_order(self, intent: OrderIntent) -> OrderResult | None:
        """Reconcile a known intent by client order ID without submitting again."""

        params = {
            "symbol": raw_symbol(intent.symbol),
            "origClientOrderId": intent.client_order_id,
        }
        try:
            raw = (
                self._api.get_margin_order(params)
                if intent.market is MarketKind.SPOT
                else self._api.get_um_order(params)
            )
        except ccxt.OrderNotFound:
            return None
        return _order_result(raw, intent, self._clock())

    def cancel_order(self, intent: OrderIntent) -> OrderResult:
        """Cancel a known order by its durable client order ID."""

        params = {
            "symbol": raw_symbol(intent.symbol),
            "origClientOrderId": intent.client_order_id,
        }
        raw = (
            self._api.cancel_margin_order(params)
            if intent.market is MarketKind.SPOT
            else self._api.cancel_um_order(params)
        )
        return _order_result(raw, intent, self._clock())

    def open_orders(
        self,
        market: MarketKind,
        symbol: str | None = None,
    ) -> tuple[Mapping[str, object], ...]:
        """Return raw-but-typed open-order records for startup reconciliation."""

        params: dict[str, object] = {}
        if symbol is not None:
            params["symbol"] = raw_symbol(symbol)
        raw = (
            self._api.margin_open_orders(params)
            if market is MarketKind.SPOT
            else self._api.um_open_orders(params)
        )
        return tuple(_mapping(row, "open order row") for row in _sequence(raw, "open orders"))

    @staticmethod
    def _order_params(intent: OrderIntent) -> dict[str, object]:
        params: dict[str, object] = {
            "symbol": raw_symbol(intent.symbol),
            "side": intent.side.value.upper(),
            "type": "LIMIT",
            "timeInForce": "IOC",
            "quantity": str(intent.quantity),
            "price": str(intent.limit_price),
            "newClientOrderId": intent.client_order_id,
        }
        if intent.market is MarketKind.SPOT:
            params["sideEffectType"] = "NO_SIDE_EFFECT"
        else:
            params["reduceOnly"] = intent.reduce_only
        return params


def raw_symbol(symbol: str) -> str:
    """Convert a normalized CCXT symbol to the raw USDT PAPI symbol."""

    base, separator, quote_and_settle = symbol.partition("/")
    if not separator:
        return symbol.upper()
    quote = quote_and_settle.partition(":")[0]
    if not base or not quote:
        raise ValueError(f"invalid normalized symbol: {symbol}")
    return f"{base}{quote}".upper()


def _order_result(raw: object, intent: OrderIntent, observed_at: datetime) -> OrderResult:
    row = _mapping(raw, "order response")
    requested = _optional_decimal(row.get("origQty")) or intent.quantity
    executed = _optional_decimal(row.get("executedQty")) or ZERO
    status = str(row.get("status", "UNKNOWN")).upper()
    state = _order_state(status, executed, requested)
    fills: tuple[Fill, ...] = ()
    if executed > ZERO:
        average = _optional_decimal(row.get("avgPrice"))
        if average is None or average <= ZERO:
            cumulative = _optional_decimal(
                row.get("cummulativeQuoteQty") or row.get("cumQuote")
            )
            average = cumulative / executed if cumulative is not None else intent.limit_price
        exchange_id = str(row.get("orderId", "unknown"))
        fills = (
            Fill(
                fill_id=f"aggregate-{exchange_id}-{intent.client_order_id}",
                client_order_id=intent.client_order_id,
                symbol=intent.symbol,
                side=intent.side,
                quantity=executed,
                price=average,
                fee_usdt=ZERO,
                filled_at=_timestamp(row.get("updateTime") or row.get("transactTime"), observed_at),
            ),
        )
    exchange_order_id = row.get("orderId")
    return OrderResult(
        client_order_id=str(row.get("clientOrderId") or intent.client_order_id),
        exchange_order_id=None if exchange_order_id is None else str(exchange_order_id),
        state=state,
        requested_quantity=requested,
        fills=fills,
        message=None if executed == ZERO else "aggregate fill; fees require ledger reconciliation",
    )


def _order_state(status: str, executed: Decimal, requested: Decimal) -> OrderState:
    if executed >= requested:
        return OrderState.FILLED
    if executed > ZERO:
        return OrderState.PARTIALLY_FILLED
    if status in {"NEW", "PENDING_NEW"}:
        return OrderState.SUBMITTED
    if status in {"CANCELED", "CANCELLED", "EXPIRED", "EXPIRED_IN_MATCH"}:
        return OrderState.CANCELED
    if status == "REJECTED":
        return OrderState.REJECTED
    return OrderState.UNKNOWN


def _mapping(value: object, context: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise PortfolioClientError(f"{context} must be a mapping")
    return cast(Mapping[str, object], value)


def _sequence(value: object, context: str) -> Sequence[object]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise PortfolioClientError(f"{context} must be a sequence")
    return cast(Sequence[object], value)


def _required_text(row: Mapping[str, object], key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value:
        raise PortfolioClientError(f"signed response omitted {key}")
    return value


def _optional_decimal(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise PortfolioClientError("signed response contains an invalid decimal") from exc
    if not result.is_finite():
        raise PortfolioClientError("signed response contains a non-finite decimal")
    return result


def _required_decimal(row: Mapping[str, object], key: str) -> Decimal:
    value = _optional_decimal(row.get(key))
    if value is None:
        raise PortfolioClientError(f"signed response omitted {key}")
    return value


def _first_decimal(row: Mapping[str, object], keys: tuple[str, ...]) -> Decimal:
    for key in keys:
        value = _optional_decimal(row.get(key))
        if value is not None:
            return value
    raise PortfolioClientError(f"signed response omitted {' or '.join(keys)}")


def _required_int(row: Mapping[str, object], key: str) -> int:
    value = row.get(key)
    if isinstance(value, bool):
        raise PortfolioClientError(f"signed response contains invalid {key}")
    try:
        return int(str(value))
    except (TypeError, ValueError) as exc:
        raise PortfolioClientError(f"signed response omitted or invalidated {key}") from exc


def _timestamp(value: object, fallback: datetime) -> datetime:
    if value is None:
        return fallback
    try:
        milliseconds = int(str(value))
    except (TypeError, ValueError) as exc:
        raise PortfolioClientError("signed response contains an invalid timestamp") from exc
    return datetime.fromtimestamp(milliseconds / 1000, tz=UTC)
