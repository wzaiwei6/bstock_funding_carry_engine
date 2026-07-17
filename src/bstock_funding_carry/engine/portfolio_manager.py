"""Global Top 3, budget, and canary allocation policy."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from bstock_funding_carry.config import LiveConfig, StrategyConfig
from bstock_funding_carry.models import EdgeEstimate, PairedPosition, RunMode
from bstock_funding_carry.strategy.edge_model import is_entry_candidate, rank_candidates


@dataclass(frozen=True, slots=True)
class PositionAllocation:
    """Approved fixed-notional entry allocation."""

    estimate: EdgeEstimate
    notional_usdt: Decimal


class PortfolioManager:
    """Coordinate new entries without rotating healthy existing positions."""

    def __init__(self, strategy: StrategyConfig, live: LiveConfig) -> None:
        self.strategy = strategy
        self.live = live

    def select_entries(
        self,
        estimates: tuple[EdgeEstimate, ...],
        existing_positions: tuple[PairedPosition, ...],
        *,
        mode: RunMode,
        canary_promoted: bool,
    ) -> tuple[PositionAllocation, ...]:
        """Select highest-net-profit candidates that fit fixed slots and budget."""

        if mode is RunMode.LIVE and not self.live.enabled:
            return ()
        max_positions = self.strategy.max_positions
        max_notional = self.strategy.max_notional_per_leg_usdt
        budget = self.strategy.capital_budget_usdt
        if mode is RunMode.LIVE:
            budget = min(budget, self.live.capital_budget_usdt)
            if not canary_promoted:
                max_positions = self.live.canary_max_positions
                max_notional = self.live.canary_notional_per_leg_usdt
        used_budget = sum(
            (position.spot_notional_usdt for position in existing_positions),
            start=Decimal("0"),
        )
        remaining_budget = max(Decimal("0"), budget - used_budget)
        remaining_slots = max(0, max_positions - len(existing_positions))
        if remaining_slots == 0 or remaining_budget <= 0:
            return ()
        existing_underlyings = {position.pair.underlying for position in existing_positions}
        allocations: list[PositionAllocation] = []
        for estimate in rank_candidates(estimates):
            if len(allocations) >= remaining_slots:
                break
            if estimate.pair.underlying in existing_underlyings:
                continue
            if not is_entry_candidate(estimate, self.strategy.min_net_edge_bps):
                continue
            if mode is RunMode.LIVE and not estimate.live_eligible:
                continue
            notional = estimate.notional_usdt
            if notional > max_notional or notional > remaining_budget:
                continue
            allocations.append(PositionAllocation(estimate=estimate, notional_usdt=notional))
            existing_underlyings.add(estimate.pair.underlying)
            remaining_budget -= notional
        return tuple(allocations)

    @staticmethod
    def reduction_order(positions: tuple[PairedPosition, ...]) -> tuple[PairedPosition, ...]:
        """Reduce lowest expected-edge owned positions first."""

        return tuple(sorted(positions, key=lambda position: position.expected_net_edge_bps))
