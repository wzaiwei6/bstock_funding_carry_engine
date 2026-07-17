"""Strict YAML and environment configuration loader."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import cast

import yaml

from bstock_funding_carry.models import RunMode

MAX_POSITIONS = 3
MAX_NOTIONAL_PER_LEG_USDT = Decimal("500")
MAX_TOTAL_NOTIONAL_PER_LEG_USDT = Decimal("1500")
MAX_PERPETUAL_LEVERAGE = 2
MAX_INTERNAL_COLLATERAL_MULTIPLIER = Decimal("0.50")
MIN_NET_EDGE_BPS = Decimal("10")
MIN_SCAN_INTERVAL_SECONDS = 60
MAX_MARKET_DATA_AGE_SECONDS = 10
MAX_HEDGE_MISMATCH_RATIO = Decimal("0.005")
MAX_ONE_LEG_SECONDS = 5
CANARY_MAX_POSITIONS = 1
CANARY_MAX_NOTIONAL_USDT = Decimal("100")


@dataclass(frozen=True, slots=True)
class BinanceCredentials:
    """Secrets loaded only from process environment."""

    api_key: str = field(default="", repr=False)
    api_secret: str = field(default="", repr=False)

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.api_secret)

    def __repr__(self) -> str:
        return "BinanceCredentials(api_key='<redacted>', api_secret='<redacted>')"


@dataclass(frozen=True, slots=True)
class StrategyConfig:
    """Signal, sizing, and data-quality configuration."""

    scan_interval_seconds: int = 60
    market_data_max_age_seconds: int = 10
    target_notional_usdt: Decimal = Decimal("100")
    capital_budget_usdt: Decimal = Decimal("1500")
    max_positions: int = 3
    max_notional_per_leg_usdt: Decimal = Decimal("500")
    min_net_edge_bps: Decimal = Decimal("10")
    funding_history_size: int = 21
    funding_half_life_settlements: Decimal = Decimal("3")
    basis_history_days: int = 14
    live_minimum_basis_history_days: int = 7
    exit_slippage_floor_bps: Decimal = Decimal("5")

    def __post_init__(self) -> None:
        _require_int_at_least(
            self.scan_interval_seconds,
            MIN_SCAN_INTERVAL_SECONDS,
            "scan interval",
        )
        _require_int_between(
            self.market_data_max_age_seconds,
            1,
            MAX_MARKET_DATA_AGE_SECONDS,
            "market data max age",
        )
        _require_decimal_between(
            self.target_notional_usdt,
            Decimal("0.01"),
            self.max_notional_per_leg_usdt,
            "target notional",
        )
        _require_decimal_between(
            self.capital_budget_usdt,
            Decimal("0.01"),
            MAX_TOTAL_NOTIONAL_PER_LEG_USDT,
            "capital budget",
        )
        _require_int_between(self.max_positions, 1, MAX_POSITIONS, "max positions")
        _require_decimal_between(
            self.max_notional_per_leg_usdt,
            Decimal("0.01"),
            MAX_NOTIONAL_PER_LEG_USDT,
            "max notional per leg",
        )
        if self.min_net_edge_bps < MIN_NET_EDGE_BPS:
            raise ValueError(f"min net edge cannot be lower than {MIN_NET_EDGE_BPS} bps")
        _require_int_at_least(self.funding_history_size, 3, "funding history size")
        _require_decimal_between(
            self.funding_half_life_settlements,
            Decimal("0.1"),
            Decimal("100"),
            "funding half life",
        )
        _require_int_at_least(self.basis_history_days, 1, "basis history days")
        _require_int_at_least(
            self.live_minimum_basis_history_days,
            1,
            "live minimum basis history days",
        )
        if self.live_minimum_basis_history_days > self.basis_history_days:
            raise ValueError("live minimum basis history cannot exceed collected basis history")
        _require_decimal_between(
            self.exit_slippage_floor_bps,
            Decimal("0"),
            Decimal("1000"),
            "exit slippage floor",
        )


@dataclass(frozen=True, slots=True)
class RiskConfig:
    """Hard account and hedge risk controls."""

    max_perpetual_leverage: int = 2
    internal_collateral_multiplier: Decimal = Decimal("0.50")
    entry_uni_mmr: Decimal = Decimal("3.0")
    freeze_uni_mmr: Decimal = Decimal("2.5")
    emergency_uni_mmr: Decimal = Decimal("2.0")
    max_hedge_mismatch_ratio: Decimal = Decimal("0.005")
    max_one_leg_seconds: int = 5

    def __post_init__(self) -> None:
        _require_int_between(
            self.max_perpetual_leverage,
            1,
            MAX_PERPETUAL_LEVERAGE,
            "perpetual leverage",
        )
        _require_decimal_between(
            self.internal_collateral_multiplier,
            Decimal("0"),
            MAX_INTERNAL_COLLATERAL_MULTIPLIER,
            "internal collateral multiplier",
        )
        if not self.entry_uni_mmr >= Decimal("3.0"):
            raise ValueError("entry uniMMR cannot be lower than 3.0")
        if not self.entry_uni_mmr > self.freeze_uni_mmr > self.emergency_uni_mmr:
            raise ValueError("uniMMR thresholds must be strictly descending")
        if self.freeze_uni_mmr < Decimal("2.5"):
            raise ValueError("freeze uniMMR cannot be lower than 2.5")
        if self.emergency_uni_mmr < Decimal("2.0"):
            raise ValueError("emergency uniMMR cannot be lower than 2.0")
        _require_decimal_between(
            self.max_hedge_mismatch_ratio,
            Decimal("0"),
            MAX_HEDGE_MISMATCH_RATIO,
            "hedge mismatch ratio",
        )
        _require_int_between(
            self.max_one_leg_seconds,
            1,
            MAX_ONE_LEG_SECONDS,
            "one-leg seconds",
        )


@dataclass(frozen=True, slots=True)
class ExecutionConfig:
    """Price protection and paper fill assumptions."""

    max_slippage_bps: Decimal = Decimal("20")
    paper_extra_slippage_bps: Decimal = Decimal("2")
    paper_latency_ms: int = 250
    hedge_retry_count: int = 1

    def __post_init__(self) -> None:
        _require_decimal_between(
            self.max_slippage_bps, Decimal("0"), Decimal("1000"), "max slippage"
        )
        _require_decimal_between(
            self.paper_extra_slippage_bps,
            Decimal("0"),
            self.max_slippage_bps,
            "paper extra slippage",
        )
        _require_int_between(self.paper_latency_ms, 0, 60_000, "paper latency")
        _require_int_between(self.hedge_retry_count, 0, 1, "hedge retry count")


@dataclass(frozen=True, slots=True)
class LiveConfig:
    """Live-mode manual approval and canary configuration."""

    enabled: bool = False
    capital_budget_usdt: Decimal = Decimal("0")
    approval_manifest_path: Path = Path("data/live-approval.json")
    canary_promotion_path: Path = Path("data/live-promotion.json")
    canary_max_positions: int = 1
    canary_notional_per_leg_usdt: Decimal = Decimal("100")

    def __post_init__(self) -> None:
        _require_decimal_between(
            self.capital_budget_usdt,
            Decimal("0"),
            MAX_TOTAL_NOTIONAL_PER_LEG_USDT,
            "live capital budget",
        )
        _require_int_between(
            self.canary_max_positions,
            1,
            CANARY_MAX_POSITIONS,
            "canary max positions",
        )
        _require_decimal_between(
            self.canary_notional_per_leg_usdt,
            Decimal("0.01"),
            CANARY_MAX_NOTIONAL_USDT,
            "canary notional",
        )


@dataclass(frozen=True, slots=True)
class NotificationConfig:
    """Operator notification configuration."""

    wecom_enabled: bool = False
    wecom_webhook_url: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        if self.wecom_enabled and not self.wecom_webhook_url:
            raise ValueError("WeCom is enabled but WECOM_WEBHOOK_URL is missing")


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Complete validated application configuration."""

    run_mode: RunMode
    database_path: Path
    report_directory: Path
    strategy: StrategyConfig
    risk: RiskConfig
    execution: ExecutionConfig
    live: LiveConfig
    notifications: NotificationConfig
    credentials: BinanceCredentials = field(repr=False)

    def __post_init__(self) -> None:
        if self.run_mode is RunMode.LIVE:
            if not self.live.enabled:
                raise ValueError("live run mode requires live.enabled=true")
            if self.live.capital_budget_usdt <= Decimal("0"):
                raise ValueError("live run mode requires a positive live capital budget")
            if self.live.capital_budget_usdt > self.strategy.capital_budget_usdt:
                raise ValueError("live capital budget cannot exceed strategy capital budget")
            if not self.credentials.configured:
                raise ValueError("live run mode requires Binance API credentials")


