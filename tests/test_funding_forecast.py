from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from bstock_funding_carry.models import FundingObservation
from bstock_funding_carry.strategy.funding_forecast import (
    FundingForecastError,
    exponentially_weighted_median,
    forecast_funding,
)

NOW = datetime(2026, 7, 17, tzinfo=UTC)


def observation(hours: int, rate: str, *, finalized: bool = True) -> FundingObservation:
    timestamp = NOW + timedelta(hours=hours)
    return FundingObservation(
        symbol="TSLA/USDT:USDT",
        rate=Decimal(rate),
        settlement_time=timestamp,
        observed_at=timestamp,
        finalized=finalized,
    )


def history() -> tuple[FundingObservation, ...]:
    return tuple(observation(-hours, "0.001") for hours in (24, 16, 8))


def test_nearest_live_rate_does_not_inflate_later_settlements() -> None:
    current = observation(8, "0.01", finalized=False)
    forecast = forecast_funding(current, history(), now=NOW)

    assert [item.rate for item in forecast.settlements] == [
        Decimal("0.01"),
        Decimal("0.001"),
        Decimal("0.001"),
    ]
    assert forecast.total_rate == Decimal("0.012")
    assert forecast.interval == timedelta(hours=8)


def test_negative_rates_are_preserved() -> None:
    negative_history = tuple(observation(-hours, "-0.001") for hours in (24, 16, 8))
    forecast = forecast_funding(
        observation(8, "-0.002", finalized=False), negative_history, now=NOW
    )
    assert forecast.total_rate == Decimal("-0.004")


def test_weighted_median_resists_one_old_spike() -> None:
    values = (
        observation(-24, "0.50"),
        observation(-16, "0.001"),
        observation(-8, "0.001"),
    )
    assert exponentially_weighted_median(
        values, half_life_settlements=Decimal("3")
    ) == Decimal("0.001")


def test_forecast_fails_with_insufficient_finalized_history() -> None:
    with pytest.raises(FundingForecastError, match="two finalized"):
        forecast_funding(
            observation(8, "0.001", finalized=False),
            (observation(-8, "0.001"),),
            now=NOW,
        )

