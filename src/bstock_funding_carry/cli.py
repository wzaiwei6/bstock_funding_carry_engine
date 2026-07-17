"""Command-line entry point for public scans, paper runs, and guarded live workflow."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

from bstock_funding_carry.binance.market_data import (
    BinanceMarketData,
    default_public_exchanges,
)
from bstock_funding_carry.binance.portfolio_client import (
    PortfolioMarginClient,
    default_portfolio_api,
)
from bstock_funding_carry.binance.user_stream import (
    PortfolioStreamMonitor,
    PortfolioUserStream,
    default_portfolio_stream_api,
)
from bstock_funding_carry.brokers.live import LiveBroker
from bstock_funding_carry.brokers.paper import PaperBroker
from bstock_funding_carry.config import AppConfig, load_config
from bstock_funding_carry.engine.order_executor import OrderExecutor
from bstock_funding_carry.engine.portfolio_manager import PortfolioManager
from bstock_funding_carry.engine.runner import (
    BinanceCandidateScanner,
    CandidateScan,
    LiveExecutionCoordinator,
    PaperExecutionCoordinator,
    RuntimeHealth,
    StrategyRunner,
    normal_paper_risk,
    run_forever,
)
from bstock_funding_carry.models import FeeSchedule, RunMode
from bstock_funding_carry.notify.wecom import WeComNotifier
from bstock_funding_carry.reporting.approval import (
    approve_live,
    canary_is_promoted,
    evaluate_live_gate,
    live_approval_is_valid,
    promote_live,
)
from bstock_funding_carry.reporting.report import generate_acceptance_report
from bstock_funding_carry.risk.manager import RiskManager
from bstock_funding_carry.storage.database import Database
from bstock_funding_carry.storage.repositories import LedgerRepository

DEFAULT_CONFIG = Path("config/config.example.yaml")
FALLBACK_FEES = FeeSchedule(
    spot_taker_rate=Decimal("0.001"),
    perpetual_taker_rate=Decimal("0.0005"),
    source="conservative public fallback",
)


class CliError(RuntimeError):
    """An expected operator-facing CLI error without a secret-bearing traceback."""


def build_parser() -> argparse.ArgumentParser:
    """Create the stable public command surface."""

    parser = argparse.ArgumentParser(
        prog="bstock-funding-carry",
        description="Paper-first Binance bStock funding carry engine",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    scan = subparsers.add_parser("scan", help="scan public bStock carry candidates")
    _add_config_argument(scan)
    scan.add_argument("--json", action="store_true", help="emit machine-readable JSON")

    run = subparsers.add_parser("run", help="run scheduled paper or gated live cycles")
    _add_config_argument(run)
    run.add_argument("--mode", choices=("paper", "live"), default="paper")
    run.add_argument("--once", action="store_true", help="run exactly one cycle")

    status = subparsers.add_parser("status", help="show local ledger and recovery status")
    _add_config_argument(status)
    status.add_argument("--json", action="store_true", help="emit machine-readable JSON")

    report = subparsers.add_parser("report", help="generate strict paper acceptance reports")
    _add_config_argument(report)

    approve = subparsers.add_parser(
        "approve-live",
        help="manually bind live approval to a passing report",
    )
    _add_config_argument(approve)
    approve.add_argument("--report", required=True, type=Path, help="passing report JSON")

    promote = subparsers.add_parser(
        "promote-live",
        help="manually promote a completed clean canary",
    )
    _add_config_argument(promote)
    promote.add_argument("--position-id", required=True, help="completed canary position ID")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run one CLI command and return a shell-friendly exit code."""

    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "scan":
            return _command_scan(args)
        if args.command == "run":
            return _command_run(args)
        if args.command == "status":
            return _command_status(args)
        if args.command == "report":
            return _command_report(args)
        if args.command == "approve-live":
            return _command_approve(args)
        if args.command == "promote-live":
            return _command_promote(args)
        raise CliError(f"unsupported command: {args.command}")
    except (CliError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _add_config_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG,
        help=f"YAML configuration path (default: {DEFAULT_CONFIG})",
    )


