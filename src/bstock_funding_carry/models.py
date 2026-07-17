"""Typed domain objects shared across strategy, risk, and execution layers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum

ZERO = Decimal("0")


class RunMode(StrEnum):
    """Runtime execution mode."""

    PAPER = "paper"
    LIVE = "live"


class MarketKind(StrEnum):
    """Exchange market type."""

    SPOT = "spot"
    PERPETUAL = "perpetual"


class PositionState(StrEnum):
    """Persistent lifecycle state for one paired position."""

    FLAT = "flat"
    ENTRY_QUEUED = "entry_queued"
    OPENING_SPOT = "opening_spot"
    HEDGING_PERPETUAL = "hedging_perpetual"
    OPEN = "open"
    EXIT_PENDING = "exit_pending"
    CLOSING_PERPETUAL = "closing_perpetual"
    CLOSING_SPOT = "closing_spot"
    RECOVERY_REQUIRED = "recovery_required"


class OrderState(StrEnum):
    """Normalized exchange order state."""

    INTENT = "intent"
    SUBMITTED = "submitted"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELED = "canceled"
    REJECTED = "rejected"
    UNKNOWN = "unknown"


class Side(StrEnum):
    """Order side."""

    BUY = "buy"
    SELL = "sell"


class RiskTier(StrEnum):
    """Internal account-risk action tier."""

    NORMAL = "normal"
    FREEZE = "freeze"
    REDUCE = "reduce"
    EMERGENCY = "emergency"


def _require_finite(value: Decimal, name: str) -> None:
    if not value.is_finite():
        raise ValueError(f"{name} must be finite")


def _require_non_negative(value: Decimal, name: str) -> None:
    _require_finite(value, name)
    if value < ZERO:
        raise ValueError(f"{name} must be non-negative")


def _require_positive(value: Decimal, name: str) -> None:
    _require_finite(value, name)
    if value <= ZERO:
        raise ValueError(f"{name} must be positive")


def _require_aware(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


@dataclass(frozen=True, slots=True)
class SymbolRules:
    """Normalized exchange filters for one tradable symbol."""

    symbol: str
    base: str
    quote: str
    kind: MarketKind
    price_step: Decimal
    quantity_step: Decimal
    min_quantity: Decimal
    min_notional: Decimal
    active: bool = True

    def __post_init__(self) -> None:
        if not self.symbol or not self.base or not self.quote:
            raise ValueError("symbol, base, and quote are required")
        _require_positive(self.price_step, "price_step")
        _require_positive(self.quantity_step, "quantity_step")
        _require_non_negative(self.min_quantity, "min_quantity")
        _require_non_negative(self.min_notional, "min_notional")


@dataclass(frozen=True, slots=True)
class PairMapping:
    """Validated bStock spot and equity-perpetual pair."""

    underlying: str
    spot: SymbolRules
    perpetual: SymbolRules
    paper_only: bool = False
    reason: str | None = None

    def __post_init__(self) -> None:
        if self.spot.kind is not MarketKind.SPOT:
            raise ValueError("spot rules must use MarketKind.SPOT")
        if self.perpetual.kind is not MarketKind.PERPETUAL:
            raise ValueError("perpetual rules must use MarketKind.PERPETUAL")
        if self.spot.quote != self.perpetual.quote:
            raise ValueError("paired markets must share a quote asset")
        if self.paper_only and not self.reason:
            raise ValueError("paper-only pairs require a reason")


@dataclass(frozen=True, slots=True)
class BookLevel:
    """One order-book level."""

    price: Decimal
    quantity: Decimal

    def __post_init__(self) -> None:
        _require_positive(self.price, "price")
        _require_positive(self.quantity, "quantity")


@dataclass(frozen=True, slots=True)
class OrderBook:
    """Timestamped normalized order book."""

    symbol: str
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]
    exchange_time: datetime
    received_at: datetime

    def __post_init__(self) -> None:
        if not self.symbol:
            raise ValueError("symbol is required")
        _require_aware(self.exchange_time, "exchange_time")
        _require_aware(self.received_at, "received_at")


@dataclass(frozen=True, slots=True)
class ExecutablePrice:
    """Volume-weighted execution estimate for a requested quantity."""

    average_price: Decimal
    filled_quantity: Decimal
    requested_quantity: Decimal
    quote_value: Decimal
    complete: bool

    def __post_init__(self) -> None:
        _require_non_negative(self.average_price, "average_price")
        _require_non_negative(self.filled_quantity, "filled_quantity")
        _require_positive(self.requested_quantity, "requested_quantity")
        _require_non_negative(self.quote_value, "quote_value")
        if self.filled_quantity > self.requested_quantity:
            raise ValueError("filled_quantity cannot exceed requested_quantity")


@dataclass(frozen=True, slots=True)
class FundingObservation:
    """Observed or finalized funding rate for one settlement."""

    symbol: str
    rate: Decimal
    settlement_time: datetime
    observed_at: datetime
    finalized: bool

    def __post_init__(self) -> None:
        _require_finite(self.rate, "rate")
        _require_aware(self.settlement_time, "settlement_time")
        _require_aware(self.observed_at, "observed_at")


@dataclass(frozen=True, slots=True)
class BasisSample:
    """Spot/perpetual basis observation in basis points."""

    observed_at: datetime
    basis_bps: Decimal

    def __post_init__(self) -> None:
        _require_aware(self.observed_at, "observed_at")
        _require_finite(self.basis_bps, "basis_bps")


@dataclass(frozen=True, slots=True)
class FeeSchedule:
    """Taker fees used by the cost model."""

    spot_taker_rate: Decimal
    perpetual_taker_rate: Decimal
    source: str

    def __post_init__(self) -> None:
        _require_non_negative(self.spot_taker_rate, "spot_taker_rate")
        _require_non_negative(self.perpetual_taker_rate, "perpetual_taker_rate")
        if not self.source:
            raise ValueError("fee source is required")


@dataclass(frozen=True, slots=True)
class EdgeAttribution:
    """Expected P&L components for a candidate position."""

    funding_income: Decimal
    entry_fees: Decimal
    exit_fees: Decimal
    entry_impact: Decimal
    exit_slippage_reserve: Decimal
    basis_risk_reserve: Decimal

    def __post_init__(self) -> None:
        _require_finite(self.funding_income, "funding_income")
        for name in (
            "entry_fees",
            "exit_fees",
            "entry_impact",
            "exit_slippage_reserve",
            "basis_risk_reserve",
        ):
            _require_non_negative(getattr(self, name), name)

    @property
    def total_costs(self) -> Decimal:
        return (
            self.entry_fees
            + self.exit_fees
            + self.entry_impact
            + self.exit_slippage_reserve
            + self.basis_risk_reserve
        )

    @property
    def net_profit(self) -> Decimal:
        return self.funding_income - self.total_costs


@dataclass(frozen=True, slots=True)
class EdgeEstimate:
    """Rankable expected-net-edge decision."""

    pair: PairMapping
    notional_usdt: Decimal
    attribution: EdgeAttribution
    net_edge_bps: Decimal
    liquid: bool
    live_eligible: bool
    calculated_at: datetime
    rejection_reasons: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_positive(self.notional_usdt, "notional_usdt")
        _require_finite(self.net_edge_bps, "net_edge_bps")
        _require_aware(self.calculated_at, "calculated_at")

    @property
    def expected_net_profit(self) -> Decimal:
        return self.attribution.net_profit


@dataclass(frozen=True, slots=True)
class AssetBalance:
    """Portfolio Margin asset balance."""

    asset: str
    total: Decimal
    available: Decimal
    mark_price_usdt: Decimal

    def __post_init__(self) -> None:
        if not self.asset:
            raise ValueError("asset is required")
        _require_finite(self.total, "total")
        _require_finite(self.available, "available")
        _require_non_negative(self.mark_price_usdt, "mark_price_usdt")


@dataclass(frozen=True, slots=True)
class CollateralRate:
    """Timestamped exchange collateral rate."""

    asset: str
    rate: Decimal
    observed_at: datetime

    def __post_init__(self) -> None:
        if not self.asset:
            raise ValueError("asset is required")
        _require_non_negative(self.rate, "rate")
        _require_aware(self.observed_at, "observed_at")


@dataclass(frozen=True, slots=True)
class ExchangePosition:
    """Normalized exchange position used for conflict checks."""

    symbol: str
    quantity: Decimal
    notional_usdt: Decimal
    owner_tag: str | None = None

    def __post_init__(self) -> None:
        if not self.symbol:
            raise ValueError("symbol is required")
        _require_finite(self.quantity, "quantity")
        _require_finite(self.notional_usdt, "notional_usdt")


@dataclass(frozen=True, slots=True)
class AccountSnapshot:
    """Account-wide Portfolio Margin risk snapshot."""

    uni_mmr: Decimal
    equity_usdt: Decimal
    maintenance_margin_usdt: Decimal
    available_balance_usdt: Decimal
    positions: tuple[ExchangePosition, ...]
    observed_at: datetime

    def __post_init__(self) -> None:
        _require_non_negative(self.uni_mmr, "uni_mmr")
        _require_finite(self.equity_usdt, "equity_usdt")
        _require_non_negative(self.maintenance_margin_usdt, "maintenance_margin_usdt")
        _require_finite(self.available_balance_usdt, "available_balance_usdt")
        _require_aware(self.observed_at, "observed_at")


@dataclass(frozen=True, slots=True)
class OrderIntent:
    """Durable instruction that precedes an exchange order call."""

    intent_id: str
    client_order_id: str
    symbol: str
    market: MarketKind
    side: Side
    quantity: Decimal
    limit_price: Decimal
    reduce_only: bool
    created_at: datetime

    def __post_init__(self) -> None:
        if not self.intent_id or not self.client_order_id or not self.symbol:
            raise ValueError("intent_id, client_order_id, and symbol are required")
        _require_positive(self.quantity, "quantity")
        _require_positive(self.limit_price, "limit_price")
        _require_aware(self.created_at, "created_at")


@dataclass(frozen=True, slots=True)
class Fill:
    """Normalized exchange or paper fill."""

    fill_id: str
    client_order_id: str
    symbol: str
    side: Side
    quantity: Decimal
    price: Decimal
    fee_usdt: Decimal
    filled_at: datetime

    def __post_init__(self) -> None:
        if not self.fill_id or not self.client_order_id or not self.symbol:
            raise ValueError("fill identifiers and symbol are required")
        _require_positive(self.quantity, "quantity")
        _require_positive(self.price, "price")
        _require_non_negative(self.fee_usdt, "fee_usdt")
        _require_aware(self.filled_at, "filled_at")

    @property
    def notional_usdt(self) -> Decimal:
        return self.quantity * self.price


@dataclass(frozen=True, slots=True)
class OrderResult:
    """Normalized result of one broker order attempt."""

    client_order_id: str
    exchange_order_id: str | None
    state: OrderState
    requested_quantity: Decimal
    fills: tuple[Fill, ...]
    message: str | None = None

    def __post_init__(self) -> None:
        if not self.client_order_id:
            raise ValueError("client_order_id is required")
        _require_positive(self.requested_quantity, "requested_quantity")
        if self.filled_quantity > self.requested_quantity:
            raise ValueError("fills exceed requested quantity")

    @property
    def filled_quantity(self) -> Decimal:
        return sum((fill.quantity for fill in self.fills), start=ZERO)

    @property
    def average_price(self) -> Decimal:
        if self.filled_quantity == ZERO:
            return ZERO
        value = sum((fill.notional_usdt for fill in self.fills), start=ZERO)
        return value / self.filled_quantity


@dataclass(frozen=True, slots=True)
class PairedPosition:
    """Local paired spot-long/perpetual-short position."""

    position_id: str
    pair: PairMapping
    state: PositionState
    spot_quantity: Decimal
    perpetual_quantity: Decimal
    spot_notional_usdt: Decimal
    perpetual_notional_usdt: Decimal
    opened_at: datetime | None
    updated_at: datetime
    expected_net_edge_bps: Decimal
    metadata: dict[str, str] = field(default_factory=dict, compare=False, repr=False)

    def __post_init__(self) -> None:
        if not self.position_id:
            raise ValueError("position_id is required")
        for name in (
            "spot_quantity",
            "perpetual_quantity",
            "spot_notional_usdt",
            "perpetual_notional_usdt",
        ):
            _require_non_negative(getattr(self, name), name)
        _require_finite(self.expected_net_edge_bps, "expected_net_edge_bps")
        if self.opened_at is not None:
            _require_aware(self.opened_at, "opened_at")
        _require_aware(self.updated_at, "updated_at")

    @property
    def hedge_mismatch_ratio(self) -> Decimal:
        largest = max(self.spot_notional_usdt, self.perpetual_notional_usdt)
        if largest == ZERO:
            return ZERO
        return abs(self.spot_notional_usdt - self.perpetual_notional_usdt) / largest


@dataclass(frozen=True, slots=True)
class RiskDecision:
    """Fail-closed risk outcome for a proposed action."""

    allowed: bool
    tier: RiskTier
    reasons: tuple[str, ...]
    stressed_uni_mmr: Decimal | None = None
    reduction_position_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.stressed_uni_mmr is not None:
            _require_non_negative(self.stressed_uni_mmr, "stressed_uni_mmr")
        if not self.allowed and not self.reasons:
            raise ValueError("blocked decisions require a reason")


def utc_now() -> datetime:
    """Return an aware UTC timestamp."""

    return datetime.now(UTC)

