"""Market scanning, exit confirmation, and side-effect orchestration."""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_DOWN, Decimal
from typing import Protocol

from bstock_funding_carry.binance.market_data import (
    BinanceMarketData,
    executable_price,
    is_fresh,
)
from bstock_funding_carry.engine.order_executor import (
    EntryExecutionRequest,
    ExecutionOutcome,
    ExitExecutionRequest,
    OrderExecutor,
)
from bstock_funding_carry.engine.portfolio_manager import (
    PortfolioManager,
    PositionAllocation,
)
from bstock_funding_carry.models import (
    ZERO,
    EdgeEstimate,
    FeeSchedule,
    FundingObservation,
    MarketKind,
    PairedPosition,
    PositionState,
    RiskDecision,
    RiskTier,
    RunMode,
    Side,
    utc_now,
)
from bstock_funding_carry.risk.manager import RiskManager
from bstock_funding_carry.storage.repositories import LedgerRepository
from bstock_funding_carry.strategy.edge_model import (
    TEN_THOUSAND,
    EdgeInputs,
    adverse_basis_reserve_bps,
    calculate_edge,
    complete_history_days,
)
from bstock_funding_carry.strategy.funding_forecast import forecast_funding
from bstock_funding_carry.strategy.universe import (
    apply_history_eligibility,
    discover_pairs,
)


@dataclass(frozen=True, slots=True)
class ScannedCandidate:
    """One cost-complete estimate plus protected execution prices."""

    estimate: EdgeEstimate
    spot_quantity: Decimal
    spot_limit_price: Decimal
    perpetual_limit_price: Decimal
    spot_exit_limit_price: Decimal
    perpetual_exit_limit_price: Decimal
    nearest_funding_rate: Decimal
    finalized_funding: tuple[FundingObservation, ...] = ()


@dataclass(frozen=True, slots=True)
class CandidateScan:
    """One complete public-data scan with explicit health evidence."""

    candidates: tuple[ScannedCandidate, ...]
    discovered_pairs: int
    healthy: bool
    warnings: tuple[str, ...]
    generated_at: datetime


@dataclass(frozen=True, slots=True)
class RuntimeHealth:
    """Non-market health required for new entries."""

    account_healthy: bool = True
    user_stream_healthy: bool = True
    reasons: tuple[str, ...] = ()

    @property
    def healthy(self) -> bool:
        return self.account_healthy and self.user_stream_healthy and not self.reasons


@dataclass(frozen=True, slots=True)
class ExitSignal:
    """Two-confirmation profitability or negative-funding exit."""

    position_id: str
    reason: str
    priority: bool


@dataclass(frozen=True, slots=True)
class CycleResult:
    """Observable result of one orchestration cycle."""

    scan: CandidateScan
    allocations: tuple[PositionAllocation, ...]
    exits: tuple[ExitSignal, ...]
    entries_frozen: bool
    reasons: tuple[str, ...]


class CandidateScanner(Protocol):
    """One credential-free candidate scan."""

    def scan(self) -> CandidateScan: ...


class EntryHandler(Protocol):
    """Side-effect boundary for an approved entry allocation."""

    def __call__(
        self,
        allocation: PositionAllocation,
        candidate: ScannedCandidate,
    ) -> ExecutionOutcome | None: ...


class ExitHandler(Protocol):
    """Side-effect boundary for an approved position exit."""

    def __call__(
        self,
        position: PairedPosition,
        candidate: ScannedCandidate | None,
        signal: ExitSignal,
    ) -> ExecutionOutcome | None: ...


class LivePreflightClient(Protocol):
    """Signed reads required immediately before a live entry."""

    def account_snapshot(self) -> object: ...

    def collateral_rate(self, asset: str) -> object: ...

    def set_and_verify_um_leverage(self, symbol: str, leverage: int = 2) -> None: ...


