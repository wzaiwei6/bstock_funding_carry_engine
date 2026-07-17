from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from bstock_funding_carry.config import LiveConfig, StrategyConfig
from bstock_funding_carry.engine.portfolio_manager import PortfolioManager
from bstock_funding_carry.models import (
    EdgeAttribution,
    EdgeEstimate,
    MarketKind,
    PairedPosition,
    PairMapping,
    PositionState,
    RunMode,
    SymbolRules,
)

NOW = datetime(2026, 7, 17, tzinfo=UTC)


def pair(name: str) -> PairMapping:
    common = {
        "quote": "USDT",
        "price_step": Decimal("0.01"),
        "quantity_step": Decimal("0.001"),
        "min_quantity": Decimal("0.001"),
        "min_notional": Decimal("5"),
    }
    return PairMapping(
        underlying=name,
        spot=SymbolRules(
            symbol=f"{name}B/USDT", base=f"{name}B", kind=MarketKind.SPOT, **common
        ),
        perpetual=SymbolRules(
            symbol=f"{name}/USDT:USDT",
            base=name,
            kind=MarketKind.PERPETUAL,
            **common,
        ),
    )


def estimate(name: str, profit: str, *, notional: str = "100") -> EdgeEstimate:
    notional_value = Decimal(notional)
    net_profit = Decimal(profit)
    return EdgeEstimate(
        pair=pair(name),
        notional_usdt=notional_value,
        attribution=EdgeAttribution(
            funding_income=net_profit,
            entry_fees=Decimal("0"),
            exit_fees=Decimal("0"),
            entry_impact=Decimal("0"),
            exit_slippage_reserve=Decimal("0"),
            basis_risk_reserve=Decimal("0"),
        ),
        net_edge_bps=net_profit / notional_value * Decimal("10000"),
        liquid=True,
        live_eligible=True,
        calculated_at=NOW,
    )


def position(name: str, edge: str) -> PairedPosition:
    return PairedPosition(
        position_id=f"position-{name}",
        pair=pair(name),
        state=PositionState.OPEN,
        spot_quantity=Decimal("1"),
        perpetual_quantity=Decimal("1"),
        spot_notional_usdt=Decimal("100"),
        perpetual_notional_usdt=Decimal("100"),
        opened_at=NOW - timedelta(hours=1),
        updated_at=NOW,
        expected_net_edge_bps=Decimal(edge),
    )


def test_paper_selects_top_three_without_rotating_existing() -> None:
    manager = PortfolioManager(StrategyConfig(), LiveConfig())
    existing = (position("TSLA", "20"),)
    selections = manager.select_entries(
        (
            estimate("NVDA", "3"),
            estimate("MU", "2"),
            estimate("AMD", "1"),
            estimate("TSLA", "10"),
        ),
        existing,
        mode=RunMode.PAPER,
        canary_promoted=False,
    )
    assert [selection.estimate.pair.underlying for selection in selections] == ["NVDA", "MU"]


def test_live_canary_is_one_position_at_100_usdt() -> None:
    live = LiveConfig(enabled=True, capital_budget_usdt=Decimal("1500"))
    manager = PortfolioManager(StrategyConfig(), live)
    selections = manager.select_entries(
        (estimate("NVDA", "3"), estimate("MU", "2")),
        (),
        mode=RunMode.LIVE,
        canary_promoted=False,
    )
    assert len(selections) == 1
    assert selections[0].notional_usdt == Decimal("100")


def test_live_rejects_paper_only_estimate() -> None:
    live = LiveConfig(enabled=True, capital_budget_usdt=Decimal("1500"))
    manager = PortfolioManager(StrategyConfig(), live)
    candidate = replace(estimate("NVDA", "3"), live_eligible=False)
    assert not manager.select_entries(
        (candidate,), (), mode=RunMode.LIVE, canary_promoted=True
    )


def test_reduction_order_is_lowest_edge_first() -> None:
    positions = (position("NVDA", "30"), position("MU", "10"), position("TSLA", "20"))
    ordered = PortfolioManager.reduction_order(positions)
    assert [item.pair.underlying for item in ordered] == ["MU", "TSLA", "NVDA"]