def _command_scan(args: argparse.Namespace) -> int:
    config = _load_for_command(args.config, RunMode.PAPER)
    scan = _build_scanner(config, _build_market_data()).scan()
    _print_scan(scan, as_json=bool(args.json))
    return 0 if scan.healthy else 1


def _command_run(args: argparse.Namespace) -> int:
    mode = RunMode(str(args.mode))
    config = _load_for_command(args.config, mode)
    if mode is RunMode.LIVE:
        return _run_live(config, once=bool(args.once))
    return _run_paper(config, once=bool(args.once))


def _command_status(args: argparse.Namespace) -> int:
    config = _load_for_command(args.config, RunMode.PAPER)
    database = Database(config.database_path)
    database.initialize()
    with database.transaction() as connection:
        positions = int(
            connection.execute("SELECT COUNT(*) FROM positions WHERE state != 'flat'").fetchone()[0]
        )
        unknown_orders = int(
            connection.execute("SELECT COUNT(*) FROM order_intents WHERE state = 'unknown'")
            .fetchone()[0]
        )
        unresolved_incidents = int(
            connection.execute("SELECT COUNT(*) FROM incidents WHERE resolved = 0").fetchone()[0]
        )
        reports = int(connection.execute("SELECT COUNT(*) FROM reports").fetchone()[0])
    payload = {
        "database": str(config.database_path),
        "database_integrity": database.integrity_check(),
        "non_flat_positions": positions,
        "unknown_orders": unknown_orders,
        "unresolved_incidents": unresolved_incidents,
        "reports": reports,
    }
    if bool(args.json):
        print(json.dumps(payload, sort_keys=True))
    else:
        for key, value in payload.items():
            print(f"{key}: {value}")
    return 0


def _command_report(args: argparse.Namespace) -> int:
    config = _load_for_command(args.config, RunMode.PAPER)
    artifacts = generate_acceptance_report(config, Path.cwd())
    print(artifacts.markdown_path)
    print(artifacts.json_path)
    return 0 if artifacts.report.passed else 1


def _command_approve(args: argparse.Namespace) -> int:
    config = _load_for_command(args.config, RunMode.PAPER)
    manifest = approve_live(config, cast(Path, args.report), Path.cwd())
    print(manifest.path)
    return 0


def _command_promote(args: argparse.Namespace) -> int:
    config = _load_for_command(args.config, RunMode.PAPER)
    promotion = promote_live(config, str(args.position_id), Path.cwd())
    print(promotion.path)
    return 0


def _run_paper(config: AppConfig, *, once: bool) -> int:
    database = Database(config.database_path)
    database.initialize()
    ledger = LedgerRepository(database)
    recovery_positions = ledger.non_terminal_positions()
    unknown_orders = ledger.unknown_orders()
    if recovery_positions or unknown_orders:
        raise CliError(
            "startup recovery is required for existing non-terminal state; "
            "inspect `status` before starting another paper process"
        )
    market_data = _build_market_data()
    scanner = _build_scanner(config, market_data)
    paper_broker = PaperBroker(
        lambda kind, symbol: market_data.order_book(kind, symbol),
        FALLBACK_FEES,
        extra_slippage_bps=config.execution.paper_extra_slippage_bps,
        latency_ms=config.execution.paper_latency_ms,
    )
    executor = OrderExecutor(
        paper_broker,
        ledger,
        max_hedge_mismatch_ratio=config.risk.max_hedge_mismatch_ratio,
        max_one_leg_seconds=float(config.risk.max_one_leg_seconds),
        hedge_retry_count=config.execution.hedge_retry_count,
    )
    coordinator = PaperExecutionCoordinator(executor)
    runner = StrategyRunner(
        scanner,
        PortfolioManager(config.strategy, config.live),
        ledger,
        mode=RunMode.PAPER,
        risk_provider=normal_paper_risk,
        entry_handler=coordinator.open,
        exit_handler=coordinator.close,
    )

    def cycle() -> Any:
        result = runner.run_cycle(tuple(coordinator.positions.values()))
        _print_scan(result.scan, as_json=False)
        print(
            f"allocations: {len(result.allocations)}; exits: {len(result.exits)}; "
            f"entries_frozen: {str(result.entries_frozen).lower()}"
        )
        return result

    if once:
        cycle()
        return 0
    try:
        run_forever(cycle, interval_seconds=config.strategy.scan_interval_seconds)
    except KeyboardInterrupt:
        print("stopped by operator")
    return 0


