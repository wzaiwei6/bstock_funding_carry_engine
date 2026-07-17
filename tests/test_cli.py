import json
from datetime import UTC, datetime
from pathlib import Path

from bstock_funding_carry import cli
from bstock_funding_carry.engine.runner import CandidateScan

NOW = datetime(2026, 7, 17, tzinfo=UTC)


class EmptyScanner:
    def scan(self) -> CandidateScan:
        return CandidateScan((), 0, True, (), NOW)


def write_config(tmp_path: Path) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(
        "\n".join(
            (
                "run_mode: paper",
                f"database_path: {tmp_path / 'ledger.db'}",
                f"report_directory: {tmp_path / 'reports'}",
                "strategy: {}",
                "risk: {}",
                "execution: {}",
                "live: {}",
                "notifications: {}",
            )
        ),
        encoding="utf-8",
    )
    return path


def test_help_exposes_all_public_commands(capsys: object) -> None:
    parser = cli.build_parser()
    help_text = parser.format_help()
    for command in ("scan", "run", "status", "report", "approve-live", "promote-live"):
        assert command in help_text


def test_public_scan_prints_machine_readable_result(
    tmp_path: Path,
    monkeypatch: object,
    capsys: object,
) -> None:
    monkeypatch.setattr(cli, "_build_market_data", lambda: object())  # type: ignore[attr-defined]
    monkeypatch.setattr(  # type: ignore[attr-defined]
        cli,
        "_build_scanner",
        lambda config, market_data: EmptyScanner(),
    )
    code = cli.main(("scan", "--config", str(write_config(tmp_path)), "--json"))
    output = capsys.readouterr().out  # type: ignore[attr-defined]
    assert code == 0
    assert json.loads(output)["healthy"] is True


def test_status_initializes_and_reads_local_ledger(tmp_path: Path, capsys: object) -> None:
    code = cli.main(("status", "--config", str(write_config(tmp_path)), "--json"))
    output = capsys.readouterr().out  # type: ignore[attr-defined]
    assert code == 0
    assert json.loads(output)["database_integrity"] is True


def test_live_mode_is_disabled_by_public_configuration(tmp_path: Path, capsys: object) -> None:
    code = cli.main(("run", "--mode", "live", "--config", str(write_config(tmp_path)), "--once"))
    error = capsys.readouterr().err  # type: ignore[attr-defined]
    assert code == 2
    assert "live run mode requires" in error
