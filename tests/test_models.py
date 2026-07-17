from datetime import UTC, datetime
from decimal import Decimal

import pytest

from bstock_funding_carry.models import (
    BookLevel,
    EdgeAttribution,
    MarketKind,
    OrderResult,
    OrderState,
    PairMapping,
    SymbolRules,
)


def rules(symbol: str, base: str, kind: MarketKind) -> SymbolRules:
    return SymbolRules(
        symbol=symbol,
        base=base,
        quote="USDT",
        kind=kind,
        price_step=Decimal("0.01"),
        quantity_step=Decimal("0.001"),
        min_quantity=Decimal("0.001"),
        min_notional=Decimal("5"),
    )


def test_pair_mapping_requires_correct_market_kinds() -> None:
    pair = PairMapping(
        underlying="TSLA",
        spot=rules("TSLAB/USDT", "TSLAB", MarketKind.SPOT),
        perpetual=rules("TSLA/USDT:USDT", "TSLA", MarketKind.PERPETUAL),
    )
    assert pair.underlying == "TSLA"

    with pytest.raises(ValueError, match=r"MarketKind\.SPOT"):
        PairMapping(
            underlying="TSLA",
            spot=rules("TSLA/USDT:USDT", "TSLA", MarketKind.PERPETUAL),
            perpetual=rules("TSLA/USDT:USDT", "TSLA", MarketKind.PERPETUAL),
        )


def test_money_models_reject_non_finite_values() -> None:
    with pytest.raises(ValueError, match="finite"):
        BookLevel(price=Decimal("NaN"), quantity=Decimal("1"))


def test_edge_attribution_calculates_cost_complete_profit() -> None:
    attribution = EdgeAttribution(
        funding_income=Decimal("4"),
        entry_fees=Decimal("0.5"),
        exit_fees=Decimal("0.5"),
        entry_impact=Decimal("0.25"),
        exit_slippage_reserve=Decimal("0.25"),
        basis_risk_reserve=Decimal("1"),
    )
    assert attribution.total_costs == Decimal("2.5")
    assert attribution.net_profit == Decimal("1.5")


def test_order_result_rejects_overfill() -> None:
    with pytest.raises(ValueError, match="fills exceed"):
        from bstock_funding_carry.models import Fill, Side

        OrderResult(
            client_order_id="id",
            exchange_order_id="exchange",
            state=OrderState.FILLED,
            requested_quantity=Decimal("1"),
            fills=(
                Fill(
                    fill_id="fill",
                    client_order_id="id",
                    symbol="TSLAB/USDT",
                    side=Side.BUY,
                    quantity=Decimal("2"),
                    price=Decimal("100"),
                    fee_usdt=Decimal("0.1"),
                    filled_at=datetime.now(UTC),
                ),
            ),
        )
