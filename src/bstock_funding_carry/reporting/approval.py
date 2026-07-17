"""Manual live approval, clean-canary promotion, and per-order gate checks."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from bstock_funding_carry.brokers.live import LiveGateStatus
from bstock_funding_carry.config import AppConfig
from bstock_funding_carry.models import MarketKind, OrderIntent, Side
from bstock_funding_carry.storage.database import Database
from bstock_funding_carry.storage.repositories import LedgerRepository

from .report import (
    code_digest,
    config_digest,
    git_revision,
    is_clean_worktree,
    verify_report_payload,
)


@dataclass(frozen=True, slots=True)
class ManifestArtifact:
    """Path and digest of one manual live-control manifest."""

    path: Path
    digest: str


def approve_live(
    config: AppConfig,
    report_path: Path,
    repository_root: Path,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> ManifestArtifact:
    """Bind manual approval to a genuine passing report, code, and config."""

    payload = _read_json(report_path, "acceptance report")
    if not verify_report_payload(payload):
        raise ValueError("acceptance report digest is invalid")
    if payload.get("passed") is not True:
        raise ValueError("live approval requires a passing acceptance report")
    revision = git_revision(repository_root)
    if revision == "UNVERIFIED" or payload.get("git_revision") != revision:
        raise ValueError("acceptance report Git revision does not match current code")
    if not is_clean_worktree(repository_root):
        raise ValueError("live approval requires a clean tracked Git worktree")
    source_digest = code_digest(repository_root)
    if source_digest == "UNVERIFIED" or payload.get("code_digest") != source_digest:
        raise ValueError("acceptance report source digest does not match current code")
    digest = config_digest(config)
    if payload.get("config_digest") != digest:
        raise ValueError("acceptance report config digest does not match current config")
    approved_at = clock()
    body: dict[str, object] = {
        "version": 1,
        "paper_passed": True,
        "report_digest": payload["report_digest"],
        "git_revision": revision,
        "code_digest": source_digest,
        "config_digest": digest,
        "approved_at": approved_at.astimezone(UTC).isoformat(),
    }
    approval_digest = _digest(body)
    manifest = {"approval_digest": approval_digest, **body}
    path = _resolve(repository_root, config.live.approval_manifest_path)
    _write_json_atomic(path, manifest)
    database = Database(_resolve(repository_root, config.database_path))
    database.initialize()
    LedgerRepository(database).record_live_approval(
        approval_digest,
        str(payload["report_digest"]),
        revision,
        digest,
        approved_at,
    )
    return ManifestArtifact(path, approval_digest)


def promote_live(
    config: AppConfig,
    position_id: str,
    repository_root: Path,
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> ManifestArtifact:
    """Promote only a clean, completed canary round trip under current approval."""

    if not position_id.startswith("live-"):
        raise ValueError("canary promotion requires a live position ID")
    approval_path = _resolve(repository_root, config.live.approval_manifest_path)
    approval = _read_json(approval_path, "live approval")
    if not _manifest_digest_valid(approval, "approval_digest"):
        raise ValueError("live approval digest is invalid")
    if approval.get("git_revision") != git_revision(repository_root):
        raise ValueError("live approval code revision is stale")
    if approval.get("code_digest") != code_digest(repository_root):
        raise ValueError("live approval source digest is stale")
    if not is_clean_worktree(repository_root):
        raise ValueError("canary promotion requires a clean tracked Git worktree")
    if approval.get("config_digest") != config_digest(config):
        raise ValueError("live approval config digest is stale")
    database = Database(_resolve(repository_root, config.database_path))
    database.initialize()
    with database.transaction() as connection:
        position = connection.execute(
            "SELECT state, opened_at, spot_symbol, perpetual_symbol FROM positions "
            "WHERE position_id=?",
            (position_id,),
        ).fetchone()
        if position is None or str(position["state"]) != "flat" or position["opened_at"] is None:
            raise ValueError("canary position is not a completed open-to-flat cycle")
        states = {
            str(row[0])
            for row in connection.execute(
                "SELECT to_state FROM position_transitions WHERE position_id=?",
                (position_id,),
            ).fetchall()
        }
        unsafe_orders = int(
            connection.execute(
                "SELECT COUNT(*) FROM order_intents WHERE position_id=? "
                "AND state IN ('unknown', 'rejected')",
                (position_id,),
            ).fetchone()[0]
        )
        unresolved_incidents = int(
            connection.execute(
                "SELECT COUNT(*) FROM incidents WHERE resolved=0 AND symbol IN (?, ?)",
                (str(position["spot_symbol"]), str(position["perpetual_symbol"])),
            ).fetchone()[0]
        )
    if "open" not in states or "flat" not in states:
        raise ValueError("canary transition history is incomplete")
    if unsafe_orders or unresolved_incidents:
        raise ValueError("canary has unsafe orders or unresolved incidents")
    promoted_at = clock()
    body: dict[str, object] = {
        "version": 1,
        "approval_digest": approval["approval_digest"],
        "canary_position_id": position_id,
        "code_digest": approval["code_digest"],
        "config_digest": approval["config_digest"],
        "promoted_at": promoted_at.astimezone(UTC).isoformat(),
    }
    promotion_digest = _digest(body)
    manifest = {"promotion_digest": promotion_digest, **body}
    path = _resolve(repository_root, config.live.canary_promotion_path)
    _write_json_atomic(path, manifest)
    LedgerRepository(database).record_canary_promotion(
        promotion_digest,
        str(approval["approval_digest"]),
        position_id,
        promoted_at,
    )
    return ManifestArtifact(path, promotion_digest)


def evaluate_live_gate(
    config: AppConfig,
    repository_root: Path,
    intent: OrderIntent,
    *,
    open_position_count: int,
) -> LiveGateStatus:
    """Re-read every approval and limit condition immediately before submission."""

    risk_reducing = intent.reduce_only or (
        intent.market is MarketKind.SPOT and intent.side is Side.SELL
    )
    if risk_reducing:
        promoted = False
        approval_path = _resolve(repository_root, config.live.approval_manifest_path)
        if approval_path.exists():
            try:
                approval = _read_json(approval_path, "live approval")
                promoted = _promotion_valid(config, repository_root, approval)
            except (OSError, ValueError):
                pass
        return _gate(True, True, True, True, True, promoted, "risk-reducing owned order")
    approval_path = _resolve(repository_root, config.live.approval_manifest_path)
    if not approval_path.exists():
        return _gate(False, False, False, False, False, False, "approval manifest is absent")
    try:
        approval = _read_json(approval_path, "live approval")
    except (OSError, ValueError):
        return _gate(False, False, False, False, False, False, "approval manifest is invalid")
    approval_valid = _manifest_digest_valid(approval, "approval_digest")
    paper_passed = approval.get("paper_passed") is True and approval_valid
    code_matches = (
        approval.get("git_revision") == git_revision(repository_root)
        and approval.get("code_digest") == code_digest(repository_root)
        and is_clean_worktree(repository_root)
    )
    config_matches = approval.get("config_digest") == config_digest(config)
    promoted = _promotion_valid(config, repository_root, approval)
    limit = (
        config.strategy.max_notional_per_leg_usdt
        if promoted
        else config.live.canary_notional_per_leg_usdt
    )
    maximum_positions = (
        config.strategy.max_positions if promoted else config.live.canary_max_positions
    )
    notional = intent.quantity * intent.limit_price
    limits_passed = notional <= limit and open_position_count <= maximum_positions
    return _gate(
        paper_passed,
        approval_valid,
        code_matches,
        config_matches,
        limits_passed,
        promoted,
        None,
    )


def canary_is_promoted(config: AppConfig, repository_root: Path) -> bool:
    """Return whether a valid promotion is bound to the current live approval."""

    path = _resolve(repository_root, config.live.approval_manifest_path)
    if not path.exists():
        return False
    try:
        approval = _read_json(path, "live approval")
    except (OSError, ValueError):
        return False
    return (
        _manifest_digest_valid(approval, "approval_digest")
        and approval.get("git_revision") == git_revision(repository_root)
        and approval.get("code_digest") == code_digest(repository_root)
        and is_clean_worktree(repository_root)
        and approval.get("config_digest") == config_digest(config)
        and _promotion_valid(config, repository_root, approval)
    )


def live_approval_is_valid(config: AppConfig, repository_root: Path) -> bool:
    """Verify the current paper, manifest, code, and config approval binding."""

    path = _resolve(repository_root, config.live.approval_manifest_path)
    if not path.exists():
        return False
    try:
        approval = _read_json(path, "live approval")
    except (OSError, ValueError):
        return False
    return (
        _manifest_digest_valid(approval, "approval_digest")
        and approval.get("paper_passed") is True
        and approval.get("git_revision") == git_revision(repository_root)
        and approval.get("code_digest") == code_digest(repository_root)
        and is_clean_worktree(repository_root)
        and approval.get("config_digest") == config_digest(config)
    )


def _promotion_valid(
    config: AppConfig,
    repository_root: Path,
    approval: dict[str, object],
) -> bool:
    path = _resolve(repository_root, config.live.canary_promotion_path)
    if not path.exists():
        return False
    try:
        promotion = _read_json(path, "canary promotion")
    except (OSError, ValueError):
        return False
    return (
        _manifest_digest_valid(promotion, "promotion_digest")
        and promotion.get("approval_digest") == approval.get("approval_digest")
        and promotion.get("code_digest") == approval.get("code_digest")
        and promotion.get("config_digest") == approval.get("config_digest")
    )


def _gate(
    paper: bool,
    approval: bool,
    code: bool,
    config: bool,
    limits: bool,
    promoted: bool,
    reason: str | None,
) -> LiveGateStatus:
    return LiveGateStatus(paper, approval, code, config, limits, promoted, reason)


def _read_json(path: Path, label: str) -> dict[str, object]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"unable to read valid {label} JSON") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"{label} must be a JSON object")
    return cast(dict[str, object], raw)


def _manifest_digest_valid(payload: dict[str, object], key: str) -> bool:
    expected = payload.get(key)
    if not isinstance(expected, str):
        return False
    body = dict(payload)
    del body[key]
    return _digest(body) == expected


def _digest(payload: object) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _write_json_atomic(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def _resolve(root: Path, path: Path) -> Path:
    return path if path.is_absolute() else root / path