def load_config(
    path: str | Path,
    environ: Mapping[str, str] | None = None,
) -> AppConfig:
    """Load and strictly validate YAML plus approved environment overrides."""

    config_path = Path(path)
    try:
        raw_loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"unable to read config file: {config_path}") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid YAML in config file: {config_path}") from exc

    raw = _mapping(raw_loaded, "root")
    _reject_unknown(
        raw,
        {
            "run_mode",
            "database_path",
            "report_directory",
            "strategy",
            "risk",
            "execution",
            "live",
            "notifications",
        },
        "root",
    )
    env = os.environ if environ is None else environ
    run_mode_raw = env.get("RUN_MODE", str(raw.get("run_mode", RunMode.PAPER.value)))
    try:
        run_mode = RunMode(run_mode_raw.strip().lower())
    except ValueError as exc:
        raise ValueError(f"invalid run mode: {run_mode_raw!r}") from exc

    strategy_raw = _section(raw, "strategy")
    risk_raw = _section(raw, "risk")
    execution_raw = _section(raw, "execution")
    live_raw = _section(raw, "live")
    notifications_raw = _section(raw, "notifications")

    strategy = _load_strategy(strategy_raw)
    risk = _load_risk(risk_raw)
    execution = _load_execution(execution_raw)
    live = _load_live(live_raw)
    notifications = NotificationConfig(
        wecom_enabled=_bool(notifications_raw.get("wecom_enabled", False), "wecom_enabled"),
        wecom_webhook_url=env.get("WECOM_WEBHOOK_URL", ""),
    )
    credentials = BinanceCredentials(
        api_key=env.get("BINANCE_API_KEY", ""),
        api_secret=env.get("BINANCE_API_SECRET", ""),
    )
    return AppConfig(
        run_mode=run_mode,
        database_path=Path(str(raw.get("database_path", "data/bstock_funding_carry.db"))),
        report_directory=Path(str(raw.get("report_directory", "reports"))),
        strategy=strategy,
        risk=risk,
        execution=execution,
        live=live,
        notifications=notifications,
        credentials=credentials,
    )


