from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from bstock_funding_carry.config import LiveConfig, StrategyConfig
from bstock_funding_carry.engine.portfolio_manager import PortfolioManager
from bstock_funding_carry.engine.runner import (
    CandidateScan,
    ExitConfirmationTracker,
    RuntimeHealth,
    ScannedCandidate,
    StrategyRunner,
)
from bstock_funding_carry.models import (
    EdgeAttribution,
    EdgeEstimate,
    FundingObservation,
    MarketKind,
    PairedPosition,
    PairMapping,
    PositionState,
    RiskDecision,
    RiskTier,
    RunMode,
    SymbolRules,
)
from bstock_funding_carry.storage.database import Database
from bstock_funding_carry.storage.repositories import LedgerRepository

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


def candidate(net: str = "1", rate: str = "0.001") -> ScannedCandidate:
    funding = Decimal(net) + Decimal("0.2")
    estimate = EdgeEstimate(
        pair=pair(),
        notional_usdt=Decimal("100"),
        attribution=EdgeAttribution(
            funding_income=funding,
            entry_fees=Decimal("0.05"),
            exit_fees=Decimal("0.05"),
            entry_impact=Decimal("0.05"),
            exit_slippage_reserve=Decimal("0.05"),
            basis_risk_reserve=Decimal("0"),
        ),
        net_edge_bps=Decimal(net) / Decimal("100") * Decimal("10000"),
        liquid=True,
        live_eligible=True,
        calculated_at=NOW,
        rejection_reasons=() if Decimal(net) > 0 else ("expected net profit is not positive",),
    )
    return ScannedCandidate(
        estimate,
        Decimal("0.5"),
        Decimal("201"),
        Decimal("199"),
        Decimal("198"),
        Decimal("202"),
        Decimal(rate),
    )


class FakeScanner:
    def __init__(self, current: ScannedCandidate, *, healthy: bool = True) -> None:
        self.current = current
        self.healthy = healthy

    def scan(self) -> CandidateScan:
        return CandidateScan((self.current,), 1, self.healthy, (), NOW)


def position() -> PairedPosition:
    return PairedPosition(
        "position-1",
        pair(),
        PositionState.OPEN,
        Decimal("0.5"),
        Decimal("0.5"),
        Decimal("100"),
        Decimal("100"),
        NOW,
        NOW,
        Decimal("100"),
    )


def ledger(tmp_path: Path) -> LedgerRepository:
    database = Database(tmp_path / "runner.db")
    database.initialize()
    return LedgerRepository(database)


def normal_risk(_: tuple[PairedPosition, ...]) -> RiskDecision:
    return RiskDecision(True, RiskTier.NORMAL, ())


def test_exit_confirmation_requires_two_consecutive_healthy_checks() -> None:
    tracker = ExitConfirmationTracker()
    assert tracker.observe(
        "p", expected_net_profit=Decimal("0"), nearest_funding_rate=Decimal("0"), healthy=True
    ) is None
    assert tracker.observe(
        "p", expected_net_profit=Decimal("0"), nearest_funding_rate=Decimal("0"), healthy=False
    ) is None
    assert tracker.observe(
        "p", expected_net_profit=Decimal("0"), nearest_funding_rate=Decimal("0"), healthy=True
    ) is None
    signal = tracker.observe(
        "p", expected_net_profit=Decimal("0"), nearest_funding_rate=Decimal("0"), healthy=True
    )
    assert signal is not None and not signal.priority


def test_negative_funding_exit_is_priority() -> None:
    tracker = ExitConfirmationTracker()
    tracker.observe(
        "p", expected_net_profit=Decimal("1"), nearest_funding_rate=Decimal("-0.1"), healthy=True
    )
    signal = tracker.observe(
        "p", expected_net_profit=Decimal("1"), nearest_funding_rate=Decimal("-0.1"), healthy=True
    )
    assert signal is not None and signal.priority


def test_runner_freezes_entry_on_degraded_stream(tmp_path: Path) -> None:
    runner = StrategyRunner(
        FakeScanner(candidate()),
        PortfolioManager(StrategyConfig(), LiveConfig()),
        ledger(tmp_path),
        mode=RunMode.PAPER,
        risk_provider=normal_risk,
        runtime_health_provider=lambda: RuntimeHealth(
            user_stream_healthy=False,
            reasons=("stream degraded",),
        ),
    )
    result = runner.run_cycle(())
    assert result.entries_frozen
    assert not result.allocations


def test_runner_selects_profitable_entry_and_calls_handler(tmp_path: Path) -> None:
    calls: list[str] = []
    runner = StrategyRunner(
        FakeScanner(candidate()),
        PortfolioManager(StrategyConfig(), LiveConfig()),
        ledger(tmp_path),
        mode=RunMode.PAPER,
        risk_provider=normal_risk,
        entry_handler=lambda allocation, plan: calls.append(plan.estimate.pair.underlying),
    )
    result = runner.run_cycle(())
    assert len(result.allocations) == 1
    assert calls == ["TSLA"]


def test_risk_reduction_exit_bypasses_profit_confirmation(tmp_path: Path) -> None:
    exits: list[str] = []
    runner = StrategyRunner(
        FakeScanner(candidate()),
        PortfolioManager(StrategyConfig(), LiveConfig()),
        ledger(tmp_path),
        mode=RunMode.PAPER,
        risk_provider=lambda _: RiskDecision(
            False,
            RiskTier.REDUCE,
            ("reduce",),
            reduction_position_ids=("position-1",),
        ),
        exit_handler=lambda owned, plan, signal: exits.append(signal.position_id),
    )
    result = runner.run_cycle((position(),))
    assert result.exits[0].priority
    assert exits == ["position-1"]


def test_finalized_funding_is_booked_once_during_open_position(tmp_path: Path) -> None:
    repository = ledger(tmp_path)
    observation = FundingObservation(
        symbol="TSLA/USDT:USDT",
        rate=Decimal("0.001"),
        settlement_time=NOW - timedelta(hours=1),
        observed_at=NOW - timedelta(hours=1),
        finalized=True,
    )
    plan = replace(candidate(), finalized_funding=(observation,))
    runner = StrategyRunner(
        FakeScanner(plan),
        PortfolioManager(StrategyConfig(), LiveConfig()),
        repository,
        mode=RunMode.PAPER,
        risk_provider=normal_risk,
    )
    owned = replace(position(), opened_at=NOW - timedelta(hours=2))
    runner.run_cycle((owned,))
    runner.run_cycle((owned,))
    with repository.database.transaction() as connection:
        rows = connection.execute(
            "SELECT amount_usdt, mode FROM funding_ledger"
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["amount_usdt"] == "0.100"
    assert rows[0]["mode"] == "paper"
