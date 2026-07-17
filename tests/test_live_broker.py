from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from bstock_funding_carry.brokers.live import LiveBroker, LiveGateStatus
from bstock_funding_carry.models import (
    MarketKind,
    OrderIntent,
    OrderResult,
    OrderState,
    Side,
)

NOW = datetime(2026, 7, 17, tzinfo=UTC)


class FakeLiveClient:
    def __init__(self) -> None:
        self.submit_calls = 0

    def submit_ioc(self, intent: OrderIntent) -> OrderResult:
        self.submit_calls += 1
        return OrderResult(
            client_order_id=intent.client_order_id,
            exchange_order_id="42",
            state=OrderState.SUBMITTED,
            requested_quantity=intent.quantity,
            fills=(),
        )

    def lookup_order(self, intent: OrderIntent) -> OrderResult | None:
        return self.submit_ioc(intent)

    def cancel_order(self, intent: OrderIntent) -> OrderResult:
        result = self.submit_ioc(intent)
        return replace(result, state=OrderState.CANCELED)


def intent() -> OrderIntent:
    return OrderIntent(
        intent_id="intent-live",
        client_order_id="client-live",
        symbol="TSLAB/USDT",
        market=MarketKind.SPOT,
        side=Side.BUY,
        quantity=Decimal("0.5"),
        limit_price=Decimal("200"),
        reduce_only=False,
        created_at=NOW,
    )


def passing_gate() -> LiveGateStatus:
    return LiveGateStatus(
        paper_passed=True,
        approval_present=True,
        code_digest_matches=True,
        config_digest_matches=True,
        live_limits_passed=True,
        canary_promoted=False,
    )


@pytest.mark.parametrize(
    "field",
    [
        "paper_passed",
        "approval_present",
        "code_digest_matches",
        "config_digest_matches",
        "live_limits_passed",
    ],
)
def test_each_missing_gate_prevents_live_order_call(field: str) -> None:
    client = FakeLiveClient()
    failed = replace(passing_gate(), **{field: False})
    broker = LiveBroker(client, lambda _: failed)
    with pytest.raises(PermissionError, match="live order blocked"):
        broker.submit_ioc(intent())
    assert client.submit_calls == 0


def test_all_gates_route_and_allow_reconciliation() -> None:
    client = FakeLiveClient()
    broker = LiveBroker(client, lambda _: passing_gate())
    submitted = broker.submit_ioc(intent())
    assert submitted.state is OrderState.SUBMITTED
    assert broker.lookup_order("client-live") is not None
    assert broker.cancel_order("client-live").state is OrderState.CANCELED


def test_unknown_intent_cannot_be_reconciled() -> None:
    broker = LiveBroker(FakeLiveClient(), lambda _: passing_gate())
    with pytest.raises(LookupError, match="unknown live"):
        broker.lookup_order("missing")