def _run_live(config: AppConfig, *, once: bool) -> int:
    repository_root = Path.cwd()
    if not live_approval_is_valid(config, repository_root):
        raise CliError(
            "live approval is absent or stale; a passing report and approve-live are required"
        )
    database = Database(config.database_path)
    database.initialize()
    ledger = LedgerRepository(database)
    if not database.integrity_check():
        raise CliError("database integrity check failed")
    if ledger.non_terminal_positions() or ledger.unknown_orders():
        raise CliError(
            "startup reconciliation is required before another live process can submit orders"
        )
    notifier = (
        WeComNotifier(config.notifications.wecom_webhook_url)
        if config.notifications.wecom_enabled
        else None
    )
    try:
        client = PortfolioMarginClient(default_portfolio_api(config.credentials))
        initial_snapshot = client.account_snapshot()
        stream = PortfolioUserStream(default_portfolio_stream_api(config.credentials))
        monitor = PortfolioStreamMonitor(stream)
        monitor.start()
    except Exception as exc:
        if notifier is not None:
            notifier.send(f"bStock live preflight failed: {type(exc).__name__}")
        raise CliError(f"signed Portfolio Margin preflight failed: {type(exc).__name__}") from exc
    if not monitor.running or not stream.health.available or stream.health.degraded:
        raise CliError("Portfolio Margin user stream capability is degraded")
    market_data = _build_market_data()
    scanner = _build_scanner(config, market_data)
    coordinator_holder: dict[str, LiveExecutionCoordinator] = {}

    def gate_provider(intent: Any) -> Any:
        coordinator = coordinator_holder.get("coordinator")
        count = 0 if coordinator is None else len(coordinator.positions)
        return evaluate_live_gate(
            config,
            repository_root,
            intent,
            open_position_count=count,
        )

    live_broker = LiveBroker(client, gate_provider)
    executor = OrderExecutor(
        live_broker,
        ledger,
        max_hedge_mismatch_ratio=config.risk.max_hedge_mismatch_ratio,
        max_one_leg_seconds=float(config.risk.max_one_leg_seconds),
        hedge_retry_count=config.execution.hedge_retry_count,
    )
    risk_manager = RiskManager(config.risk)
    coordinator = LiveExecutionCoordinator(
        executor,
        client,
        risk_manager,
        maximum_snapshot_age=timedelta(seconds=config.strategy.market_data_max_age_seconds),
        leverage=config.risk.max_perpetual_leverage,
    )
    coordinator_holder["coordinator"] = coordinator

    def risk_provider(positions: tuple[Any, ...]) -> Any:
        snapshot = client.account_snapshot()
        return risk_manager.account_decision(snapshot, positions)

    def stream_health() -> RuntimeHealth:
        health = stream.health
        return RuntimeHealth(
            account_healthy=True,
            user_stream_healthy=monitor.running and health.available and not health.degraded,
            reasons=(
                ()
                if monitor.running and health.available and not health.degraded
                else ("stream degraded",)
            ),
        )

    runner = StrategyRunner(
        scanner,
        PortfolioManager(config.strategy, config.live),
        ledger,
        mode=RunMode.LIVE,
        risk_provider=risk_provider,
        runtime_health_provider=stream_health,
        entry_handler=coordinator.open,
        exit_handler=coordinator.close,
        canary_promoted=canary_is_promoted(config, repository_root),
    )

    def cycle() -> Any:
        try:
            result = runner.run_cycle(tuple(coordinator.positions.values()))
        except Exception as exc:
            if notifier is not None:
                notifier.send(f"bStock live cycle failed closed: {type(exc).__name__}")
            raise
        _print_scan(result.scan, as_json=False)
        print(
            f"uniMMR={initial_snapshot.uni_mmr}; allocations={len(result.allocations)}; "
            f"exits={len(result.exits)}; entries_frozen={str(result.entries_frozen).lower()}"
        )
        return result

    try:
        if once:
            cycle()
        else:
            run_forever(cycle, interval_seconds=config.strategy.scan_interval_seconds)
    except KeyboardInterrupt:
        print("stopped by operator")
    finally:
        monitor.stop()
    return 0


