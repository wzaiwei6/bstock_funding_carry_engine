"""Typed Binance public market-data adapter built on CCXT."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol, TypeVar, cast

import ccxt  # type: ignore[import-untyped]

from bstock_funding_carry.models import (
    BasisSample,
    BookLevel,
    ExecutablePrice,
    FundingObservation,
    MarketKind,
    OrderBook,
    Side,
    SymbolRules,
    utc_now,
)

T = TypeVar("T")
TEN_THOUSAND = Decimal("10000")


class MarketDataError(RuntimeError):
    """Public market data is malformed, incomplete, or unavailable."""


class PublicExchange(Protocol):
    """Narrow synchronous exchange interface used by the market-data layer."""

    def load_markets(self, reload: bool = False) -> Mapping[str, Mapping[str, object]]: ...

    def fetch_order_book(self, symbol: str, limit: int) -> Mapping[str, object]: ...

    def fetch_funding_rate(self, symbol: str) -> Mapping[str, object]: ...

    def fetch_funding_rate_history(
        self,
        symbol: str,
        since: int | None,
        limit: int,
    ) -> Sequence[Mapping[str, object]]: ...

    def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str,
        since: int | None,
        limit: int,
    ) -> Sequence[Sequence[object]]: ...


class CcxtPublicExchange:
    """Convert dynamic CCXT return values to the narrow typed protocol."""

    def __init__(self, exchange: Any) -> None:
        self._exchange = exchange

    def load_markets(self, reload: bool = False) -> Mapping[str, Mapping[str, object]]:
        return cast(Mapping[str, Mapping[str, object]], self._exchange.load_markets(reload))

    def fetch_order_book(self, symbol: str, limit: int) -> Mapping[str, object]:
        return cast(Mapping[str, object], self._exchange.fetch_order_book(symbol, limit))

    def fetch_funding_rate(self, symbol: str) -> Mapping[str, object]:
        return cast(Mapping[str, object], self._exchange.fetch_funding_rate(symbol))

    def fetch_funding_rate_history(
        self,
        symbol: str,
        since: int | None,
        limit: int,
    ) -> Sequence[Mapping[str, object]]:
        return cast(
            Sequence[Mapping[str, object]],
            self._exchange.fetch_funding_rate_history(symbol, since, limit),
        )

    def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str,
        since: int | None,
        limit: int,
    ) -> Sequence[Sequence[object]]:
        return cast(
            Sequence[Sequence[object]],
            self._exchange.fetch_ohlcv(symbol, timeframe, since, limit),
        )


def default_public_exchanges() -> tuple[PublicExchange, PublicExchange]:
    """Create rate-limited Binance spot and USDⓈ-M public clients."""

    spot = ccxt.binance(
        {
            "enableRateLimit": True,
            "options": {"defaultType": "spot", "adjustForTimeDifference": True},
        }
    )
    perpetual = ccxt.binanceusdm(
        {
            "enableRateLimit": True,
            "options": {"defaultType": "future", "adjustForTimeDifference": True},
        }
    )
    return CcxtPublicExchange(spot), CcxtPublicExchange(perpetual)


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Bounded retry policy for idempotent public reads."""

    attempts: int = 3
    base_delay_seconds: float = 0.25
    maximum_delay_seconds: float = 2.0

    def __post_init__(self) -> None:
        if self.attempts < 1:
            raise ValueError("retry attempts must be at least one")
        if self.base_delay_seconds < 0 or self.maximum_delay_seconds < 0:
            raise ValueError("retry delays must be non-negative")


