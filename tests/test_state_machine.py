from datetime import UTC, datetime
from decimal import Decimal

import pytest

from bstock_funding_carry.engine.state_machine import InvalidTransition, PositionStateMachine
from bstock_funding_carry.models import (
    MarketKind,
    PairedPosition,
    PairMapping,
    PositionState,
    SymbolRules,
)

NOW = datetime(2026, 7, 17, tzinfo=UTC)


def position(state: PositionState = PositionState.FLAT) -> PairedPosition:
    common = {
        "quote": "USDT",
        "price_step": Decimal("0.01"),
        "quantity_step": Decimal("0.001"),
        "min_quantity": Decimal("0.001"),
        "min_notional": Decimal("5"),
    }
    pair = PairMapping(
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
    return PairedPosition(
        position_id="position-1",
        pair=pair,
        state=state,
        spot_quantity=Decimal("0"),
        perpetual_quantity=Decimal("0"),
        spot_notional_usdt=Decimal("0"),
        perpetual_notional_usdt=Decimal("0"),
        opened_at=None,
        updated_at=NOW,
        expected_net_edge_bps=Decimal("20"),
    )


def test_valid_transition_returns_new_immutable_position() -> None:
    original = position()
    transition = PositionStateMachine().transition(
        original, PositionState.ENTRY_QUEUED, reason="signal", event_time=NOW
    )
    assert original.state is PositionState.FLAT
    assert transition.position.state is PositionState.ENTRY_QUEUED


def test_invalid_transition_is_rejected() -> None:
    with pytest.raises(InvalidTransition, match="flat -> open"):
        PositionStateMachine().transition(
            position(), PositionState.OPEN, reason="skip", event_time=NOW
        )


def test_recovery_state_allows_only_safe_targets() -> None:
    recovering = position(PositionState.RECOVERY_REQUIRED)
    closed = PositionStateMachine().transition(
        recovering, PositionState.CLOSING_PERPETUAL, reason="reconcile", event_time=NOW
    )
    assert closed.to_state is PositionState.CLOSING_PERPETUAL

