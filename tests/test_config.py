from pathlib import Path

import pytest

from bstock_funding_carry.config import BinanceCredentials, load_config
from bstock_funding_carry.models import RunMode


def write_config(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_example_config_loads_in_paper_mode() -> None:
    config = load_config("config/config.example.yaml", environ={})
    assert config.run_mode is RunMode.PAPER
    assert config.strategy.max_positions == 3
    assert config.live.enabled is False
    assert config.live.capital_budget_usdt == 0


def test_environment_can_select_live_only_with_all_gates(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        """
run_mode: paper
strategy:
  capital_budget_usdt: "500"
live:
  enabled: true
  capital_budget_usdt: "100"
""",
    )
    config = load_config(
        path,
        environ={
            "RUN_MODE": "live",
            "BINANCE_API_KEY": "key",
            "BINANCE_API_SECRET": "secret",
        },
    )
    assert config.run_mode is RunMode.LIVE
    assert config.credentials.configured


def test_live_requires_credentials(tmp_path: Path) -> None:
    path = write_config(
        tmp_path,
        """
run_mode: live
strategy:
  capital_budget_usdt: "500"
live:
  enabled: true
  capital_budget_usdt: "100"
""",
    )
    with pytest.raises(ValueError, match="credentials"):
        load_config(path, environ={})


@pytest.mark.parametrize(
    ("section", "body", "message"),
    [
        ("strategy", 'max_positions: 4', "max positions"),
        ("strategy", 'max_notional_per_leg_usdt: "501"', "max notional"),
        ("strategy", 'min_net_edge_bps: "9.99"', "min net edge"),
        ("risk", "max_perpetual_leverage: 3", "perpetual leverage"),
        ("risk", 'internal_collateral_multiplier: "0.51"', "collateral multiplier"),
        ("risk", "max_one_leg_seconds: 6", "one-leg seconds"),
        ("live", 'canary_notional_per_leg_usdt: "101"', "canary notional"),
    ],
)
def test_hard_caps_cannot_be_loosened(
    tmp_path: Path,
    section: str,
    body: str,
    message: str,
) -> None:
    path = write_config(tmp_path, f"{section}:\n  {body}\n")
    with pytest.raises(ValueError, match=message):
        load_config(path, environ={})


def test_unknown_configuration_key_is_rejected(tmp_path: Path) -> None:
    path = write_config(tmp_path, "strategy:\n  magic_profit: true\n")
    with pytest.raises(ValueError, match="unknown strategy"):
        load_config(path, environ={})


def test_credentials_never_show_secret_values() -> None:
    credentials = BinanceCredentials(api_key="public", api_secret="private")
    rendered = repr(credentials)
    assert "public" not in rendered
    assert "private" not in rendered
    assert "redacted" in rendered