def _load_for_command(path: Path, mode: RunMode) -> AppConfig:
    environment: dict[str, str] = dict(os.environ)
    environment["RUN_MODE"] = mode.value
    return load_config(path, environment)


def _build_market_data() -> BinanceMarketData:
    spot, perpetual = default_public_exchanges()
    return BinanceMarketData(spot, perpetual)


def _build_scanner(
    config: AppConfig,
    market_data: BinanceMarketData,
) -> BinanceCandidateScanner:
    return BinanceCandidateScanner(
        market_data,
        target_notional_usdt=config.strategy.target_notional_usdt,
        fees=FALLBACK_FEES,
        minimum_net_edge_bps=config.strategy.min_net_edge_bps,
        exit_slippage_floor_bps=config.strategy.exit_slippage_floor_bps,
        live_minimum_basis_history_days=config.strategy.live_minimum_basis_history_days,
        basis_history_days=config.strategy.basis_history_days,
        funding_history_size=config.strategy.funding_history_size,
        funding_half_life_settlements=config.strategy.funding_half_life_settlements,
        maximum_data_age=timedelta(seconds=config.strategy.market_data_max_age_seconds),
        maximum_slippage_bps=config.execution.max_slippage_bps,
    )


def _print_scan(scan: CandidateScan, *, as_json: bool) -> None:
    payload = {
        "healthy": scan.healthy,
        "generated_at": scan.generated_at.isoformat(),
        "discovered_pairs": scan.discovered_pairs,
        "warnings": list(scan.warnings),
        "candidates": [
            {
                "underlying": candidate.estimate.pair.underlying,
                "spot": candidate.estimate.pair.spot.symbol,
                "perpetual": candidate.estimate.pair.perpetual.symbol,
                "expected_net_usdt": str(candidate.estimate.expected_net_profit),
                "net_edge_bps": str(candidate.estimate.net_edge_bps),
                "nearest_funding_rate": str(candidate.nearest_funding_rate),
                "live_eligible": candidate.estimate.live_eligible,
                "rejection_reasons": list(candidate.estimate.rejection_reasons),
            }
            for candidate in scan.candidates
        ],
    }
    if as_json:
        print(json.dumps(payload, sort_keys=True))
        return
    print(
        f"scan healthy={str(scan.healthy).lower()} "
        f"pairs={scan.discovered_pairs} candidates={len(scan.candidates)}"
    )
    for candidate in scan.candidates:
        print(
            f"{candidate.estimate.pair.underlying}: "
            f"net={candidate.estimate.expected_net_profit} USDT "
            f"edge={candidate.estimate.net_edge_bps} bps "
            f"live_eligible={candidate.estimate.live_eligible}"
        )
    for warning in scan.warnings:
        print(f"warning: {warning}")


if __name__ == "__main__":
    raise SystemExit(main())