def _load_strategy(raw: Mapping[str, object]) -> StrategyConfig:
    allowed = {
        "scan_interval_seconds",
        "market_data_max_age_seconds",
        "target_notional_usdt",
        "capital_budget_usdt",
        "max_positions",
        "max_notional_per_leg_usdt",
        "min_net_edge_bps",
        "funding_history_size",
        "funding_half_life_settlements",
        "basis_history_days",
        "live_minimum_basis_history_days",
        "exit_slippage_floor_bps",
    }
    _reject_unknown(raw, allowed, "strategy")
    return StrategyConfig(
        scan_interval_seconds=_int(raw.get("scan_interval_seconds", 60), "scan interval"),
        market_data_max_age_seconds=_int(
            raw.get("market_data_max_age_seconds", 10), "market data max age"
        ),
        target_notional_usdt=_decimal(
            raw.get("target_notional_usdt", "100"), "target notional"
        ),
        capital_budget_usdt=_decimal(
            raw.get("capital_budget_usdt", "1500"), "capital budget"
        ),
        max_positions=_int(raw.get("max_positions", 3), "max positions"),
        max_notional_per_leg_usdt=_decimal(
            raw.get("max_notional_per_leg_usdt", "500"), "max notional per leg"
        ),
        min_net_edge_bps=_decimal(raw.get("min_net_edge_bps", "10"), "min net edge"),
        funding_history_size=_int(raw.get("funding_history_size", 21), "funding history size"),
        funding_half_life_settlements=_decimal(
            raw.get("funding_half_life_settlements", "3"), "funding half life"
        ),
        basis_history_days=_int(raw.get("basis_history_days", 14), "basis history days"),
        live_minimum_basis_history_days=_int(
            raw.get("live_minimum_basis_history_days", 7),
            "live minimum basis history days",
        ),
        exit_slippage_floor_bps=_decimal(
            raw.get("exit_slippage_floor_bps", "5"), "exit slippage floor"
        ),
    )


