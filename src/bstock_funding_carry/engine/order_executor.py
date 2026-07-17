"""Risk-bounded paired entry, exit, retry, and rollback execution."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import ROUND_DOWN, Decimal

from bstock_funding_carry.brokers.base import Broker, OrderOutcomeUnknown
from bstock_funding_carry.models import (
    ZERO,
    EdgeEstimate,
    MarketKind,
    OrderIntent,
    OrderResult,
    OrderState,
    PairedPosition,
    PositionState,
    Side,
    utc_now,
)
from bstock_funding_carry.storage.repositories import LedgerRepository

from .state_machine import PositionStateMachine


@dataclass(frozen=True, slots=True)
class EntryExecutionRequest:
    """Price-protected paired entry request."""

    position_id: str
    estimate: EdgeEstimate
    spot_quantity: Decimal
    spot_limit_price: Decimal
    perpetual_limit_price: Decimal
    spot_rollback_limit_price: Decimal | None = None
    perpetual_rollback_limit_price: Decimal | None = None


@dataclass(frozen=True, slots=True)
class ExitExecutionRequest:
    """Price-protected paired exit request."""

    position: PairedPosition
    perpetual_limit_price: Decimal
    spot_limit_price: Decimal


@dataclass(frozen=True, slots=True)
class ExecutionOutcome:
    """Final local state and incident notes for one execution attempt."""

    position: PairedPosition
    order_results: tuple[OrderResult, ...]
    incidents: tuple[str, ...]


class OrderExecutor:
    """Execute paired orders with persistence, one retry, and full rollback."""

    def __init__(
        self,
        broker: Broker,
        ledger: LedgerRepository,
        *,
        max_hedge_mismatch_ratio: Decimal = Decimal("0.005"),
        max_one_leg_seconds: float = 5.0,
        hedge_retry_count: int = 1,
        clock: Callable[[], datetime] = utc_now,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_hedge_mismatch_ratio < 0:
            raise ValueError("hedge mismatch ratio cannot be negative")
        if max_one_leg_seconds <= 0:
            raise ValueError("one-leg deadline must be positive")
        if hedge_retry_count not in {0, 1}:
            raise ValueError("hedge retry count must be zero or one")
        self._broker = broker
        self._ledger = ledger
        self._state_machine = PositionStateMachine()
        self._max_mismatch = max_hedge_mismatch_ratio
        self._max_one_leg_seconds = max_one_leg_seconds
        self._hedge_retry_count = hedge_retry_count
        self._clock = clock
        self._monotonic = monotonic

    def open_pair(self, request: EntryExecutionRequest) -> ExecutionOutcome:
        """Buy spot first, hedge actual fills, and flatten on incomplete hedge."""

        _require_positive(request.spot_quantity, "spot quantity")
        _require_positive(request.spot_limit_price, "spot limit price")
        _require_positive(request.perpetual_limit_price, "perpetual limit price")
        if request.spot_rollback_limit_price is not None:
            _require_positive(request.spot_rollback_limit_price, "spot rollback limit price")
        if request.perpetual_rollback_limit_price is not None:
            _require_positive(
                request.perpetual_rollback_limit_price,
                "perpetual rollback limit price",
            )
        now = self._clock()
        position = PairedPosition(
            position_id=request.position_id,
            pair=request.estimate.pair,
            state=PositionState.ENTRY_QUEUED,
            spot_quantity=ZERO,
            perpetual_quantity=ZERO,
            spot_notional_usdt=ZERO,
            perpetual_notional_usdt=ZERO,
            opened_at=None,
            updated_at=now,
            expected_net_edge_bps=request.estimate.net_edge_bps,
        )
        self._ledger.upsert_position(position)
        position = self._transition(position, PositionState.OPENING_SPOT, "entry approved")
        results: list[OrderResult] = []
        spot_result = self._submit(
            position,
            action="open-spot",
            sequence=0,
            symbol=position.pair.spot.symbol,
            market=MarketKind.SPOT,
            side=Side.BUY,
            quantity=request.spot_quantity,
            limit_price=request.spot_limit_price,
            reduce_only=False,
        )
        results.append(spot_result)
        if spot_result.state is OrderState.UNKNOWN:
            position = self._transition(
                position,
                PositionState.RECOVERY_REQUIRED,
                "spot entry outcome is unknown",
            )
            return ExecutionOutcome(position, tuple(results), ("unknown spot entry",))
        if spot_result.filled_quantity == 0:
            position = self._transition(position, PositionState.FLAT, "spot entry did not fill")
            return ExecutionOutcome(position, tuple(results), ())

        exposure_started = self._monotonic()
        spot_quantity = spot_result.filled_quantity
        spot_notional = _filled_notional(spot_result)
        position = replace(
            position,
            spot_quantity=spot_quantity,
            spot_notional_usdt=spot_notional,
            updated_at=self._clock(),
        )
        self._ledger.upsert_position(position)
        position = self._transition(
            position,
            PositionState.HEDGING_PERPETUAL,
            "spot fill requires perpetual hedge",
        )
        hedge_target = _round_down(
            spot_notional / request.perpetual_limit_price,
            position.pair.perpetual.quantity_step,
        )
        hedge_results: list[OrderResult] = []
        remaining = hedge_target
        for sequence in range(self._hedge_retry_count + 1):
            if remaining <= 0:
                break
            result = self._submit(
                position,
                action="open-perpetual",
                sequence=sequence,
                symbol=position.pair.perpetual.symbol,
                market=MarketKind.PERPETUAL,
                side=Side.SELL,
                quantity=remaining,
                limit_price=request.perpetual_limit_price,
                reduce_only=False,
            )
            hedge_results.append(result)
            results.append(result)
            if result.state is OrderState.UNKNOWN:
                position = self._transition(
                    position,
                    PositionState.RECOVERY_REQUIRED,
                    "perpetual hedge outcome is unknown",
                )
                return ExecutionOutcome(position, tuple(results), ("unknown hedge outcome",))
            remaining -= result.filled_quantity

        perpetual_quantity = sum(
            (result.filled_quantity for result in hedge_results), start=ZERO
        )
        perpetual_notional = sum(
            (_filled_notional(result) for result in hedge_results), start=ZERO
        )
        position = replace(
            position,
            perpetual_quantity=perpetual_quantity,
            perpetual_notional_usdt=perpetual_notional,
            updated_at=self._clock(),
        )
        self._ledger.upsert_position(position)
        elapsed = self._monotonic() - exposure_started
        mismatch = position.hedge_mismatch_ratio
        incomplete = remaining > position.pair.perpetual.quantity_step
        if incomplete or mismatch > self._max_mismatch or elapsed > self._max_one_leg_seconds:
            incidents = []
            if incomplete:
                incidents.append("perpetual hedge incomplete")
            if mismatch > self._max_mismatch:
                incidents.append(f"hedge mismatch {mismatch} exceeds {self._max_mismatch}")
            if elapsed > self._max_one_leg_seconds:
                incidents.append(
                    f"one-sided exposure {elapsed:.3f}s exceeds {self._max_one_leg_seconds:.3f}s"
                )
            rollback_position, rollback_results, rollback_incidents = self._rollback_entry(
                position,
                spot_limit_price=(
                    request.spot_rollback_limit_price or request.spot_limit_price
                ),
                perpetual_limit_price=(
                    request.perpetual_rollback_limit_price or request.perpetual_limit_price
                ),
            )
            results.extend(rollback_results)
            incidents.extend(rollback_incidents)
            return ExecutionOutcome(rollback_position, tuple(results), tuple(incidents))

        position = replace(position, opened_at=self._clock())
        position = self._transition(position, PositionState.OPEN, "paired hedge completed")
        return ExecutionOutcome(position, tuple(results), ())

    def close_pair(self, request: ExitExecutionRequest) -> ExecutionOutcome:
        """Close perpetual first, then sell spot; unknown outcomes require recovery."""

        position = request.position
        results: list[OrderResult] = []
        if position.state is PositionState.OPEN:
            position = self._transition(position, PositionState.EXIT_PENDING, "exit confirmed")
        position = self._transition(
            position,
            PositionState.CLOSING_PERPETUAL,
            "remove derivative exposure first",
        )
        perpetual = self._submit(
            position,
            action="close-perpetual",
            sequence=0,
            symbol=position.pair.perpetual.symbol,
            market=MarketKind.PERPETUAL,
            side=Side.BUY,
            quantity=position.perpetual_quantity,
            limit_price=request.perpetual_limit_price,
            reduce_only=True,
        )
        results.append(perpetual)
        if (
            perpetual.state is OrderState.UNKNOWN
            or perpetual.filled_quantity < position.perpetual_quantity
        ):
            position = self._transition(
                position,
                PositionState.RECOVERY_REQUIRED,
                "perpetual close is incomplete or unknown",
            )
            return ExecutionOutcome(position, tuple(results), ("perpetual close incomplete",))
        position = replace(
            position,
            perpetual_quantity=ZERO,
            perpetual_notional_usdt=ZERO,
            updated_at=self._clock(),
        )
        self._ledger.upsert_position(position)
        position = self._transition(position, PositionState.CLOSING_SPOT, "perpetual closed")
        spot = self._submit(
            position,
            action="close-spot",
            sequence=0,
            symbol=position.pair.spot.symbol,
            market=MarketKind.SPOT,
            side=Side.SELL,
            quantity=position.spot_quantity,
            limit_price=request.spot_limit_price,
            reduce_only=False,
        )
        results.append(spot)
        if spot.state is OrderState.UNKNOWN or spot.filled_quantity < position.spot_quantity:
            position = self._transition(
                position,
                PositionState.RECOVERY_REQUIRED,
                "spot close is incomplete or unknown",
            )
            return ExecutionOutcome(position, tuple(results), ("spot close incomplete",))
        position = replace(
            position,
            spot_quantity=ZERO,
            spot_notional_usdt=ZERO,
            updated_at=self._clock(),
        )
        self._ledger.upsert_position(position)
        position = self._transition(position, PositionState.FLAT, "paired position closed")
        return ExecutionOutcome(position, tuple(results), ())

    def _rollback_entry(
        self,
        position: PairedPosition,
        *,
        spot_limit_price: Decimal,
        perpetual_limit_price: Decimal,
    ) -> tuple[PairedPosition, tuple[OrderResult, ...], tuple[str, ...]]:
        results: list[OrderResult] = []
        incidents: list[str] = []
        if position.perpetual_quantity > 0:
            position = self._transition(
                position,
                PositionState.CLOSING_PERPETUAL,
                "rollback partial hedge",
            )
            result = self._submit(
                position,
                action="rollback-perpetual",
                sequence=0,
                symbol=position.pair.perpetual.symbol,
                market=MarketKind.PERPETUAL,
                side=Side.BUY,
                quantity=position.perpetual_quantity,
                limit_price=perpetual_limit_price,
                reduce_only=True,
            )
            results.append(result)
            if (
                result.state is OrderState.UNKNOWN
                or result.filled_quantity < position.perpetual_quantity
            ):
                incidents.append("perpetual rollback incomplete")
                position = self._transition(
                    position,
                    PositionState.RECOVERY_REQUIRED,
                    "perpetual rollback incomplete or unknown",
                )
                return position, tuple(results), tuple(incidents)
            position = replace(
                position,
                perpetual_quantity=ZERO,
                perpetual_notional_usdt=ZERO,
                updated_at=self._clock(),
            )
            self._ledger.upsert_position(position)
            position = self._transition(position, PositionState.CLOSING_SPOT, "hedge rolled back")
        else:
            position = self._transition(
                position,
                PositionState.CLOSING_SPOT,
                "rollback unhedged spot",
            )
        spot = self._submit(
            position,
            action="rollback-spot",
            sequence=0,
            symbol=position.pair.spot.symbol,
            market=MarketKind.SPOT,
            side=Side.SELL,
            quantity=position.spot_quantity,
            limit_price=spot_limit_price,
            reduce_only=False,
        )
        results.append(spot)
        if spot.state is OrderState.UNKNOWN or spot.filled_quantity < position.spot_quantity:
            incidents.append("spot rollback incomplete")
            position = self._transition(
                position,
                PositionState.RECOVERY_REQUIRED,
                "spot rollback incomplete or unknown",
            )
            return position, tuple(results), tuple(incidents)
        position = replace(
            position,
            spot_quantity=ZERO,
            spot_notional_usdt=ZERO,
            updated_at=self._clock(),
        )
        self._ledger.upsert_position(position)
        position = self._transition(position, PositionState.FLAT, "entry fully rolled back")
        return position, tuple(results), tuple(incidents)

    def _submit(
        self,
        position: PairedPosition,
        *,
        action: str,
        sequence: int,
        symbol: str,
        market: MarketKind,
        side: Side,
        quantity: Decimal,
        limit_price: Decimal,
        reduce_only: bool,
    ) -> OrderResult:
        client_order_id = deterministic_client_order_id(position.position_id, action, sequence)
        intent = OrderIntent(
            intent_id=f"intent-{client_order_id}",
            client_order_id=client_order_id,
            symbol=symbol,
            market=market,
            side=side,
            quantity=quantity,
            limit_price=limit_price,
            reduce_only=reduce_only,
            created_at=self._clock(),
        )
        self._ledger.save_order_intent(intent, position.position_id)
        try:
            result = self._broker.submit_ioc(intent)
        except OrderOutcomeUnknown as exc:
            result = OrderResult(
                client_order_id=client_order_id,
                exchange_order_id=None,
                state=OrderState.UNKNOWN,
                requested_quantity=quantity,
                fills=(),
                message=str(exc),
            )
        event_key = _event_key(result)
        self._ledger.record_order_result(event_key, result, self._clock())
        return result

    def _transition(
        self,
        position: PairedPosition,
        to_state: PositionState,
        reason: str,
    ) -> PairedPosition:
        transition = self._state_machine.transition(
            position,
            to_state,
            reason=reason,
            event_time=self._clock(),
        )
        self._ledger.record_transition(
            position.position_id,
            position.pair.perpetual.symbol,
            transition.from_state,
            transition.to_state,
            transition.reason,
            transition.event_time,
        )
        self._ledger.upsert_position(transition.position)
        return transition.position


def deterministic_client_order_id(position_id: str, action: str, sequence: int) -> str:
    """Return a stable Binance-safe client order ID under 36 characters."""

    payload = f"{position_id}:{action}:{sequence}".encode()
    digest = hashlib.sha256(payload).hexdigest()[:20]
    prefix = action.replace("perpetual", "perp").replace("rollback", "rb")[:8]
    return f"bc-{prefix}-{digest}"


def _event_key(result: OrderResult) -> str:
    payload = (
        f"{result.client_order_id}:{result.state.value}:"
        f"{result.exchange_order_id}:{result.filled_quantity}"
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _filled_notional(result: OrderResult) -> Decimal:
    return sum((fill.notional_usdt for fill in result.fills), start=ZERO)


def _round_down(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        raise ValueError("quantity step must be positive")
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def _require_positive(value: Decimal, name: str) -> None:
    if not value.is_finite() or value <= 0:
        raise ValueError(f"{name} must be positive and finite")
