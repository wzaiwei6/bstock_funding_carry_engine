"""Explicit paired-position state transition policy."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

from bstock_funding_carry.models import PairedPosition, PositionState


class InvalidTransition(ValueError):
    """Requested position transition violates the state machine."""


ALLOWED_TRANSITIONS: dict[PositionState, frozenset[PositionState]] = {
    PositionState.FLAT: frozenset({PositionState.ENTRY_QUEUED}),
    PositionState.ENTRY_QUEUED: frozenset(
        {PositionState.OPENING_SPOT, PositionState.FLAT, PositionState.RECOVERY_REQUIRED}
    ),
    PositionState.OPENING_SPOT: frozenset(
        {
            PositionState.HEDGING_PERPETUAL,
            PositionState.FLAT,
            PositionState.RECOVERY_REQUIRED,
        }
    ),
    PositionState.HEDGING_PERPETUAL: frozenset(
        {
            PositionState.OPEN,
            PositionState.CLOSING_PERPETUAL,
            PositionState.CLOSING_SPOT,
            PositionState.RECOVERY_REQUIRED,
        }
    ),
    PositionState.OPEN: frozenset(
        {PositionState.EXIT_PENDING, PositionState.RECOVERY_REQUIRED}
    ),
    PositionState.EXIT_PENDING: frozenset(
        {
            PositionState.OPEN,
            PositionState.CLOSING_PERPETUAL,
            PositionState.RECOVERY_REQUIRED,
        }
    ),
    PositionState.CLOSING_PERPETUAL: frozenset(
        {PositionState.CLOSING_SPOT, PositionState.RECOVERY_REQUIRED}
    ),
    PositionState.CLOSING_SPOT: frozenset(
        {PositionState.FLAT, PositionState.RECOVERY_REQUIRED}
    ),
    PositionState.RECOVERY_REQUIRED: frozenset(
        {
            PositionState.FLAT,
            PositionState.OPEN,
            PositionState.CLOSING_PERPETUAL,
            PositionState.CLOSING_SPOT,
        }
    ),
}


@dataclass(frozen=True, slots=True)
class StateTransition:
    """Auditable result of one state transition."""

    position: PairedPosition
    from_state: PositionState
    to_state: PositionState
    reason: str
    event_time: datetime


class PositionStateMachine:
    """Apply only declared transitions to one immutable position."""

    def transition(
        self,
        position: PairedPosition,
        to_state: PositionState,
        *,
        reason: str,
        event_time: datetime,
    ) -> StateTransition:
        if not reason:
            raise ValueError("transition reason is required")
        if event_time.tzinfo is None or event_time.utcoffset() is None:
            raise ValueError("transition time must be timezone-aware")
        allowed = ALLOWED_TRANSITIONS[position.state]
        if to_state not in allowed:
            raise InvalidTransition(f"cannot transition {position.state.value} -> {to_state.value}")
        updated = replace(position, state=to_state, updated_at=event_time)
        return StateTransition(
            position=updated,
            from_state=position.state,
            to_state=to_state,
            reason=reason,
            event_time=event_time,
        )

