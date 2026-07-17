from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from bstock_funding_carry.brokers.base import OrderOutcomeUnknown
from bstock_funding_carry.engine.order_executor import EntryExecutionRequest, OrderExecutor
from bstock_funding_carry.models import (
    EdgeAttribution,
    EdgeEstimate,
    Fill,
    MarketKind,
    OrderIntent,
    OrderResult,
    OrderState,
    PairMapping,
    SymbolRules,
)
from bstock_funding_carry.storage.database import Database
from bstock_funding_carry.storage.repositories import LedgerRepository

NOW = datetime(2026, 7, 17, tzinfo=UTC)


class ScriptedBroker:
    def __init__(self, scripts: list[Decimal | str]) -> None:
        self.scripts = scripts
        self.intents: list[OrderIntent] = []
        self.results: dict[str, OrderResult] = {}

    def submit_ioc(self, intent: OrderIntent) -> OrderResult:
        self.intents.append(intent)
        script = self.scripts.pop(0)
        if script == "unknown":
            raise OrderOutcomeUnknown("timeout")
        quantity = min(intent.quantity, Decimal(script))
        fills = ()
        if quantity > 0:
            fills = (
                Fill(
                    fill_id=f"fill-{len(self.intents)}",
                    client_order_id=intent.client_order_id,
                    symbol=intent.symbol,
                    side=intent.side,
                    quantity=quantity,
                    price=intent.limit_price,
                    fee_usdt=Decimal("0"),
                    filled_at=NOW,
                ),
            )
        state = (
            OrderState.FILLED
            if quantity == intent.quantity
            else OrderState.PARTIALLY_FILLED
            if quantity > 0
            else OrderState.CANCELED
        )
        result = OrderResult(
            client_order_id=intent.client_order_id,
            exchange_order_id=f"exchange-{len(self.intents)}",
            state=state,
            requested_quantity=intent.quantity,
            fills=fills,
        )
        self.results[intent.client_order_id] = result
        return result

    def lookup_order(self, client_order_id: str) -> OrderResult | None:
        return self.results.get(client_order_id)

    def cancel_order(self, client_order_id: str) -> OrderResult:
        return self.results[client_order_id]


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


def estimate() -> EdgeEstimate:
    return EdgeEstimate(
        pair=pair(),
        notional_usdt=Decimal("100"),
        attribution=EdgeAttribution(
            funding_income=Decimal("2"),
            entry_fees=Decimal("0"),
            exit_fees=Decimal("0"),
            entry_impact=Decimal("0"),
            exit_slippage_reserve=Decimal("0"),
            basis_risk_reserve=Decimal("0"),
        ),
        net_edge_bps=Decimal("200"),
        liquid=True,
        live_eligible=True,
        calculated_at=NOW,
    )


def executor(
    tmp_path: Path,
    broker: ScriptedBroker,
    *,
    monotonic: Callable[[], float] = lambda: 0.0,
) -> OrderExecutor:
    database = Database(tmp_path / "ledger.db")
    database.initialize()
    return OrderExecutor(
        broker,
        LedgerRepository(database),
        clock=lambda: NOW,
        monotonic=monotonic,
    )


def request() -> EntryExecutionRequest:
    return EntryExecutionRequest(
        position_id="position-1",
        estimate=estimate(),
        spot_quantity=Decimal("1"),
        spot_limit_price=Decimal("100"),
        perpetual_limit_price=Decimal("100"),
    )


def test_successful_entry_opens_delta_matched_pair(tmp_path: Path) -> None:
    broker = ScriptedBroker([Decimal("1"), Decimal("1")])
    outcome = executor(tmp_path, broker).open_pair(request())
    assert outcome.position.state.value == "open"
    assert outcome.position.hedge_mismatch_ratio == 0
    assert not outcome.incidents
    assert len({intent.client_order_id for intent in broker.intents}) == 2


def test_unknown_spot_outcome_requires_recovery(tmp_path: Path) -> None:
    outcome = executor(tmp_path, ScriptedBroker(["unknown"])).open_pair(request())
    assert outcome.position.state.value == "recovery_required"
    assert outcome.order_results[0].state is OrderState.UNKNOWN


def test_incomplete_hedge_is_fully_rolled_back(tmp_path: Path) -> None:
    broker = ScriptedBroker(
        [Decimal("1"), Decimal("0.2"), Decimal("0"), Decimal("0.2"), Decimal("1")]
    )
    outcome = executor(tmp_path, broker).open_pair(request())
    assert outcome.position.state.value == "flat"
    assert outcome.position.spot_quantity == 0
    assert outcome.position.perpetual_quantity == 0
    assert any("incomplete" in incident for incident in outcome.incidents)


def test_exposure_over_five_seconds_rolls_back(tmp_path: Path) -> None:
    ticks = iter((0.0, 6.0))
    broker = ScriptedBroker([Decimal("1"), Decimal("1"), Decimal("1"), Decimal("1")])
    outcome = executor(tmp_path, broker, monotonic=lambda: next(ticks)).open_pair(request())
    assert outcome.position.state.value == "flat"
    assert any("one-sided exposure" in incident for incident in outcome.incidents)
