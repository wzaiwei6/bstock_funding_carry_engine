"""Account-wide Portfolio Margin risk policy."""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from bstock_funding_carry.config import RiskConfig
from bstock_funding_carry.models import (
    ZERO,
    AccountSnapshot,
    PairedPosition,
    PairMapping,
    RiskDecision,
    RiskTier,
)

EMERGENCY_EVENTS = {"MARGIN_CALL", "REDUCE_ONLY", "FORCE_LIQUIDATION"}


class RiskManager:
    """Make deterministic freeze, reduction, and entry decisions."""

    def __init__(self, config: RiskConfig) -> None:
        self.config = config

    def account_decision(
        self,
        snapshot: AccountSnapshot,
        owned_positions: Collection[PairedPosition],
        *,
        risk_events: Collection[str] = (),
    ) -> RiskDecision:
        """Classify current account risk without touching foreign positions."""

        emergency_events = sorted(set(risk_events) & EMERGENCY_EVENTS)
        reduction_ids = tuple(
            position.position_id
            for position in sorted(
                owned_positions,
                key=lambda position: position.expected_net_edge_bps,
            )
        )
        if emergency_events or snapshot.uni_mmr <= self.config.emergency_uni_mmr:
            reasons = []
            if emergency_events:
                reasons.append(f"exchange risk event: {', '.join(emergency_events)}")
            if snapshot.uni_mmr <= self.config.emergency_uni_mmr:
                reasons.append(
                    f"uniMMR {snapshot.uni_mmr} is at or below emergency threshold "
                    f"{self.config.emergency_uni_mmr}"
                )
            return RiskDecision(
                allowed=False,
                tier=RiskTier.EMERGENCY,
                reasons=tuple(reasons),
                reduction_position_ids=reduction_ids,
            )
        if snapshot.uni_mmr < self.config.freeze_uni_mmr:
            return RiskDecision(
                allowed=False,
                tier=RiskTier.REDUCE,
                reasons=(
                    f"uniMMR {snapshot.uni_mmr} is below reduction target "
                    f"{self.config.freeze_uni_mmr}",
                ),
                reduction_position_ids=reduction_ids,
            )
        if snapshot.uni_mmr < self.config.entry_uni_mmr:
            return RiskDecision(
                allowed=False,
                tier=RiskTier.FREEZE,
                reasons=(
                    f"uniMMR {snapshot.uni_mmr} is below entry threshold "
                    f"{self.config.entry_uni_mmr}",
                ),
            )
        return RiskDecision(allowed=True, tier=RiskTier.NORMAL, reasons=())

    def entry_decision(
        self,
        snapshot: AccountSnapshot,
        pair: PairMapping,
        *,
        candidate_notional_usdt: Decimal,
        adverse_basis_loss_usdt: Decimal,
        reserved_costs_usdt: Decimal,
        collateral_verified: bool,
        owned_symbols: Collection[str],
        now: datetime,
        maximum_snapshot_age: timedelta,
    ) -> RiskDecision:
        """Stress a proposed entry with candidate bStock collateral valued at zero."""

        _require_aware(now)
        if not candidate_notional_usdt.is_finite() or candidate_notional_usdt <= 0:
            raise ValueError("candidate notional must be positive and finite")
        for value, name in (
            (adverse_basis_loss_usdt, "adverse basis loss"),
            (reserved_costs_usdt, "reserved costs"),
        ):
            if not value.is_finite() or value < 0:
                raise ValueError(f"{name} must be non-negative and finite")
        reasons = []
        age = now.astimezone(UTC) - snapshot.observed_at.astimezone(UTC)
        if age < timedelta(0) or age > maximum_snapshot_age:
            reasons.append("account snapshot is stale or future-dated")
        account = self.account_decision(snapshot, ())
        if not account.allowed:
            reasons.extend(account.reasons)
        if not collateral_verified:
            reasons.append("bStock collateral rate is not verified and positive")
        if snapshot.available_balance_usdt < candidate_notional_usdt:
            reasons.append("available USDT is below spot purchase notional; borrowing is disabled")
        conflicts = target_symbol_conflicts(snapshot, pair, owned_symbols)
        if conflicts:
            reasons.append(f"foreign target-symbol position conflict: {', '.join(conflicts)}")

        stressed_equity = max(
            ZERO,
            snapshot.equity_usdt
            - candidate_notional_usdt
            - adverse_basis_loss_usdt
            - reserved_costs_usdt,
        )
        added_margin = candidate_notional_usdt / Decimal(self.config.max_perpetual_leverage)
        stressed_maintenance = snapshot.maintenance_margin_usdt + added_margin
        stressed_uni_mmr = stressed_equity / stressed_maintenance
        if stressed_uni_mmr < self.config.entry_uni_mmr:
            reasons.append(
                f"stressed uniMMR {stressed_uni_mmr} is below entry threshold "
                f"{self.config.entry_uni_mmr}"
            )
        return RiskDecision(
            allowed=not reasons,
            tier=RiskTier.NORMAL if not reasons else RiskTier.FREEZE,
            reasons=tuple(reasons),
            stressed_uni_mmr=stressed_uni_mmr,
        )


def target_symbol_conflicts(
    snapshot: AccountSnapshot,
    pair: PairMapping,
    owned_symbols: Collection[str],
) -> tuple[str, ...]:
    """Return non-zero target symbols that are not already owned by this strategy."""

    targets = {_symbol_id(pair.spot.symbol), _symbol_id(pair.perpetual.symbol)}
    owned = {_symbol_id(symbol) for symbol in owned_symbols}
    return tuple(
        sorted(
            position.symbol
            for position in snapshot.positions
            if (
                _symbol_id(position.symbol) in targets
                and position.quantity != 0
                and _symbol_id(position.symbol) not in owned
            )
        )
    )


def _symbol_id(symbol: str) -> str:
    base, separator, quote_and_settle = symbol.upper().partition("/")
    if not separator:
        return symbol.upper()
    return f"{base}{quote_and_settle.partition(':')[0]}"


def _require_aware(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
