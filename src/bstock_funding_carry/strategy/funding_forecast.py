"""Conservative 24-hour funding forecast calculations."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from statistics import median

from bstock_funding_carry.models import ZERO, FundingObservation


class FundingForecastError(ValueError):
    """Funding history cannot support the approved forecast."""


@dataclass(frozen=True, slots=True)
class ForecastSettlement:
    """One projected funding settlement."""

    settlement_time: datetime
    rate: Decimal
    source: str

    def __post_init__(self) -> None:
        if self.settlement_time.tzinfo is None or self.settlement_time.utcoffset() is None:
            raise ValueError("settlement_time must be timezone-aware")
        if not self.rate.is_finite():
            raise ValueError("forecast rate must be finite")
        if not self.source:
            raise ValueError("forecast source is required")


@dataclass(frozen=True, slots=True)
class FundingForecast:
    """Projected finalized settlement schedule inside a fixed horizon."""

    symbol: str
    generated_at: datetime
    horizon: timedelta
    interval: timedelta
    settlements: tuple[ForecastSettlement, ...]

    def __post_init__(self) -> None:
        if not self.symbol:
            raise ValueError("symbol is required")
        if self.generated_at.tzinfo is None or self.generated_at.utcoffset() is None:
            raise ValueError("generated_at must be timezone-aware")
        if self.horizon <= timedelta(0) or self.interval <= timedelta(0):
            raise ValueError("forecast horizon and interval must be positive")

    @property
    def total_rate(self) -> Decimal:
        return sum((settlement.rate for settlement in self.settlements), start=ZERO)


def forecast_funding(
    current: FundingObservation,
    history: tuple[FundingObservation, ...],
    *,
    now: datetime,
    horizon: timedelta = timedelta(hours=24),
    history_size: int = 21,
    half_life_settlements: Decimal = Decimal("3"),
) -> FundingForecast:
    """Forecast nearest funding from live observation and later funding from robust history."""

    _require_aware(now, "now")
    if horizon <= timedelta(0):
        raise ValueError("forecast horizon must be positive")
    if history_size < 3:
        raise ValueError("history_size must be at least three")
    if not half_life_settlements.is_finite() or half_life_settlements <= 0:
        raise ValueError("half life must be positive and finite")
    finalized = tuple(
        sorted(
            (
                observation
                for observation in history
                if observation.finalized and observation.settlement_time <= now
            ),
            key=lambda observation: observation.settlement_time,
        )[-history_size:]
    )
    if len(finalized) < 2:
        raise FundingForecastError("at least two finalized settlements are required")
    interval = infer_settlement_interval(finalized, current)
    historical_rate = exponentially_weighted_median(
        finalized,
        half_life_settlements=half_life_settlements,
    )
    window_end = now + horizon
    settlements: list[ForecastSettlement] = []
    next_time = current.settlement_time.astimezone(UTC)
    while next_time <= now:
        next_time += interval
    sequence = 0
    while next_time <= window_end:
        rate = current.rate if sequence == 0 else historical_rate
        source = "nearest_exchange_observation" if sequence == 0 else "weighted_history_median"
        settlements.append(ForecastSettlement(next_time, rate, source))
        next_time += interval
        sequence += 1
    return FundingForecast(
        symbol=current.symbol,
        generated_at=now.astimezone(UTC),
        horizon=horizon,
        interval=interval,
        settlements=tuple(settlements),
    )


def infer_settlement_interval(
    history: tuple[FundingObservation, ...],
    current: FundingObservation,
) -> timedelta:
    """Infer the current positive funding interval from exchange timestamps."""

    ordered = sorted(history, key=lambda observation: observation.settlement_time)
    differences = [
        int((right.settlement_time - left.settlement_time).total_seconds())
        for left, right in pairwise(ordered)
        if right.settlement_time > left.settlement_time
    ]
    if ordered and current.settlement_time > ordered[-1].settlement_time:
        differences.append(
            int((current.settlement_time - ordered[-1].settlement_time).total_seconds())
        )
    positive = [difference for difference in differences if difference > 0]
    if not positive:
        raise FundingForecastError("unable to infer a positive funding interval")
    interval_seconds = median(positive)
    if interval_seconds < 60:
        raise FundingForecastError("inferred funding interval is implausibly short")
    return timedelta(seconds=float(interval_seconds))


def exponentially_weighted_median(
    history: tuple[FundingObservation, ...],
    *,
    half_life_settlements: Decimal,
) -> Decimal:
    """Return a spike-resistant median that gives recent settlements more weight."""

    if not history:
        raise FundingForecastError("funding history is empty")
    if not half_life_settlements.is_finite() or half_life_settlements <= 0:
        raise ValueError("half life must be positive and finite")
    ordered_by_time = sorted(history, key=lambda observation: observation.settlement_time)
    weighted_values: list[tuple[Decimal, Decimal]] = []
    for age, observation in enumerate(reversed(ordered_by_time)):
        weight_float = math.pow(0.5, age / float(half_life_settlements))
        weighted_values.append((observation.rate, Decimal(str(weight_float))))
    weighted_values.sort(key=lambda item: item[0])
    total_weight = sum((weight for _, weight in weighted_values), start=ZERO)
    threshold = total_weight / Decimal("2")
    cumulative = ZERO
    for rate, weight in weighted_values:
        cumulative += weight
        if cumulative >= threshold:
            return rate
    return weighted_values[-1][0]


def _require_aware(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
