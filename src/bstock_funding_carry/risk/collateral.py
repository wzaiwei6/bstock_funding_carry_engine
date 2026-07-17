"""Fail-closed Portfolio Margin collateral valuation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from bstock_funding_carry.models import ZERO, AssetBalance, CollateralRate


@dataclass(frozen=True, slots=True)
class CollateralValuation:
    """Auditable official and internally discounted collateral values."""

    asset: str
    quantity: Decimal
    mark_price_usdt: Decimal
    official_rate: Decimal
    exchange_collateral_value_usdt: Decimal
    internal_collateral_value_usdt: Decimal
    verified_eligible: bool
    reason: str | None


def value_collateral(
    balance: AssetBalance,
    collateral_rate: CollateralRate | None,
    *,
    internal_multiplier: Decimal,
    now: datetime,
    maximum_age: timedelta,
) -> CollateralValuation:
    """Value collateral conservatively and return zero for every uncertain branch."""

    _require_aware(now)
    if maximum_age <= timedelta(0):
        raise ValueError("maximum collateral age must be positive")
    if (
        not internal_multiplier.is_finite()
        or internal_multiplier < 0
        or internal_multiplier > Decimal("0.50")
    ):
        raise ValueError("internal multiplier must be between 0 and 0.50")
    quantity = max(ZERO, balance.total)
    zero = CollateralValuation(
        asset=balance.asset,
        quantity=quantity,
        mark_price_usdt=balance.mark_price_usdt,
        official_rate=ZERO,
        exchange_collateral_value_usdt=ZERO,
        internal_collateral_value_usdt=ZERO,
        verified_eligible=False,
        reason=None,
    )
    if collateral_rate is None:
        return _with_reason(zero, "collateral rate is missing")
    if collateral_rate.asset != balance.asset:
        return _with_reason(zero, "collateral rate asset does not match balance")
    age = now.astimezone(UTC) - collateral_rate.observed_at.astimezone(UTC)
    if age < timedelta(0) or age > maximum_age:
        return _with_reason(zero, "collateral rate is stale or future-dated")
    if collateral_rate.rate <= 0:
        return _with_reason(zero, "collateral rate is zero")
    exchange_value = quantity * balance.mark_price_usdt * collateral_rate.rate
    internal_value = exchange_value * internal_multiplier
    return CollateralValuation(
        asset=balance.asset,
        quantity=quantity,
        mark_price_usdt=balance.mark_price_usdt,
        official_rate=collateral_rate.rate,
        exchange_collateral_value_usdt=exchange_value,
        internal_collateral_value_usdt=internal_value,
        verified_eligible=True,
        reason=None,
    )


def _with_reason(value: CollateralValuation, reason: str) -> CollateralValuation:
    return CollateralValuation(
        asset=value.asset,
        quantity=value.quantity,
        mark_price_usdt=value.mark_price_usdt,
        official_rate=value.official_rate,
        exchange_collateral_value_usdt=value.exchange_collateral_value_usdt,
        internal_collateral_value_usdt=value.internal_collateral_value_usdt,
        verified_eligible=False,
        reason=reason,
    )


def _require_aware(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("now must be timezone-aware")

