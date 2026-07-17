from decimal import Decimal

from bstock_funding_carry.models import MarketKind, SymbolRules
from bstock_funding_carry.strategy.universe import apply_history_eligibility, discover_pairs


def rules(
    symbol: str,
    base: str,
    kind: MarketKind,
    *,
    active: bool = True,
) -> SymbolRules:
    return SymbolRules(
        symbol=symbol,
        base=base,
        quote="USDT",
        kind=kind,
        price_step=Decimal("0.01"),
        quantity_step=Decimal("0.001"),
        min_quantity=Decimal("0.001"),
        min_notional=Decimal("5"),
        active=active,
    )


def test_discovery_requires_active_exact_spot_perpetual_mapping() -> None:
    spot = [
        rules("TSLAB/USDT", "TSLAB", MarketKind.SPOT),
        rules("NVDAB/USDT", "NVDAB", MarketKind.SPOT),
        rules("BTC/USDT", "BTC", MarketKind.SPOT),
        rules("BADB/USDT", "BADB", MarketKind.SPOT, active=False),
    ]
    perpetual = [
        rules("TSLA/USDT:USDT", "TSLA", MarketKind.PERPETUAL),
        rules("NVDA/USDT:USDT", "NVDA", MarketKind.PERPETUAL),
        rules("BAD/USDT:USDT", "BAD", MarketKind.PERPETUAL),
    ]

    pairs = discover_pairs(spot, perpetual)

    assert [pair.underlying for pair in pairs] == ["NVDA", "TSLA"]


def test_insufficient_basis_history_is_paper_only() -> None:
    pair = discover_pairs(
        [rules("TSLAB/USDT", "TSLAB", MarketKind.SPOT)],
        [rules("TSLA/USDT:USDT", "TSLA", MarketKind.PERPETUAL)],
    )[0]
    restricted = apply_history_eligibility(
        pair, complete_history_days=3, required_live_days=7
    )
    eligible = apply_history_eligibility(
        pair, complete_history_days=7, required_live_days=7
    )

    assert restricted.paper_only
    assert "3 complete days" in (restricted.reason or "")
    assert not eligible.paper_only

