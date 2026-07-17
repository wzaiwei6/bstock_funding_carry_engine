from datetime import UTC, datetime, timedelta
from decimal import Decimal

from bstock_funding_carry.config import RiskConfig
from bstock_funding_carry.models import (
    AccountSnapshot,
    ExchangePosition,
    MarketKind,
    PairMapping,
    RiskTier,
    SymbolRules,
)
from bstock_funding_carry.risk.manager import RiskManager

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


def account(
    uni_mmr: str,
    *,
    equity: str = "10000",
    maintenance: str = "1000",
    available: str = "5000",
    positions: tuple[ExchangePosition, ...] = (),
) -> AccountSnapshot:
    return AccountSnapshot(
        uni_mmr=Decimal(uni_mmr),
        equity_usdt=Decimal(equity),
        maintenance_margin_usdt=Decimal(maintenance),
        available_balance_usdt=Decimal(available),
        positions=positions,
        observed_at=NOW,
    )


def test_account_risk_tiers_are_conservative() -> None:
    manager = RiskManager(RiskConfig())
    assert manager.account_decision(account("3.0"), ()).tier is RiskTier.NORMAL
    assert manager.account_decision(account("2.9"), ()).tier is RiskTier.FREEZE
    assert manager.account_decision(account("2.4"), ()).tier is RiskTier.REDUCE
    assert manager.account_decision(account("2.0"), ()).tier is RiskTier.EMERGENCY


def test_exchange_risk_event_forces_emergency() -> None:
    decision = RiskManager(RiskConfig()).account_decision(
        account("10"), (), risk_events=("MARGIN_CALL",)
    )
    assert decision.tier is RiskTier.EMERGENCY
    assert not decision.allowed


def test_entry_stresses_candidate_collateral_to_zero() -> None:
    decision = RiskManager(RiskConfig()).entry_decision(
        account("10"),
        pair(),
        candidate_notional_usdt=Decimal("500"),
        adverse_basis_loss_usdt=Decimal("50"),
        reserved_costs_usdt=Decimal("10"),
        collateral_verified=True,
        owned_symbols=(),
        now=NOW,
        maximum_snapshot_age=timedelta(seconds=10),
    )
    assert decision.allowed
    assert decision.stressed_uni_mmr is not None
    assert decision.stressed_uni_mmr > Decimal("3")


def test_entry_blocks_unverified_collateral_and_foreign_position() -> None:
    foreign = ExchangePosition(
        symbol="TSLA/USDT:USDT",
        quantity=Decimal("1"),
        notional_usdt=Decimal("100"),
    )
    decision = RiskManager(RiskConfig()).entry_decision(
        account("10", positions=(foreign,)),
        pair(),
        candidate_notional_usdt=Decimal("100"),
        adverse_basis_loss_usdt=Decimal("1"),
        reserved_costs_usdt=Decimal("1"),
        collateral_verified=False,
        owned_symbols=(),
        now=NOW,
        maximum_snapshot_age=timedelta(seconds=10),
    )
    assert not decision.allowed
    assert any("collateral" in reason for reason in decision.reasons)
    assert any("conflict" in reason for reason in decision.reasons)


def test_small_account_fails_stressed_uni_mmr() -> None:
    decision = RiskManager(RiskConfig()).entry_decision(
        account("3", equity="3000"),
        pair(),
        candidate_notional_usdt=Decimal("500"),
        adverse_basis_loss_usdt=Decimal("50"),
        reserved_costs_usdt=Decimal("10"),
        collateral_verified=True,
        owned_symbols=(),
        now=NOW,
        maximum_snapshot_age=timedelta(seconds=10),
    )
    assert not decision.allowed
    assert any("stressed uniMMR" in reason for reason in decision.reasons)

