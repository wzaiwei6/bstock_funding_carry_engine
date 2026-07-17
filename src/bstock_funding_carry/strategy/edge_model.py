"""Expected-net-edge and basis-risk calculations."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from bstock_funding_carry.models import (
    BasisSample,
    EdgeAttribution,
    EdgeEstimate,
    ExecutablePrice,
    FeeSchedule,
    PairMapping,
)
from bstock_funding_carry.strategy.funding_forecast import FundingForecast

TEN_THOUSAND = Decimal("10000")


@dataclass(frozen=True, slots=True)
class EdgeInputs:
    """Market and cost inputs required to calculate a candidate edge."""

    pair: PairMapping
    notional_usdt: Decimal
    forecast: FundingForecast
    fees: FeeSchedule
    spot_entry: ExecutablePrice
    perpetual_entry: ExecutablePrice
    spot_mid_price: Decimal
    perpetual_mid_price: Decimal
    exit_impact_bps: Decimal
    basis_reserve_bps: Decimal
    complete_basis_history_days: int

    def __post_init__(self) -> None:
        for value, name in (
            (self.notional_usdt, "notional_usdt"),
            (self.spot_mid_price, "spot_mid_price"),
            (self.perpetual_mid_price, "perpetual_mid_price"),
        ):
            if not value.is_finite() or value <= 0:
                raise ValueError(f"{name} must be positive and finite")
        for value, name in (
            (self.exit_impact_bps, "exit_impact_bps"),
            (self.basis_reserve_bps, "basis_reserve_bps"),
        ):
            if not value.is_finite() or value < 0:
                raise ValueError(f"{name} must be non-negative and finite")
        if self.complete_basis_history_days < 0:
            raise ValueError("complete basis history days cannot be negative")


def calculate_edge(
    inputs: EdgeInputs,
    *,
    minimum_net_edge_bps: Decimal,
    exit_slippage_floor_bps: Decimal,
    live_minimum_basis_history_days: int,
) -> EdgeEstimate:
    """Deduct every approved cost and return a rankable immutable estimate."""

    if minimum_net_edge_bps < 0 or exit_slippage_floor_bps < 0:
        raise ValueError("edge thresholds cannot be negative")
    notional = inputs.notional_usdt
    funding_income = notional * inputs.forecast.total_rate
    entry_fees = notional * (
        inputs.fees.spot_taker_rate + inputs.fees.perpetual_taker_rate
    )
    exit_fees = entry_fees
    spot_impact_bps = _buy_impact_bps(inputs.spot_entry.average_price, inputs.spot_mid_price)
    perpetual_impact_bps = _sell_impact_bps(
        inputs.perpetual_entry.average_price,
        inputs.perpetual_mid_price,
    )
    entry_impact = notional * (spot_impact_bps + perpetual_impact_bps) / TEN_THOUSAND
    exit_reserve_bps = max(exit_slippage_floor_bps, inputs.exit_impact_bps)
    exit_slippage_reserve = notional * exit_reserve_bps / TEN_THOUSAND
    basis_risk_reserve = notional * inputs.basis_reserve_bps / TEN_THOUSAND
    attribution = EdgeAttribution(
        funding_income=funding_income,
        entry_fees=entry_fees,
        exit_fees=exit_fees,
        entry_impact=entry_impact,
        exit_slippage_reserve=exit_slippage_reserve,
        basis_risk_reserve=basis_risk_reserve,
    )
    net_edge_bps = attribution.net_profit / notional * TEN_THOUSAND
    liquid = inputs.spot_entry.complete and inputs.perpetual_entry.complete
    has_history = inputs.complete_basis_history_days >= live_minimum_basis_history_days
    live_eligible = liquid and has_history and not inputs.pair.paper_only
    rejection_reasons = []
    if not liquid:
        rejection_reasons.append("insufficient executable depth")
    if not has_history:
        rejection_reasons.append("insufficient basis history for live mode")
    if inputs.pair.paper_only:
        rejection_reasons.append(inputs.pair.reason or "pair is paper-only")
    if attribution.net_profit <= 0:
        rejection_reasons.append("expected net profit is not positive")
    if net_edge_bps < minimum_net_edge_bps:
        rejection_reasons.append(
            f"net edge {net_edge_bps} bps is below required {minimum_net_edge_bps} bps"
        )
    return EdgeEstimate(
        pair=inputs.pair,
        notional_usdt=notional,
        attribution=attribution,
        net_edge_bps=net_edge_bps,
        liquid=liquid,
        live_eligible=live_eligible,
        calculated_at=inputs.forecast.generated_at,
        rejection_reasons=tuple(rejection_reasons),
    )


def is_entry_candidate(estimate: EdgeEstimate, minimum_net_edge_bps: Decimal) -> bool:
    """Return whether an estimate passes profitability and market-data gates."""

    return (
        estimate.expected_net_profit > 0
        and estimate.net_edge_bps >= minimum_net_edge_bps
        and estimate.liquid
        and not estimate.rejection_reasons
    )


def rank_candidates(estimates: tuple[EdgeEstimate, ...]) -> tuple[EdgeEstimate, ...]:
    """Rank by expected net USDT, edge bps, then combined visible depth."""

    return tuple(
        sorted(
            estimates,
            key=lambda estimate: (
                estimate.expected_net_profit,
                estimate.net_edge_bps,
                estimate.notional_usdt,
            ),
            reverse=True,
        )
    )


def adverse_basis_reserve_bps(
    samples: tuple[BasisSample, ...],
    *,
    horizon: timedelta = timedelta(hours=24),
    percentile: Decimal = Decimal("0.95"),
) -> Decimal:
    """Calculate nearest-rank tail reserve for adverse perpetual-basis widening."""

    if horizon <= timedelta(0):
        raise ValueError("basis horizon must be positive")
    if percentile <= 0 or percentile > 1:
        raise ValueError("percentile must be in (0, 1]")
    by_time = {sample.observed_at: sample.basis_bps for sample in samples}
    adverse_changes = []
    for observed_at, basis in by_time.items():
        future = by_time.get(observed_at + horizon)
        if future is None:
            continue
        adverse_changes.append(max(Decimal("0"), future - basis))
    if not adverse_changes:
        raise ValueError("basis history has no complete horizon windows")
    ordered = sorted(adverse_changes)
    rank = max(1, math.ceil(float(percentile) * len(ordered)))
    return ordered[rank - 1]


def complete_history_days(samples: tuple[BasisSample, ...]) -> int:
    """Return whole UTC days spanned by valid basis samples."""

    if len(samples) < 2:
        return 0
    ordered = sorted(sample.observed_at for sample in samples)
    return max(0, int((ordered[-1] - ordered[0]).total_seconds() // 86_400))


def _buy_impact_bps(execution_price: Decimal, reference_price: Decimal) -> Decimal:
    if execution_price <= 0:
        return TEN_THOUSAND
    return max(Decimal("0"), (execution_price / reference_price - 1) * TEN_THOUSAND)


def _sell_impact_bps(execution_price: Decimal, reference_price: Decimal) -> Decimal:
    if execution_price <= 0:
        return TEN_THOUSAND
    return max(Decimal("0"), (1 - execution_price / reference_price) * TEN_THOUSAND)

