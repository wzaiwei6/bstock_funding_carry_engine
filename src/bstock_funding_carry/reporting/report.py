"""SQLite-backed Markdown/JSON acceptance report generation."""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal
from itertools import pairwise
from pathlib import Path

from bstock_funding_carry.config import AppConfig
from bstock_funding_carry.storage.database import Database
from bstock_funding_carry.storage.repositories import LedgerRepository

from .acceptance import (
    AcceptanceCheck,
    AcceptanceEvidence,
    evaluate_acceptance,
    run_forced_risk_tests,
)


@dataclass(frozen=True, slots=True)
class PnlAttribution:
    """Realized paper cash-flow attribution."""

    funding_usdt: Decimal
    execution_pnl_usdt: Decimal
    fees_usdt: Decimal
    net_pnl_usdt: Decimal
    maximum_drawdown_usdt: Decimal


@dataclass(frozen=True, slots=True)
class AcceptanceReport:
    """Complete immutable acceptance report."""

    report_digest: str
    passed: bool
    created_at: datetime
    git_revision: str
    code_digest: str
    config_digest: str
    window_start: datetime | None
    window_end: datetime | None
    checks: tuple[AcceptanceCheck, ...]
    pnl: PnlAttribution
    candidate_decisions: int
    minimum_uni_mmr: Decimal | None


@dataclass(frozen=True, slots=True)
class ReportArtifacts:
    """Paths and parsed report returned by the CLI."""

    report: AcceptanceReport
    markdown_path: Path
    json_path: Path


