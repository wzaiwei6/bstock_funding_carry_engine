import asyncio
from typing import cast

import pytest

from bstock_funding_carry.binance.user_stream import (
    PortfolioStreamMonitor,
    PortfolioUserStream,
    parse_risk_level_event,
)


class FakeStreamApi:
    def __init__(self) -> None:
        self.params: list[dict[str, object]] = []
        self.closed = False
        self.fail = False

    async def watch_orders(
        self,
        symbol: str | None,
        since: int | None,
        limit: int | None,
        params: object,
    ) -> object:
        del symbol, since, limit
        self.params.append(dict(cast(dict[str, object], params)))
        if self.fail:
            raise TimeoutError("do not retain this message")
        return [{"id": "1"}]

    async def watch_balance(self, params: object) -> object:
        self.params.append(dict(cast(dict[str, object], params)))
        return {"USDT": {"total": 100}}

    async def watch_positions(
        self,
        symbols: object,
        since: int | None,
        limit: int | None,
        params: object,
    ) -> object:
        del symbols, since, limit
        self.params.append(dict(cast(dict[str, object], params)))
        return [{"symbol": "TSLA/USDT:USDT"}]

    async def close(self) -> object:
        self.closed = True
        return None


def test_watchers_force_portfolio_margin_and_track_health() -> None:
    async def scenario() -> None:
        api = FakeStreamApi()
        stream = PortfolioUserStream(api)
        assert (await stream.watch_order_updates())[0]["id"] == "1"
        assert "USDT" in await stream.watch_balance_update()
        assert (await stream.watch_position_updates())[0]["symbol"] == "TSLA/USDT:USDT"
        assert all(params == {"portfolioMargin": True} for params in api.params)
        assert stream.health.available and not stream.health.degraded
        assert stream.health.last_event_at is not None
        await stream.close()
        assert api.closed

    asyncio.run(scenario())


def test_missing_capability_fails_closed_to_rest() -> None:
    stream = PortfolioUserStream(object())
    assert stream.health.degraded
    with pytest.raises(RuntimeError, match="REST reconciliation"):
        asyncio.run(stream.watch_order_updates())


def test_stream_error_is_degraded_without_secret_message() -> None:
    async def scenario() -> None:
        api = FakeStreamApi()
        api.fail = True
        stream = PortfolioUserStream(api)
        with pytest.raises(TimeoutError):
            await stream.watch_order_updates()
        assert stream.health.degraded
        assert stream.health.reason == "stream error: TimeoutError"

    asyncio.run(scenario())


def test_risk_level_event_parser() -> None:
    event = parse_risk_level_event(
        {"e": "riskLevelChange", "E": 1_721_376_000_000, "u": "2.8", "eq": "900", "m": "50"}
    )
    assert event is not None
    assert str(event.uni_mmr) == "2.8"
    assert parse_risk_level_event({"e": "ACCOUNT_UPDATE"}) is None


def test_background_monitor_starts_and_stops_active_consumers() -> None:
    class BlockingStreamApi(FakeStreamApi):
        async def watch_orders(
            self,
            symbol: str | None,
            since: int | None,
            limit: int | None,
            params: object,
        ) -> object:
            del symbol, since, limit, params
            await asyncio.sleep(60)
            return []

        async def watch_balance(self, params: object) -> object:
            del params
            await asyncio.sleep(60)
            return {}

        async def watch_positions(
            self,
            symbols: object,
            since: int | None,
            limit: int | None,
            params: object,
        ) -> object:
            del symbols, since, limit, params
            await asyncio.sleep(60)
            return []

    stream = PortfolioUserStream(BlockingStreamApi())
    monitor = PortfolioStreamMonitor(stream)
    monitor.start(startup_timeout_seconds=1)
    assert monitor.running
    monitor.stop(join_timeout_seconds=1)
    assert not monitor.running