class BinanceCandidateScanner:
    """Build conservative edge estimates from live public Binance data."""

    def __init__(
        self,
        market_data: BinanceMarketData,
        *,
        target_notional_usdt: Decimal,
        fees: FeeSchedule,
        minimum_net_edge_bps: Decimal,
        exit_slippage_floor_bps: Decimal,
        live_minimum_basis_history_days: int,
        basis_history_days: int,
        funding_history_size: int,
        funding_half_life_settlements: Decimal,
        maximum_data_age: timedelta,
        maximum_slippage_bps: Decimal,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._market_data = market_data
        self._notional = target_notional_usdt
        self._fees = fees
        self._minimum_edge = minimum_net_edge_bps
        self._exit_floor = exit_slippage_floor_bps
        self._live_history_days = live_minimum_basis_history_days
        self._basis_days = basis_history_days
        self._funding_history_size = funding_history_size
        self._funding_half_life = funding_half_life_settlements
        self._maximum_data_age = maximum_data_age
        self._maximum_slippage_bps = maximum_slippage_bps
        self._clock = clock

    def scan(self) -> CandidateScan:
        now = self._clock()
        try:
            pairs = discover_pairs(
                self._market_data.symbol_rules(MarketKind.SPOT),
                self._market_data.symbol_rules(MarketKind.PERPETUAL),
            )
        except Exception as exc:
            return CandidateScan(
                candidates=(),
                discovered_pairs=0,
                healthy=False,
                warnings=(f"universe discovery failed: {type(exc).__name__}",),
                generated_at=now,
            )
        candidates: list[ScannedCandidate] = []
        warnings: list[str] = []
        for pair in pairs:
            try:
                candidates.append(self._candidate(pair))
            except Exception as exc:
                warnings.append(f"{pair.underlying}: {_public_rejection_reason(exc)}")
        return CandidateScan(
            candidates=tuple(candidates),
            discovered_pairs=len(pairs),
            healthy=True,
            warnings=tuple(warnings),
            generated_at=now,
        )

    def _candidate(self, pair: object) -> ScannedCandidate:
        from bstock_funding_carry.models import PairMapping

        if not isinstance(pair, PairMapping):
            raise TypeError("discovered pair is invalid")
        spot_book = self._market_data.order_book(MarketKind.SPOT, pair.spot.symbol)
        perpetual_book = self._market_data.order_book(
            MarketKind.PERPETUAL,
            pair.perpetual.symbol,
        )
        evaluation_time = self._clock()
        if not is_fresh(spot_book, evaluation_time, self._maximum_data_age) or not is_fresh(
            perpetual_book,
            evaluation_time,
            self._maximum_data_age,
        ):
            raise ValueError("stale order book")
        spot_mid = (spot_book.bids[0].price + spot_book.asks[0].price) / Decimal("2")
        perpetual_mid = (
            perpetual_book.bids[0].price + perpetual_book.asks[0].price
        ) / Decimal("2")
        price_ratio = spot_mid / perpetual_mid
        if price_ratio < Decimal("0.50") or price_ratio > Decimal("2.00"):
            raise ValueError("spot/perpetual price parity does not identify a bStock pair")
        spot_quantity = _round_down(
            self._notional
            / (
                spot_mid
                * (Decimal("1") + self._maximum_slippage_bps / TEN_THOUSAND)
            ),
            pair.spot.quantity_step,
        )
        perpetual_quantity = _round_down(
            self._notional / perpetual_mid,
            pair.perpetual.quantity_step,
        )
        if (
            spot_quantity < pair.spot.min_quantity
            or perpetual_quantity < pair.perpetual.min_quantity
        ):
            raise ValueError("quantity is below exchange minimum")
        spot_entry = executable_price(spot_book, Side.BUY, spot_quantity)
        perpetual_entry = executable_price(perpetual_book, Side.SELL, perpetual_quantity)
        spot_exit = executable_price(spot_book, Side.SELL, spot_quantity)
        perpetual_exit = executable_price(perpetual_book, Side.BUY, perpetual_quantity)
        if not spot_entry.complete or not perpetual_entry.complete:
            raise ValueError("insufficient entry depth")
        spot_limit = _round_up(
            spot_entry.average_price
            * (Decimal("1") + self._maximum_slippage_bps / TEN_THOUSAND),
            pair.spot.price_step,
        )
        if spot_quantity * spot_limit > self._notional:
            spot_quantity = _round_down(self._notional / spot_limit, pair.spot.quantity_step)
            spot_entry = executable_price(spot_book, Side.BUY, spot_quantity)
            spot_exit = executable_price(spot_book, Side.SELL, spot_quantity)
            spot_limit = _round_up(
                spot_entry.average_price
                * (Decimal("1") + self._maximum_slippage_bps / TEN_THOUSAND),
                pair.spot.price_step,
            )
        current = self._market_data.current_funding(pair.perpetual.symbol)
        history = self._market_data.funding_history(
            pair.perpetual.symbol,
            limit=self._funding_history_size,
        )
        forecast = forecast_funding(
            current,
            history,
            now=evaluation_time,
            history_size=self._funding_history_size,
            half_life_settlements=self._funding_half_life,
        )
        basis = self._market_data.basis_history(
            pair.spot.symbol,
            pair.perpetual.symbol,
            since=evaluation_time - timedelta(days=self._basis_days),
        )
        history_days = complete_history_days(basis)
        eligible_pair = apply_history_eligibility(
            pair,
            complete_history_days=history_days,
            required_live_days=self._live_history_days,
        )
        exit_impact_bps = _sell_impact(spot_exit.average_price, spot_mid) + _buy_impact(
            perpetual_exit.average_price,
            perpetual_mid,
        )
        estimate = calculate_edge(
            EdgeInputs(
                pair=eligible_pair,
                notional_usdt=self._notional,
                forecast=forecast,
                fees=self._fees,
                spot_entry=spot_entry,
                perpetual_entry=perpetual_entry,
                spot_mid_price=spot_mid,
                perpetual_mid_price=perpetual_mid,
                exit_impact_bps=exit_impact_bps,
                basis_reserve_bps=adverse_basis_reserve_bps(basis),
                complete_basis_history_days=history_days,
            ),
            minimum_net_edge_bps=self._minimum_edge,
            exit_slippage_floor_bps=self._exit_floor,
            live_minimum_basis_history_days=self._live_history_days,
        )
        nearest_rate = forecast.settlements[0].rate if forecast.settlements else current.rate
        return ScannedCandidate(
            estimate=estimate,
            spot_quantity=spot_quantity,
            spot_limit_price=spot_limit,
            perpetual_limit_price=_round_down(
                perpetual_entry.average_price
                * (Decimal("1") - self._maximum_slippage_bps / TEN_THOUSAND),
                pair.perpetual.price_step,
            ),
            spot_exit_limit_price=_round_down(
                spot_exit.average_price
                * (Decimal("1") - self._maximum_slippage_bps / TEN_THOUSAND),
                pair.spot.price_step,
            ),
            perpetual_exit_limit_price=_round_up(
                perpetual_exit.average_price
                * (Decimal("1") + self._maximum_slippage_bps / TEN_THOUSAND),
                pair.perpetual.price_step,
            ),
            nearest_funding_rate=nearest_rate,
            finalized_funding=history,
        )


class ExitConfirmationTracker:
    """Require two consecutive healthy checks before a profitability exit."""

    def __init__(self) -> None:
        self._non_positive: dict[str, int] = {}
        self._negative_funding: dict[str, int] = {}

    def observe(
        self,
        position_id: str,
        *,
        expected_net_profit: Decimal,
        nearest_funding_rate: Decimal,
        healthy: bool,
    ) -> ExitSignal | None:
        if not healthy:
            self.reset(position_id)
            return None
        self._non_positive[position_id] = (
            self._non_positive.get(position_id, 0) + 1
            if expected_net_profit <= ZERO
            else 0
        )
        self._negative_funding[position_id] = (
            self._negative_funding.get(position_id, 0) + 1
            if nearest_funding_rate < ZERO
            else 0
        )
        if self._negative_funding[position_id] >= 2:
            self.reset(position_id)
            return ExitSignal(
                position_id,
                "nearest funding forecast is negative on two healthy checks",
                True,
            )
        if self._non_positive[position_id] >= 2:
            self.reset(position_id)
            return ExitSignal(
                position_id,
                "expected next-24-hour net profit is non-positive on two healthy checks",
                False,
            )
        return None

    def reset(self, position_id: str) -> None:
        self._non_positive.pop(position_id, None)
        self._negative_funding.pop(position_id, None)


class StrategyRunner:
    """Coordinate scan, global risk, Top 3 entries, and confirmed exits."""

    def __init__(
        self,
        scanner: CandidateScanner,
        portfolio: PortfolioManager,
        ledger: LedgerRepository,
        *,
        mode: RunMode,
        risk_provider: Callable[[tuple[PairedPosition, ...]], RiskDecision],
        runtime_health_provider: Callable[[], RuntimeHealth] = RuntimeHealth,
        entry_handler: EntryHandler | None = None,
        exit_handler: ExitHandler | None = None,
        canary_promoted: bool = False,
    ) -> None:
        self._scanner = scanner
        self._portfolio = portfolio
        self._ledger = ledger
        self._mode = mode
        self._risk_provider = risk_provider
        self._runtime_health_provider = runtime_health_provider
        self._entry_handler = entry_handler
        self._exit_handler = exit_handler
        self._canary_promoted = canary_promoted
        self._exit_tracker = ExitConfirmationTracker()

    def run_cycle(self, positions: tuple[PairedPosition, ...]) -> CycleResult:
        scan = self._scanner.scan()
        runtime_health = self._runtime_health_provider()
        try:
            risk = self._risk_provider(positions)
        except Exception as exc:
            risk = RiskDecision(
                allowed=False,
                tier=RiskTier.FREEZE,
                reasons=(f"account risk read failed: {type(exc).__name__}",),
            )
        heartbeat_reasons = tuple(scan.warnings) + runtime_health.reasons + risk.reasons
        self._ledger.record_heartbeat(
            f"heartbeat-{uuid.uuid4().hex}",
            self._mode,
            scan.healthy and runtime_health.healthy,
            heartbeat_reasons,
            scan.generated_at,
        )
        reasons = list(scan.warnings) + list(runtime_health.reasons) + list(risk.reasons)
        plan_by_underlying = {
            candidate.estimate.pair.underlying: candidate for candidate in scan.candidates
        }
        exits: list[ExitSignal] = []
        reduction_ids = set(risk.reduction_position_ids)
        for position in positions:
            candidate = plan_by_underlying.get(position.pair.underlying)
            if candidate is not None:
                self._record_finalized_funding(position, candidate)
            signal: ExitSignal | None = None
            if position.position_id in reduction_ids:
                signal = ExitSignal(
                    position.position_id,
                    f"risk tier {risk.tier.value} requires strategy-owned reduction",
                    True,
                )
            elif candidate is not None:
                signal = self._exit_tracker.observe(
                    position.position_id,
                    expected_net_profit=candidate.estimate.expected_net_profit,
                    nearest_funding_rate=candidate.nearest_funding_rate,
                    healthy=scan.healthy and runtime_health.account_healthy,
                )
            else:
                self._exit_tracker.reset(position.position_id)
            if signal is not None:
                exits.append(signal)
                if self._exit_handler is not None:
                    self._exit_handler(position, candidate, signal)
        entries_healthy = scan.healthy and runtime_health.healthy and risk.allowed
        allocations: tuple[PositionAllocation, ...] = ()
        if entries_healthy:
            allocations = self._portfolio.select_entries(
                tuple(candidate.estimate for candidate in scan.candidates),
                positions,
                mode=self._mode,
                canary_promoted=self._canary_promoted,
            )
            selected_underlyings = {
                allocation.estimate.pair.underlying for allocation in allocations
            }
            for candidate in scan.candidates:
                self._ledger.record_decision(
                    f"decision-{uuid.uuid4().hex}",
                    candidate.estimate,
                    (
                        "selected"
                        if candidate.estimate.pair.underlying in selected_underlyings
                        else "rejected"
                    ),
                )
            for allocation in allocations:
                candidate = plan_by_underlying[allocation.estimate.pair.underlying]
                if self._entry_handler is not None:
                    self._entry_handler(allocation, candidate)
        else:
            reasons.append("new entries are frozen until market/account/stream health recovers")
        return CycleResult(
            scan=scan,
            allocations=allocations,
            exits=tuple(exits),
            entries_frozen=not entries_healthy,
            reasons=tuple(dict.fromkeys(reasons)),
        )

    def _record_finalized_funding(
        self,
        position: PairedPosition,
        candidate: ScannedCandidate,
    ) -> None:
        if position.opened_at is None or position.perpetual_notional_usdt <= ZERO:
            return
        for observation in candidate.finalized_funding:
            if (
                not observation.finalized
                or observation.settlement_time <= position.opened_at
                or observation.settlement_time > candidate.estimate.calculated_at
            ):
                continue
            settlement_key = int(observation.settlement_time.timestamp() * 1000)
            self._ledger.record_funding(
                f"funding-{position.position_id}-{settlement_key}",
                position.position_id,
                observation.symbol,
                observation.rate,
                position.perpetual_notional_usdt * observation.rate,
                observation.settlement_time,
                self._mode,
            )


class PaperExecutionCoordinator:
    """Connect runner decisions to the shared paper/live execution state machine."""

    def __init__(self, executor: OrderExecutor) -> None:
        self._executor = executor
        self.positions: dict[str, PairedPosition] = {}

    def open(
        self,
        allocation: PositionAllocation,
        candidate: ScannedCandidate,
    ) -> ExecutionOutcome:
        position_id = f"paper-{candidate.estimate.pair.underlying}-{uuid.uuid4().hex[:16]}"
        outcome = self._executor.open_pair(
            EntryExecutionRequest(
                position_id=position_id,
                estimate=allocation.estimate,
                spot_quantity=candidate.spot_quantity,
                spot_limit_price=candidate.spot_limit_price,
                perpetual_limit_price=candidate.perpetual_limit_price,
                spot_rollback_limit_price=candidate.spot_exit_limit_price,
                perpetual_rollback_limit_price=candidate.perpetual_exit_limit_price,
            )
        )
        if outcome.position.state is not PositionState.FLAT:
            self.positions[position_id] = outcome.position
        return outcome

    def close(
        self,
        position: PairedPosition,
        candidate: ScannedCandidate | None,
        signal: ExitSignal,
    ) -> ExecutionOutcome | None:
        del signal
        if candidate is None:
            return None
        outcome = self._executor.close_pair(
            ExitExecutionRequest(
                position=position,
                perpetual_limit_price=candidate.perpetual_exit_limit_price,
                spot_limit_price=candidate.spot_exit_limit_price,
            )
        )
        if outcome.position.state is PositionState.FLAT:
            self.positions.pop(position.position_id, None)
        else:
            self.positions[position.position_id] = outcome.position
        return outcome


class LiveExecutionCoordinator:
    """Run account/collateral/leverage preflight before the shared executor."""

    def __init__(
        self,
        executor: OrderExecutor,
        client: LivePreflightClient,
        risk_manager: RiskManager,
        *,
        maximum_snapshot_age: timedelta,
        leverage: int = 2,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._executor = executor
        self._client = client
        self._risk_manager = risk_manager
        self._maximum_age = maximum_snapshot_age
        self._leverage = leverage
        self._clock = clock
        self.positions: dict[str, PairedPosition] = {}

    def open(
        self,
        allocation: PositionAllocation,
        candidate: ScannedCandidate,
    ) -> ExecutionOutcome:
        from bstock_funding_carry.models import AccountSnapshot, CollateralRate

        snapshot = self._client.account_snapshot()
        rate = self._client.collateral_rate(candidate.estimate.pair.spot.base)
        if not isinstance(snapshot, AccountSnapshot):
            raise TypeError("signed account snapshot is invalid")
        collateral_verified = (
            isinstance(rate, CollateralRate)
            and rate.rate > ZERO
            and timedelta(0) <= self._clock() - rate.observed_at <= self._maximum_age
        )
        attribution = candidate.estimate.attribution
        owned_symbols = {
            symbol
            for position in self.positions.values()
            for symbol in (position.pair.spot.symbol, position.pair.perpetual.symbol)
        }
        decision = self._risk_manager.entry_decision(
            snapshot,
            candidate.estimate.pair,
            candidate_notional_usdt=allocation.notional_usdt,
            adverse_basis_loss_usdt=attribution.basis_risk_reserve,
            reserved_costs_usdt=attribution.total_costs,
            collateral_verified=collateral_verified,
            owned_symbols=owned_symbols,
            now=self._clock(),
            maximum_snapshot_age=self._maximum_age,
        )
        if not decision.allowed:
            raise PermissionError(f"live entry risk blocked: {'; '.join(decision.reasons)}")
        self._client.set_and_verify_um_leverage(
            candidate.estimate.pair.perpetual.symbol,
            self._leverage,
        )
        position_id = f"live-{candidate.estimate.pair.underlying}-{uuid.uuid4().hex[:16]}"
        outcome = self._executor.open_pair(
            EntryExecutionRequest(
                position_id=position_id,
                estimate=allocation.estimate,
                spot_quantity=candidate.spot_quantity,
                spot_limit_price=candidate.spot_limit_price,
                perpetual_limit_price=candidate.perpetual_limit_price,
                spot_rollback_limit_price=candidate.spot_exit_limit_price,
                perpetual_rollback_limit_price=candidate.perpetual_exit_limit_price,
            )
        )
        if outcome.position.state is not PositionState.FLAT:
            self.positions[position_id] = outcome.position
        return outcome

    def close(
        self,
        position: PairedPosition,
        candidate: ScannedCandidate | None,
        signal: ExitSignal,
    ) -> ExecutionOutcome | None:
        del signal
        if candidate is None:
            return None
        outcome = self._executor.close_pair(
            ExitExecutionRequest(
                position=position,
                perpetual_limit_price=candidate.perpetual_exit_limit_price,
                spot_limit_price=candidate.spot_exit_limit_price,
            )
        )
        if outcome.position.state is PositionState.FLAT:
            self.positions.pop(position.position_id, None)
        else:
            self.positions[position.position_id] = outcome.position
        return outcome

def normal_paper_risk(_: tuple[PairedPosition, ...]) -> RiskDecision:
    """Return a stable paper account tier; forced risk tests cover real thresholds."""

    return RiskDecision(allowed=True, tier=RiskTier.NORMAL, reasons=())


def run_forever(
    cycle: Callable[[], CycleResult],
    *,
    interval_seconds: int,
    sleeper: Callable[[float], None] = time.sleep,
) -> None:
    """Run cycles on the validated schedule until interrupted by the operator."""

    while True:
        started = time.monotonic()
        cycle()
        elapsed = time.monotonic() - started
        sleeper(max(0.0, interval_seconds - elapsed))


def _round_down(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def _round_up(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).to_integral_value(rounding=ROUND_CEILING) * step


def _sell_impact(execution: Decimal, reference: Decimal) -> Decimal:
    return max(ZERO, (Decimal("1") - execution / reference) * TEN_THOUSAND)


def _buy_impact(execution: Decimal, reference: Decimal) -> Decimal:
    return max(ZERO, (execution / reference - Decimal("1")) * TEN_THOUSAND)


def _public_rejection_reason(error: Exception) -> str:
    if isinstance(error, ValueError) and str(error):
        return str(error)[:240]
    return f"public scan failed ({type(error).__name__})"
