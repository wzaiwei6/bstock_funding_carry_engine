from datetime import UTC, datetime, timedelta
from decimal import Decimal

from bstock_funding_carry.models import (
    BasisSample,
    ExecutablePrice,
    FeeSchedule,
    FundingObservation,
    MarketKind,
    PairMapping,
    SymbolRules,
)
from bstock_funding_carry.strategy.edge_model import (
    EdgeInputs,
    adverse_basis_reserve_bps,
    calculate_edge,
    complete_history_days,
    is_entry_candidate,
    rank_candidates,
)
from bstock_funding_carry.strategy.funding_forecast import forecast_funding

NOW = datetime(2026, 7, 17, tzinfo=UTC)


def pair() -> PairMapping:
    common = {
        "quote": "USDT",
        "price_step": Decimal("0.01"),
        "quantity_step": Decimal("0.001"),
        "min_quantity": Decimal("0.001"),
        "min_notional": Decimal("5"),
    }
    return PairMapping(
        underlying="TSLA",
        spot=SymbolRules(
            symbol="TSLAB/USDT", base="TSLAB", kind=MarketKind.SPOT, **common
        ),
        perpetual=SymbolRules(
            symbol="TSLA/USDT:USDT",
            base="TSLA",
            kind=MarketKind.PERPETUAL,
            **common,
        ),
    )


def forecast(rate: str = "0.003"):
    history = tuple(
        FundingObservation(
            symbol="TSLA/USDT:USDT",
            rate=Decimal(rate),
            settlement_time=NOW - timedelta(hours=hours),
            observed_at=NOW - timedelta(hours=hours),
            finalized=True,
        )
        for hours in (24, 16, 8)
    )
    current = FundingObservation(
        symbol="TSLA/USDT:USDT",
        rate=Decimal(rate),
        settlement_time=NOW + timedelta(hours=8),
        observed_at=NOW,
        finalized=False,
    )
    return forecast_funding(current, history, now=NOW)


def execution(price: str) -> ExecutablePrice:
    return ExecutablePrice(
        average_price=Decimal(price),
        filled_quantity=Decimal("5"),
        requested_quantity=Decimal("5"),
        quote_value=Decimal(price) * Decimal("5"),
        complete=True,
    )


def inputs(rate: str = "0.003") -> EdgeInputs:
    return EdgeInputs(
        pair=pair(),
        notional_usdt=Decimal("500"),
        forecast=forecast(rate),
        fees=FeeSchedule(
            spot_taker_rate=Decimal("0.001"),
            perpetual_taker_rate=Decimal("0.0005"),
            source="account",
        ),
        spot_entry=execution("100.05"),
        perpetual_entry=execution("99.95"),
        spot_mid_price=Decimal("100"),
        perpetual_mid_price=Decimal("100"),
        exit_impact_bps=Decimal("5"),
        basis_reserve_bps=Decimal("10"),
        complete_basis_history_days=14,
    )


def test_edge_deducts_every_cost_and_passes_safety_margin() -> None:
    estimate = calculate_edge(
        inputs(),
        minimum_net_edge_bps=Decimal("10"),
        exit_slippage_floor_bps=Decimal("5"),
        live_minimum_basis_history_days=7,
    )
    assert estimate.attribution.funding_income == Decimal("4.500")
    assert estimate.attribution.entry_fees == Decimal("0.7500")
    assert estimate.attribution.exit_fees == Decimal("0.7500")
    assert estimate.expected_net_profit > 0
    assert estimate.net_edge_bps >= Decimal("10")
    assert is_entry_candidate(estimate, Decimal("10"))


def test_unprofitable_edge_is_rejected() -> None:
    estimate = calculate_edge(
        inputs("0.0001"),
        minimum_net_edge_bps=Decimal("10"),
        exit_slippage_floor_bps=Decimal("5"),
        live_minimum_basis_history_days=7,
    )
    assert estimate.expected_net_profit < 0
    assert not is_entry_candidate(estimate, Decimal("10"))
    assert any("not positive" in reason for reason in estimate.rejection_reasons)


def test_adverse_basis_reserve_uses_95th_percentile_widening() -> None:
    samples = tuple(
        BasisSample(observed_at=NOW + timedelta(hours=hour), basis_bps=Decimal(hour))
        for hour in range(49)
    )
    assert adverse_basis_reserve_bps(samples) == Decimal("24")
    assert complete_history_days(samples) == 2


def test_ranking_uses_net_profit_first() -> None:
    high = calculate_edge(
        inputs("0.004"),
        minimum_net_edge_bps=Decimal("10"),
        exit_slippage_floor_bps=Decimal("5"),
        live_minimum_basis_history_days=7,
    )
    low = calculate_edge(
        inputs("0.003"),
        minimum_net_edge_bps=Decimal("10"),
        exit_slippage_floor_bps=Decimal("5"),
        live_minimum_basis_history_days=7,
    )
    assert rank_candidates((low, high))[0] is high

