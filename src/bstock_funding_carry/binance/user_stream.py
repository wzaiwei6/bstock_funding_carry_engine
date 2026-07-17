"""Portfolio Margin user-stream health and CCXT Pro watchers."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Protocol, cast

import ccxt.pro as ccxtpro  # type: ignore[import-untyped]

from bstock_funding_carry.config import BinanceCredentials
from bstock_funding_carry.models import utc_now


class PortfolioStreamApi(Protocol):
    """CCXT Pro methods used for the Portfolio Margin listen-key stream."""

    async def watch_orders(
        self,
        symbol: str | None,
        since: int | None,
        limit: int | None,
        params: Mapping[str, object],
    ) -> object: ...

    async def watch_balance(self, params: Mapping[str, object]) -> object: ...

    async def watch_positions(
        self,
        symbols: Sequence[str] | None,
        since: int | None,
        limit: int | None,
        params: Mapping[str, object],
    ) -> object: ...

    async def close(self) -> object: ...


@dataclass(frozen=True, slots=True)
class StreamHealth:
    """Fail-closed user-stream availability snapshot."""

    available: bool
    degraded: bool
    reason: str | None
    last_event_at: datetime | None


@dataclass(frozen=True, slots=True)
class PortfolioRiskEvent:
    """Normalized Binance Portfolio Margin risk-level event."""

    uni_mmr: Decimal
    equity_usdt: Decimal
    maintenance_margin_usdt: Decimal
    event_time: datetime


def default_portfolio_stream_api(credentials: BinanceCredentials) -> object:
    """Create the included CCXT Pro Portfolio Margin stream client."""

    if not credentials.configured:
        raise ValueError("Binance Portfolio Margin credentials are not configured")
    return cast(
        object,
        ccxtpro.binance(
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
        ),
    )


class PortfolioUserStream:
    """Watch PM orders, balances, and positions or mark the stream degraded."""

    _METHODS = ("watch_orders", "watch_balance", "watch_positions", "close")

    def __init__(self, api: object) -> None:
        supported = all(callable(getattr(api, name, None)) for name in self._METHODS)
        self._api = cast(PortfolioStreamApi, api) if supported else None
        self._health = StreamHealth(
            available=supported,
            degraded=not supported,
            reason=None if supported else "CCXT Pro Portfolio Margin stream is unavailable",
            last_event_at=None,
        )

    @property
    def health(self) -> StreamHealth:
        return self._health

    async def watch_order_updates(self) -> tuple[Mapping[str, object], ...]:
        api = self._require_api()
        try:
            raw = await api.watch_orders(None, None, None, {"portfolioMargin": True})
            rows = _sequence(raw, "order updates")
            result = tuple(_mapping(row, "order update") for row in rows)
            self._mark_healthy()
            return result
        except Exception as exc:
            self._mark_degraded(exc)
            raise

    async def watch_balance_update(self) -> Mapping[str, object]:
        api = self._require_api()
        try:
            result = _mapping(
                await api.watch_balance({"portfolioMargin": True}),
                "balance update",
            )
            self._mark_healthy()
            return result
        except Exception as exc:
            self._mark_degraded(exc)
            raise

    async def watch_position_updates(self) -> tuple[Mapping[str, object], ...]:
        api = self._require_api()
        try:
            raw = await api.watch_positions(
                None,
                None,
                None,
                {"portfolioMargin": True},
            )
            rows = _sequence(raw, "position updates")
            result = tuple(_mapping(row, "position update") for row in rows)
            self._mark_healthy()
            return result
        except Exception as exc:
            self._mark_degraded(exc)
            raise

    async def close(self) -> None:
        if self._api is not None:
            await self._api.close()

    def _require_api(self) -> PortfolioStreamApi:
        if self._api is None:
            raise RuntimeError(
                "Portfolio Margin user stream is unavailable; use REST reconciliation"
            )
        return self._api

    def _mark_healthy(self) -> None:
        self._health = StreamHealth(
            available=True,
            degraded=False,
            reason=None,
            last_event_at=utc_now(),
        )

    def _mark_degraded(self, error: Exception) -> None:
        self._health = StreamHealth(
            available=True,
            degraded=True,
            reason=f"stream error: {type(error).__name__}",
            last_event_at=self._health.last_event_at,
        )


class PortfolioStreamMonitor:
    """Continuously consume PM streams on a dedicated async event-loop thread."""

    def __init__(self, stream: PortfolioUserStream) -> None:
        self._stream = stream
        self._stop = threading.Event()
        self._started = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        thread = self._thread
        return self._started.is_set() and thread is not None and thread.is_alive()

    def start(self, *, startup_timeout_seconds: float = 5.0) -> None:
        """Start active order, balance, and position consumers exactly once."""

        if startup_timeout_seconds <= 0:
            raise ValueError("stream monitor startup timeout must be positive")
        if self._thread is not None:
            raise RuntimeError("Portfolio Margin stream monitor has already started")
        self._thread = threading.Thread(
            target=self._thread_main,
            name="bstock-portfolio-stream",
            daemon=True,
        )
        self._thread.start()
        if not self._started.wait(startup_timeout_seconds):
            self.stop()
            raise RuntimeError("Portfolio Margin stream monitor did not start")

    def stop(self, *, join_timeout_seconds: float = 5.0) -> None:
        """Cancel active watchers and close the CCXT Pro client."""

        if join_timeout_seconds <= 0:
            raise ValueError("stream monitor join timeout must be positive")
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(join_timeout_seconds)

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._run())
        finally:
            self._started.set()

    async def _run(self) -> None:
        watchers = (
            asyncio.create_task(self._watch_orders()),
            asyncio.create_task(self._watch_balance()),
            asyncio.create_task(self._watch_positions()),
        )
        self._started.set()
        try:
            while not self._stop.is_set():
                done, _ = await asyncio.wait(
                    watchers,
                    timeout=0.25,
                    return_when=asyncio.FIRST_EXCEPTION,
                )
                if done:
                    break
        finally:
            for watcher in watchers:
                watcher.cancel()
            await asyncio.gather(*watchers, return_exceptions=True)
            await self._stream.close()

    async def _watch_orders(self) -> None:
        while not self._stop.is_set():
            await self._stream.watch_order_updates()

    async def _watch_balance(self) -> None:
        while not self._stop.is_set():
            await self._stream.watch_balance_update()

    async def _watch_positions(self) -> None:
        while not self._stop.is_set():
            await self._stream.watch_position_updates()


def parse_risk_level_event(payload: Mapping[str, object]) -> PortfolioRiskEvent | None:
    """Parse Binance's raw riskLevelChange event without retaining account payloads."""

    if payload.get("e") != "riskLevelChange":
        return None
    return PortfolioRiskEvent(
        uni_mmr=_decimal(payload.get("u"), "u"),
        equity_usdt=_decimal(payload.get("eq"), "eq"),
        maintenance_margin_usdt=_decimal(payload.get("m"), "m"),
        event_time=_timestamp(payload.get("E")),
    )


def _mapping(value: object, context: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{context} must be a mapping")
    return cast(Mapping[str, object], value)


def _sequence(value: object, context: str) -> Sequence[object]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise TypeError(f"{context} must be a sequence")
    return cast(Sequence[object], value)


def _decimal(value: object, key: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"invalid risk event field: {key}") from exc
    if not result.is_finite():
        raise ValueError(f"non-finite risk event field: {key}")
    return result


def _timestamp(value: object) -> datetime:
    try:
        milliseconds = int(str(value))
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid risk event timestamp") from exc
    return datetime.fromtimestamp(milliseconds / 1000, tz=UTC)