def _load_risk(raw: Mapping[str, object]) -> RiskConfig:
    allowed = {
        "max_perpetual_leverage",
        "internal_collateral_multiplier",
        "entry_uni_mmr",
        "freeze_uni_mmr",
        "emergency_uni_mmr",
        "max_hedge_mismatch_ratio",
        "max_one_leg_seconds",
    }
    _reject_unknown(raw, allowed, "risk")
    return RiskConfig(
        max_perpetual_leverage=_int(
            raw.get("max_perpetual_leverage", 2), "perpetual leverage"
        ),
        internal_collateral_multiplier=_decimal(
            raw.get("internal_collateral_multiplier", "0.50"),
            "internal collateral multiplier",
        ),
        entry_uni_mmr=_decimal(raw.get("entry_uni_mmr", "3.0"), "entry uniMMR"),
        freeze_uni_mmr=_decimal(raw.get("freeze_uni_mmr", "2.5"), "freeze uniMMR"),
        emergency_uni_mmr=_decimal(
            raw.get("emergency_uni_mmr", "2.0"), "emergency uniMMR"
        ),
        max_hedge_mismatch_ratio=_decimal(
            raw.get("max_hedge_mismatch_ratio", "0.005"), "hedge mismatch ratio"
        ),
        max_one_leg_seconds=_int(raw.get("max_one_leg_seconds", 5), "one-leg seconds"),
    )


def _load_execution(raw: Mapping[str, object]) -> ExecutionConfig:
    allowed = {
        "max_slippage_bps",
        "paper_extra_slippage_bps",
        "paper_latency_ms",
        "hedge_retry_count",
    }
    _reject_unknown(raw, allowed, "execution")
    return ExecutionConfig(
        max_slippage_bps=_decimal(raw.get("max_slippage_bps", "20"), "max slippage"),
        paper_extra_slippage_bps=_decimal(
            raw.get("paper_extra_slippage_bps", "2"), "paper extra slippage"
        ),
        paper_latency_ms=_int(raw.get("paper_latency_ms", 250), "paper latency"),
        hedge_retry_count=_int(raw.get("hedge_retry_count", 1), "hedge retry count"),
    )


def _load_live(raw: Mapping[str, object]) -> LiveConfig:
    allowed = {
        "enabled",
        "capital_budget_usdt",
        "approval_manifest_path",
        "canary_promotion_path",
        "canary_max_positions",
        "canary_notional_per_leg_usdt",
    }
    _reject_unknown(raw, allowed, "live")
    return LiveConfig(
        enabled=_bool(raw.get("enabled", False), "live enabled"),
        capital_budget_usdt=_decimal(
            raw.get("capital_budget_usdt", "0"), "live capital budget"
        ),
        approval_manifest_path=Path(
            str(raw.get("approval_manifest_path", "data/live-approval.json"))
        ),
        canary_promotion_path=Path(
            str(raw.get("canary_promotion_path", "data/live-promotion.json"))
        ),
        canary_max_positions=_int(
            raw.get("canary_max_positions", 1), "canary max positions"
        ),
        canary_notional_per_leg_usdt=_decimal(
            raw.get("canary_notional_per_leg_usdt", "100"), "canary notional"
        ),
    )


def _mapping(value: object, name: str) -> Mapping[str, object]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a mapping")
    return cast(Mapping[str, object], value)


def _section(root: Mapping[str, object], name: str) -> Mapping[str, object]:
    return _mapping(root.get(name, {}), name)


def _reject_unknown(raw: Mapping[str, object], allowed: set[str], section: str) -> None:
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise ValueError(f"unknown {section} configuration keys: {', '.join(unknown)}")


def _decimal(value: object, name: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a decimal")
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{name} must be a decimal") from exc
    if not parsed.is_finite():
        raise ValueError(f"{name} must be finite")
    return parsed


def _int(value: object, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    try:
        parsed = int(str(value))
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if str(parsed) != str(value).strip():
        raise ValueError(f"{name} must be an integer")
    return parsed


def _bool(value: object, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in {"true", "false"}:
        return value.lower() == "true"
    raise ValueError(f"{name} must be a boolean")


def _require_decimal_between(value: Decimal, low: Decimal, high: Decimal, name: str) -> None:
    if not value.is_finite() or value < low or value > high:
        raise ValueError(f"{name} must be between {low} and {high}")


def _require_int_between(value: int, low: int, high: int, name: str) -> None:
    if value < low or value > high:
        raise ValueError(f"{name} must be between {low} and {high}")


def _require_int_at_least(value: int, low: int, name: str) -> None:
    if value < low:
        raise ValueError(f"{name} must be at least {low}")
