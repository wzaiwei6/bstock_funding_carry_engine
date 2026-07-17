"""Dynamic bStock spot and equity-perpetual universe discovery."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace

from bstock_funding_carry.models import MarketKind, PairMapping, SymbolRules


def discover_pairs(
    spot_rules: Iterable[SymbolRules],
    perpetual_rules: Iterable[SymbolRules],
    *,
    quote_asset: str = "USDT",
) -> tuple[PairMapping, ...]:
    """Map active `XYZB` spot symbols to active `XYZ` perpetuals."""

    perpetual_by_base: Mapping[str, SymbolRules] = {
        rules.base: rules
        for rules in perpetual_rules
        if rules.kind is MarketKind.PERPETUAL and rules.active and rules.quote == quote_asset
    }
    pairs = []
    for spot in spot_rules:
        if spot.kind is not MarketKind.SPOT or not spot.active or spot.quote != quote_asset:
            continue
        if len(spot.base) < 2 or not spot.base.endswith("B"):
            continue
        underlying = spot.base[:-1]
        perpetual = perpetual_by_base.get(underlying)
        if perpetual is None:
            continue
        pairs.append(PairMapping(underlying=underlying, spot=spot, perpetual=perpetual))
    return tuple(sorted(pairs, key=lambda pair: pair.underlying))


def apply_history_eligibility(
    pair: PairMapping,
    *,
    complete_history_days: int,
    required_live_days: int,
) -> PairMapping:
    """Mark a pair paper-only when basis history is insufficient."""

    if complete_history_days < 0 or required_live_days < 1:
        raise ValueError("history day counts are invalid")
    if complete_history_days >= required_live_days:
        return replace(pair, paper_only=False, reason=None)
    return replace(
        pair,
        paper_only=True,
        reason=(
            f"basis history has {complete_history_days} complete days; "
            f"live requires {required_live_days}"
        ),
    )