def generate_acceptance_report(
    config: AppConfig,
    repository_root: Path,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> ReportArtifacts:
    """Evaluate the ledger, write matching artifacts, and persist their digest."""

    created_at = clock()
    database_path = _resolve(repository_root, config.database_path)
    database = Database(database_path)
    database.initialize()
    evidence, pnl, candidate_decisions, minimum_uni_mmr = collect_evidence(config, database)
    checks = evaluate_acceptance(evidence)
    passed = all(check.passed for check in checks)
    revision = git_revision(repository_root)
    source_digest = code_digest(repository_root)
    digest = config_digest(config)
    base = {
        "passed": passed,
        "created_at": _timestamp(created_at),
        "git_revision": revision,
        "code_digest": source_digest,
        "config_digest": digest,
        "window_start": _optional_timestamp(evidence.window_start),
        "window_end": _optional_timestamp(evidence.window_end),
        "checks": [_jsonable(asdict(check)) for check in checks],
        "pnl": _jsonable(asdict(pnl)),
        "candidate_decisions": candidate_decisions,
        "minimum_uni_mmr": None if minimum_uni_mmr is None else str(minimum_uni_mmr),
    }
    report_digest = _sha256(base)
    payload = {"report_digest": report_digest, **base}
    report = AcceptanceReport(
        report_digest=report_digest,
        passed=passed,
        created_at=created_at,
        git_revision=revision,
        code_digest=source_digest,
        config_digest=digest,
        window_start=evidence.window_start,
        window_end=evidence.window_end,
        checks=checks,
        pnl=pnl,
        candidate_decisions=candidate_decisions,
        minimum_uni_mmr=minimum_uni_mmr,
    )
    markdown = render_markdown(report)
    json_text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    report_directory = _resolve(repository_root, config.report_directory)
    report_directory.mkdir(parents=True, exist_ok=True)
    suffix = f"{created_at.strftime('%Y%m%dT%H%M%SZ')}-{report_digest[:10]}"
    markdown_path = report_directory / f"acceptance-{suffix}.md"
    json_path = report_directory / f"acceptance-{suffix}.json"
    markdown_path.write_text(markdown, encoding="utf-8")
    json_path.write_text(json_text, encoding="utf-8")
    LedgerRepository(database).record_report(
        report_digest,
        json_text,
        markdown,
        passed,
        created_at,
    )
    return ReportArtifacts(report, markdown_path, json_path)


def collect_evidence(
    config: AppConfig,
    database: Database,
) -> tuple[AcceptanceEvidence, PnlAttribution, int, Decimal | None]:
    """Aggregate ledger records without inventing missing paper evidence."""

    with database.transaction() as connection:
        heartbeat_rows = connection.execute(
            "SELECT healthy, observed_at FROM runtime_heartbeats "
            "WHERE mode='paper' ORDER BY observed_at"
        ).fetchall()
        completed_cycles = int(
            connection.execute(
                "SELECT COUNT(*) FROM positions WHERE state='flat' AND opened_at IS NOT NULL "
                "AND position_id LIKE 'paper-%'"
            ).fetchone()[0]
        )
        finalized_funding = int(
            connection.execute(
                "SELECT COUNT(*) FROM funding_ledger WHERE mode='paper'"
            ).fetchone()[0]
        )
        funding_rows = connection.execute(
            "SELECT amount_usdt, settlement_time FROM funding_ledger WHERE mode='paper'"
        ).fetchall()
        fill_rows = connection.execute(
            """
            SELECT i.side, f.quantity, f.price, f.fee_usdt, f.filled_at
            FROM fills f JOIN order_intents i ON i.client_order_id=f.client_order_id
            WHERE i.position_id LIKE 'paper-%'
            """
        ).fetchall()
        one_leg_incidents = int(
            connection.execute(
                "SELECT COUNT(*) FROM incidents WHERE resolved=0 AND category='one_leg_exposure'"
            ).fetchone()[0]
        )
        state_incidents = int(
            connection.execute(
                """
                SELECT COUNT(*) FROM incidents
                WHERE resolved=0 AND category IN (
                    'state_mismatch', 'duplicate_order', 'recovery_required', 'unknown_order'
                )
                """
            ).fetchone()[0]
        )
        unknown_orders = int(
            connection.execute(
                "SELECT COUNT(*) FROM order_intents WHERE state='unknown'"
            ).fetchone()[0]
        )
        candidate_decisions = int(
            connection.execute("SELECT COUNT(*) FROM strategy_decisions").fetchone()[0]
        )
        minimum_uni_mmr_raw = connection.execute(
            "SELECT MIN(CAST(uni_mmr AS REAL)) FROM risk_snapshots"
        ).fetchone()[0]
    heartbeat_times = [_parse_timestamp(str(row["observed_at"])) for row in heartbeat_rows]
    gaps = [
        Decimal(str((right - left).total_seconds()))
        for left, right in pairwise(heartbeat_times)
    ]
    funding = sum((Decimal(str(row["amount_usdt"])) for row in funding_rows), start=Decimal("0"))
    execution = Decimal("0")
    fees = Decimal("0")
    cash_flows: list[tuple[datetime, Decimal]] = []
    for row in fill_rows:
        notional = Decimal(str(row["quantity"])) * Decimal(str(row["price"]))
        signed = notional if str(row["side"]) == "sell" else -notional
        fee = Decimal(str(row["fee_usdt"]))
        execution += signed
        fees += fee
        cash_flows.append((_parse_timestamp(str(row["filled_at"])), signed - fee))
    for row in funding_rows:
        cash_flows.append(
            (
                _parse_timestamp(str(row["settlement_time"])),
                Decimal(str(row["amount_usdt"])),
            )
        )
    net = funding + execution - fees
    pnl = PnlAttribution(
        funding_usdt=funding,
        execution_pnl_usdt=execution,
        fees_usdt=fees,
        net_pnl_usdt=net,
        maximum_drawdown_usdt=_maximum_drawdown(cash_flows),
    )
    forced_passed, forced_failures = run_forced_risk_tests(config.risk)
    evidence = AcceptanceEvidence(
        window_start=heartbeat_times[0] if heartbeat_times else None,
        window_end=heartbeat_times[-1] if heartbeat_times else None,
        heartbeat_count=len(heartbeat_times),
        unhealthy_heartbeats=sum(1 for row in heartbeat_rows if int(row["healthy"]) == 0),
        maximum_heartbeat_gap_seconds=max(gaps) if gaps else None,
        allowed_heartbeat_gap_seconds=Decimal(config.strategy.scan_interval_seconds * 2),
        completed_cycles=completed_cycles,
        finalized_funding_events=finalized_funding,
        net_pnl_usdt=net,
        unresolved_one_leg_incidents=one_leg_incidents,
        unresolved_state_incidents=state_incidents + unknown_orders,
        forced_risk_tests_passed=forced_passed,
        forced_risk_failures=forced_failures,
    )
    minimum_uni_mmr = (
        None if minimum_uni_mmr_raw is None else Decimal(str(minimum_uni_mmr_raw))
    )
    return evidence, pnl, candidate_decisions, minimum_uni_mmr


def render_markdown(report: AcceptanceReport) -> str:
    """Render a concise human report from the exact JSON model."""

    status = "PASS" if report.passed else "FAIL"
    lines = [
        "# bStock Funding Carry — Paper Acceptance Report",
        "",
        f"**Overall result:** `{status}`",
        "",
        f"- Report digest: `{report.report_digest}`",
        f"- Git revision: `{report.git_revision}`",
        f"- Source digest: `{report.code_digest}`",
        f"- Config digest: `{report.config_digest}`",
        f"- Created at: `{_timestamp(report.created_at)}`",
        f"- Data window: `{_optional_timestamp(report.window_start)}` to "
        f"`{_optional_timestamp(report.window_end)}`",
        "",
        "## Strict checks",
        "",
        "| Check | Result | Requirement | Actual |",
        "|---|---:|---|---|",
    ]
    for check in report.checks:
        lines.append(
            f"| `{check.check_id}` | {'PASS' if check.passed else 'FAIL'} | "
            f"{check.requirement} | {check.actual} |"
        )
    lines.extend(
        (
            "",
            "## P&L attribution",
            "",
            "| Component | USDT |",
            "|---|---:|",
            f"| Funding | {report.pnl.funding_usdt} |",
            f"| Execution price P&L | {report.pnl.execution_pnl_usdt} |",
            f"| Fees | -{report.pnl.fees_usdt} |",
            f"| **Net P&L** | **{report.pnl.net_pnl_usdt}** |",
            f"| Maximum drawdown | {report.pnl.maximum_drawdown_usdt} |",
            "",
            "## Audit summary",
            "",
            f"- Candidate decisions: {report.candidate_decisions}",
            f"- Minimum recorded uniMMR: {report.minimum_uni_mmr}",
            "",
            "A PASS is evidence for the recorded paper window only. It is not a profit guarantee, "
            "an account-eligibility check, or permission to bypass live approval.",
            "",
        )
    )
    return "\n".join(lines)


def config_digest(config: AppConfig) -> str:
    """Hash strategy-relevant non-secret configuration only."""

    payload = {
        "strategy": _jsonable(asdict(config.strategy)),
        "risk": _jsonable(asdict(config.risk)),
        "execution": _jsonable(asdict(config.execution)),
        "live": {
            "capital_budget_usdt": str(config.live.capital_budget_usdt),
            "canary_max_positions": config.live.canary_max_positions,
            "canary_notional_per_leg_usdt": str(
                config.live.canary_notional_per_leg_usdt
            ),
        },
    }
    return _sha256(payload)


def git_revision(repository_root: Path) -> str:
    """Return the exact committed revision or an explicit unverified marker."""

    try:
        result = subprocess.run(
            ("git", "rev-parse", "HEAD"),
            cwd=repository_root,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return "UNVERIFIED"
    revision = result.stdout.strip()
    return revision if len(revision) == 40 else "UNVERIFIED"


def code_digest(repository_root: Path) -> str:
    """Hash the strategy source tree and packaging metadata actually on disk."""

    source_root = repository_root / "src" / "bstock_funding_carry"
    paths = sorted(source_root.rglob("*.py"))
    paths.extend(
        path
        for path in (source_root / "py.typed", repository_root / "pyproject.toml")
        if path.is_file()
    )
    if not source_root.is_dir() or not paths:
        return "UNVERIFIED"
    digest = hashlib.sha256()
    try:
        for path in paths:
            digest.update(path.relative_to(repository_root).as_posix().encode())
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
    except (OSError, ValueError):
        return "UNVERIFIED"
    return digest.hexdigest()


def is_clean_worktree(repository_root: Path) -> bool:
    """Return whether tracked files exactly match the current Git revision."""

    try:
        result = subprocess.run(
            ("git", "status", "--porcelain", "--untracked-files=no"),
            cwd=repository_root,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return not result.stdout.strip()


def verify_report_payload(payload: dict[str, object]) -> bool:
    """Verify that a report digest covers every field except itself."""

    digest = payload.get("report_digest")
    if not isinstance(digest, str):
        return False
    base = dict(payload)
    del base["report_digest"]
    return _sha256(base) == digest


def _maximum_drawdown(cash_flows: list[tuple[datetime, Decimal]]) -> Decimal:
    cumulative = Decimal("0")
    peak = Decimal("0")
    maximum = Decimal("0")
    for _, amount in sorted(cash_flows):
        cumulative += amount
        peak = max(peak, cumulative)
        maximum = max(maximum, peak - cumulative)
    return maximum


def _jsonable(value: object) -> object:
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, datetime):
        return _timestamp(value)
    return value


def _sha256(payload: object) -> str:
    encoded = json.dumps(
        _jsonable(payload),
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def _resolve(root: Path, path: Path) -> Path:
    return path if path.is_absolute() else root / path


def _timestamp(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("report timestamps must be timezone-aware")
    return value.astimezone(UTC).isoformat()


def _optional_timestamp(value: datetime | None) -> str | None:
    return None if value is None else _timestamp(value)


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("ledger timestamp must be timezone-aware")
    return parsed.astimezone(UTC)