class BinanceMarketData:
    """Fetch normalized public data from Binance spot and USDⓈ-M."""

    def __init__(
        self,
        spot: PublicExchange,
        perpetual: PublicExchange,
        *,
        retry_policy: RetryPolicy | None = None,
        sleeper: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._spot = spot
        self._perpetual = perpetual
        self._retry = retry_policy or RetryPolicy()
        self._sleeper = sleeper
        self._clock = clock

    def symbol_rules(self, kind: MarketKind, *, reload: bool = False) -> tuple[SymbolRules, ...]:
        """Return normalized exchange rules for one market kind."""

        exchange = self._exchange(kind)
        markets = self._read(lambda: exchange.load_markets(reload))
        rules: list[SymbolRules] = []
        for market in markets.values():
            if not _market_matches_kind(market, kind):
                continue
            try:
                rules.append(normalize_symbol_rules(market, kind))
            except MarketDataError:
                continue
        return tuple(rules)

    def order_book(self, kind: MarketKind, symbol: str, *, limit: int = 100) -> OrderBook:
        """Fetch and normalize one order book."""

        if limit < 1:
            raise ValueError("order-book limit must be positive")
        exchange = self._exchange(kind)
        received_at = self._clock()
        payload = self._read(lambda: exchange.fetch_order_book(symbol, limit))
        exchange_time = _timestamp_from_ms(payload.get("timestamp"), fallback=received_at)
        bids = _book_levels(payload.get("bids"), reverse=True)
        asks = _book_levels(payload.get("asks"), reverse=False)
        if not bids or not asks:
            raise MarketDataError(f"empty two-sided order book for {symbol}")
        return OrderBook(
            symbol=symbol,
            bids=bids,
            asks=asks,
            exchange_time=exchange_time,
            received_at=received_at,
        )

    def current_funding(self, symbol: str) -> FundingObservation:
        """Return the nearest exchange funding observation."""

        payload = self._read(lambda: self._perpetual.fetch_funding_rate(symbol))
        observed_at = _timestamp_from_ms(payload.get("timestamp"), fallback=self._clock())
        settlement_time = _timestamp_from_ms(
            payload.get("fundingTimestamp") or payload.get("nextFundingTimestamp"),
            fallback=observed_at,
        )
        rate = _decimal(payload.get("fundingRate"), "fundingRate")
        return FundingObservation(
            symbol=symbol,
            rate=rate,
            settlement_time=settlement_time,
            observed_at=observed_at,
            finalized=False,
        )

    def funding_history(
        self,
        symbol: str,
        *,
        since: datetime | None = None,
        limit: int = 100,
    ) -> tuple[FundingObservation, ...]:
        """Return finalized funding settlements in chronological order."""

        since_ms = None if since is None else _milliseconds(since)
        payloads = self._read(
            lambda: self._perpetual.fetch_funding_rate_history(symbol, since_ms, limit)
        )
        observations = []
        for payload in payloads:
            settlement_time = _timestamp_from_ms(
                payload.get("timestamp") or payload.get("fundingTimestamp"),
                fallback=None,
            )
            observations.append(
                FundingObservation(
                    symbol=symbol,
                    rate=_decimal(payload.get("fundingRate"), "fundingRate"),
                    settlement_time=settlement_time,
                    observed_at=settlement_time,
                    finalized=True,
                )
            )
        return tuple(sorted(observations, key=lambda observation: observation.settlement_time))

    def basis_history(
        self,
        spot_symbol: str,
        perpetual_symbol: str,
        *,
        since: datetime,
        limit: int = 1000,
    ) -> tuple[BasisSample, ...]:
        """Return aligned hourly spot/perpetual basis samples."""

        since_ms = _milliseconds(since)
        spot_rows = self._read(
            lambda: self._spot.fetch_ohlcv(spot_symbol, "1h", since_ms, limit)
        )
        perpetual_rows = self._read(
            lambda: self._perpetual.fetch_ohlcv(perpetual_symbol, "1h", since_ms, limit)
        )
        spot_closes = _close_by_timestamp(spot_rows)
        perpetual_closes = _close_by_timestamp(perpetual_rows)
        samples = []
        for timestamp_ms in sorted(set(spot_closes) & set(perpetual_closes)):
            spot_close = spot_closes[timestamp_ms]
            perpetual_close = perpetual_closes[timestamp_ms]
            if spot_close <= 0:
                continue
            basis_bps = ((perpetual_close / spot_close) - Decimal("1")) * TEN_THOUSAND
            samples.append(
                BasisSample(
                    observed_at=_timestamp_from_ms(timestamp_ms, fallback=None),
                    basis_bps=basis_bps,
                )
            )
        return tuple(samples)

    def _exchange(self, kind: MarketKind) -> PublicExchange:
        return self._spot if kind is MarketKind.SPOT else self._perpetual

    def _read(self, operation: Callable[[], T]) -> T:
        last_error: BaseException | None = None
        retryable = (
            ccxt.NetworkError,
            ccxt.ExchangeNotAvailable,
            ccxt.RateLimitExceeded,
            ccxt.RequestTimeout,
            TimeoutError,
        )
        for attempt in range(self._retry.attempts):
            try:
                return operation()
            except retryable as exc:
                last_error = exc
                if attempt + 1 == self._retry.attempts:
                    break
                delay = min(
                    self._retry.base_delay_seconds * (2**attempt),
                    self._retry.maximum_delay_seconds,
                )
                self._sleeper(delay)
        raise MarketDataError("public Binance read failed after bounded retries") from last_error


def normalize_symbol_rules(market: Mapping[str, object], kind: MarketKind) -> SymbolRules:
    """Normalize a CCXT market dictionary into exchange sizing rules."""

    symbol = _required_text(market.get("symbol"), "symbol")
    base = _required_text(market.get("base"), "base")
    quote = _required_text(market.get("quote"), "quote")
    info = _mapping(market.get("info"))
    filters = info.get("filters")
    price_step = _filter_decimal(filters, "PRICE_FILTER", "tickSize")
    quantity_step = _filter_decimal(filters, "LOT_SIZE", "stepSize")
    min_quantity = _filter_decimal(filters, "LOT_SIZE", "minQty", allow_zero=True)
    min_notional = _notional_filter(filters)
    precision = _mapping(market.get("precision"))
    limits = _mapping(market.get("limits"))
    amount_limits = _mapping(limits.get("amount"))
    cost_limits = _mapping(limits.get("cost"))
    if price_step is None:
        price_step = _precision_step(precision.get("price"), "price precision")
    if quantity_step is None:
        quantity_step = _precision_step(precision.get("amount"), "amount precision")
    if min_quantity is None:
        amount_minimum = _optional_decimal(amount_limits.get("min"), default=None)
        min_quantity = Decimal("0") if amount_minimum is None else amount_minimum
    if min_notional is None:
        cost_minimum = _optional_decimal(cost_limits.get("min"), default=None)
        min_notional = Decimal("0") if cost_minimum is None else cost_minimum
    active_raw = market.get("active", True)
    active = active_raw is not False
    return SymbolRules(
        symbol=symbol,
        base=base,
        quote=quote,
        kind=kind,
        price_step=price_step,
        quantity_step=quantity_step,
        min_quantity=min_quantity,
        min_notional=min_notional,
        active=active,
    )


def _market_matches_kind(market: Mapping[str, object], kind: MarketKind) -> bool:
    """Reject cross-type CCXT markets while keeping minimal test fixtures compatible."""

    if kind is MarketKind.SPOT:
        spot = market.get("spot")
        return spot is not False and market.get("contract") is not True
    swap = market.get("swap")
    return swap is not False and market.get("spot") is not True


def executable_price(book: OrderBook, side: Side, quantity: Decimal) -> ExecutablePrice:
    """Walk the executable side of an order book for a base quantity."""

    if not quantity.is_finite() or quantity <= 0:
        raise ValueError("requested quantity must be positive and finite")
    levels = book.asks if side is Side.BUY else book.bids
    remaining = quantity
    filled = Decimal("0")
    quote_value = Decimal("0")
    for level in levels:
        take = min(level.quantity, remaining)
        filled += take
        quote_value += take * level.price
        remaining -= take
        if remaining == 0:
            break
    average = Decimal("0") if filled == 0 else quote_value / filled
    return ExecutablePrice(
        average_price=average,
        filled_quantity=filled,
        requested_quantity=quantity,
        quote_value=quote_value,
        complete=remaining == 0,
    )


def quantity_for_notional(book: OrderBook, side: Side, notional_usdt: Decimal) -> Decimal:
    """Estimate base quantity represented by a quote notional at top-of-book."""

    if not notional_usdt.is_finite() or notional_usdt <= 0:
        raise ValueError("notional must be positive and finite")
    levels = book.asks if side is Side.BUY else book.bids
    if not levels:
        raise MarketDataError("order book has no executable levels")
    return notional_usdt / levels[0].price


def is_fresh(book: OrderBook, now: datetime, max_age: timedelta) -> bool:
    """Return whether exchange data is current and not future-dated."""

    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    age = now.astimezone(UTC) - book.exchange_time.astimezone(UTC)
    return timedelta(0) <= age <= max_age


def _book_levels(value: object, *, reverse: bool) -> tuple[BookLevel, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise MarketDataError("order-book levels must be a sequence")
    levels = []
    for raw_level in value:
        if not isinstance(raw_level, Sequence) or isinstance(raw_level, (str, bytes)):
            raise MarketDataError("order-book level must be a sequence")
        if len(raw_level) < 2:
            raise MarketDataError("order-book level is incomplete")
        levels.append(
            BookLevel(
                price=_decimal(raw_level[0], "book price"),
                quantity=_decimal(raw_level[1], "book quantity"),
            )
        )
    return tuple(sorted(levels, key=lambda level: level.price, reverse=reverse))


def _close_by_timestamp(rows: Sequence[Sequence[object]]) -> dict[int, Decimal]:
    closes: dict[int, Decimal] = {}
    for row in rows:
        if len(row) < 5:
            continue
        timestamp = _integer(row[0], "candle timestamp")
        close = _decimal(row[4], "candle close")
        closes[timestamp] = close
    return closes


def _filter_decimal(
    filters: object,
    filter_type: str,
    key: str,
    *,
    allow_zero: bool = False,
) -> Decimal | None:
    if not isinstance(filters, Sequence) or isinstance(filters, (str, bytes)):
        return None
    for raw_filter in filters:
        if not isinstance(raw_filter, Mapping) or raw_filter.get("filterType") != filter_type:
            continue
        value = _optional_decimal(raw_filter.get(key), default=None)
        if value is None or (value == 0 and not allow_zero):
            return None
        return value
    return None


def _notional_filter(filters: object) -> Decimal | None:
    for filter_type in ("NOTIONAL", "MIN_NOTIONAL"):
        value = _filter_decimal(filters, filter_type, "minNotional", allow_zero=True)
        if value is not None:
            return value
    return None


def _precision_step(value: object, name: str) -> Decimal:
    parsed = _decimal(value, name)
    if parsed <= 0:
        if parsed == 0:
            return Decimal("1")
        raise MarketDataError(f"{name} must be non-negative")
    if parsed >= 1 and parsed == parsed.to_integral_value():
        return Decimal("1").scaleb(-int(parsed))
    return parsed


def _mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        return {}
    return cast(Mapping[str, object], value)


def _required_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise MarketDataError(f"missing {name}")
    return value


def _decimal(value: object, name: str) -> Decimal:
    if value is None or isinstance(value, bool):
        raise MarketDataError(f"missing or invalid {name}")
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise MarketDataError(f"invalid {name}") from exc
    if not parsed.is_finite():
        raise MarketDataError(f"non-finite {name}")
    return parsed


def _optional_decimal(value: object, *, default: Decimal | None) -> Decimal | None:
    if value is None:
        return default
    return _decimal(value, "decimal")


def _integer(value: object, name: str) -> int:
    if value is None or isinstance(value, bool):
        raise MarketDataError(f"missing or invalid {name}")
    try:
        return int(str(value))
    except ValueError as exc:
        raise MarketDataError(f"invalid {name}") from exc


def _timestamp_from_ms(value: object, *, fallback: datetime | None) -> datetime:
    if value is None:
        if fallback is None:
            raise MarketDataError("missing exchange timestamp")
        return fallback
    milliseconds = _integer(value, "timestamp")
    return datetime.fromtimestamp(milliseconds / 1000, tz=UTC)


def _milliseconds(value: datetime) -> int:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return int(value.timestamp() * 1000)
