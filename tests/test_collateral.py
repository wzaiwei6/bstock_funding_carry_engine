from datetime import UTC, datetime, timedelta
from decimal import Decimal

from bstock_funding_carry.models import AssetBalance, CollateralRate
from bstock_funding_carry.risk.collateral import value_collateral

NOW = datetime(2026, 7, 17, tzinfo=UTC)
BALANCE = AssetBalance(
    asset="TSLAB",
    total=Decimal("2"),
    available=Decimal("2"),
    mark_price_usdt=Decimal("100"),
)


def test_collateral_applies_exchange_rate_then_extra_half() -> None:
    result = value_collateral(
        BALANCE,
        CollateralRate(asset="TSLAB", rate=Decimal("0.8"), observed_at=NOW),
        internal_multiplier=Decimal("0.50"),
        now=NOW,
        maximum_age=timedelta(seconds=10),
    )
    assert result.exchange_collateral_value_usdt == Decimal("160.0")
    assert result.internal_collateral_value_usdt == Decimal("80.000")
    assert result.verified_eligible


def test_missing_zero_and_stale_rates_fail_closed() -> None:
    cases = (
        None,
        CollateralRate(asset="TSLAB", rate=Decimal("0"), observed_at=NOW),
        CollateralRate(
            asset="TSLAB", rate=Decimal("0.8"), observed_at=NOW - timedelta(seconds=11)
        ),
    )
    for rate in cases:
        result = value_collateral(
            BALANCE,
            rate,
            internal_multiplier=Decimal("0.50"),
            now=NOW,
            maximum_age=timedelta(seconds=10),
        )
        assert result.internal_collateral_value_usdt == 0
        assert not result.verified_eligible
        assert result.reason

