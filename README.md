<div align="center">

# bStock Funding Carry Engine

**A paper-first, fail-closed carry engine for Binance bStock spot and equity perpetuals.**

[简体中文](README.zh-CN.md) · English

![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)
![License MIT](https://img.shields.io/badge/License-MIT-2F855A?style=flat-square)
![Default Paper](https://img.shields.io/badge/Default-Paper-475569?style=flat-square)
![Live Gated](https://img.shields.io/badge/Live-Fail--closed-B91C1C?style=flat-square)

</div>

> [!WARNING]
> This is experimental trading software, not a profit product. Live trading is disabled by
> default and remains blocked until strict paper evidence, manual approval, matching code and
> configuration, signed account preflight, and canary limits all pass.

## Why this project exists

The engine looks for a matched carry position on Binance:

- buy a bStock spot asset such as `TSLAB/USDT`;
- short the corresponding USDT-settled equity perpetual such as `TSLA/USDT:USDT`;
- collect positive short-side funding only when the forecast remains profitable after every
  modeled cost;
- keep the bStock in the Portfolio Margin account, but value it internally only after an official
  collateral-rate read and an additional 50% internal haircut.

It discovers pairs dynamically from active exchange metadata. A spot base ending in `B` is mapped
to a perpetual with the suffix removed; cross-market types are excluded and the two prices must
pass a broad parity check before the pair is treated as a bStock candidate. Both legs must then
pass exchange-rule, depth, history, and freshness checks. Availability and jurisdiction
eligibility can change—review the current
[Binance bStocks guide](https://www.binance.com/en/academy/articles/what-are-bstocks-a-guide-to-tokenized-stocks-on-binance),
[equity perpetual guide](https://www.binance.com/en/academy/articles/how-to-trade-stock-perpetual-contracts-on-binance),
and [API catalog](https://developers.binance.com/en/docs/catalog) before use.

## Strategy flow

```mermaid
flowchart LR
    A["Discover active XYZB/USDT spot"] --> B["Match XYZ/USDT equity perpetual"]
    B --> C["Validate rules, freshness, depth, and history"]
    C --> D["Forecast next 24h funding"]
    D --> E["Deduct fees, impact, exit reserve, and basis risk"]
    E --> F{"Net profit > 0 and edge >= 10 bps?"}
    F -- No --> G["Record rejection"]
    F -- Yes --> H["Rank expected net USDT; select up to Top 3"]
    H --> I["Buy spot first"]
    I --> J["Short only the actual spot fill"]
    J --> K["Monitor uniMMR, edge, funding, and hedge health"]
    K --> L{"Two healthy exit confirmations or risk exit?"}
    L -- No --> K
    L -- Yes --> M["Close perpetual first, then spot"]
```

## Hard safety envelope

Configuration may make these limits stricter, never looser.

| Control | Hard behavior |
|---|---|
| Per-leg normal cap | 500 USDT |
| Concurrent positions | Top 3 |
| Perpetual leverage | 2× maximum; set and read back before entry |
| Internal collateral | official rate × 50%; missing, zero, stale, or invalid rate becomes zero |
| Entry threshold | positive expected net profit and at least 10 bps after costs |
| Market-data age | 10 seconds maximum |
| One-leg deadline | 5 seconds; one bounded hedge retry, then rollback |
| Hedge mismatch | 0.5% maximum, with one quantity-step tolerance |
| Paper acceptance | 72 continuous hours, 3 cycles, 6 funding settlements, and every strict check |
| First live canary | 1 position, 100 USDT per leg |

Account-wide `uniMMR` policy is deterministic:

| Internal tier | Action |
|---|---|
| `uniMMR >= 3.0` | normal operation, subject to all other gates |
| `2.5 <= uniMMR < 3.0` | freeze new entries |
| `2.0 < uniMMR < 2.5` | reduce owned positions from lowest expected edge |
| `uniMMR <= 2.0` or exchange emergency event | priority exit of strategy-owned positions |

The engine never proposes changes to foreign positions. A pre-existing target-symbol position
blocks a new entry.

## Five-minute paper start

Requirements: Python 3.11 or newer and network access to Binance public market-data endpoints.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
cp config/config.example.yaml config/config.yaml
bstock-funding-carry scan --config config/config.yaml --json
bstock-funding-carry run --config config/config.yaml --mode paper --once
bstock-funding-carry status --config config/config.yaml
```

`scan` is public-data only. `run --mode paper` uses the same state machine as live execution but
fills IOC orders against current order-book depth with configured latency and additional
slippage. It does not require API credentials.

For continuous evidence collection:

```bash
bstock-funding-carry run --config config/config.yaml --mode paper
```

Stop with `Ctrl-C`. Run only one process per database. If non-terminal state is already present,
startup fails closed and asks the operator to inspect `status` instead of risking duplicate
orders.

## Configuration

The loader reads YAML first, then only the approved environment overrides. Numeric financial
values are written as quoted decimals in YAML.

<details>
<summary><strong>Configuration reference</strong></summary>

| Key | Public default | Meaning |
|---|---:|---|
| `run_mode` | `paper` | `paper` or `live`; the `run` command supplies the selected mode |
| `database_path` | `data/bstock_funding_carry.db` | SQLite audit ledger |
| `report_directory` | `reports` | generated Markdown and JSON reports |
| `strategy.scan_interval_seconds` | `60` | minimum interval between scans |
| `strategy.market_data_max_age_seconds` | `10` | maximum accepted data age |
| `strategy.target_notional_usdt` | `100` | requested notional per leg |
| `strategy.capital_budget_usdt` | `1500` | explicit total strategy budget |
| `strategy.max_positions` | `3` | concurrent paired positions |
| `strategy.max_notional_per_leg_usdt` | `500` | normal per-leg cap |
| `strategy.min_net_edge_bps` | `10` | minimum cost-complete edge |
| `strategy.funding_history_size` | `21` | finalized settlements in forecast history |
| `strategy.funding_half_life_settlements` | `3` | decay used by weighted median |
| `strategy.basis_history_days` | `14` | hourly basis lookback |
| `strategy.live_minimum_basis_history_days` | `7` | minimum complete basis history for live |
| `strategy.exit_slippage_floor_bps` | `5` | minimum reserved exit slippage |
| `risk.max_perpetual_leverage` | `2` | hard leverage cap |
| `risk.internal_collateral_multiplier` | `0.50` | extra multiplier after official haircut |
| `risk.entry_uni_mmr` | `3.0` | entry threshold |
| `risk.freeze_uni_mmr` | `2.5` | freeze/reduction target |
| `risk.emergency_uni_mmr` | `2.0` | emergency threshold |
| `risk.max_hedge_mismatch_ratio` | `0.005` | final paired mismatch limit |
| `risk.max_one_leg_seconds` | `5` | maximum one-sided exposure |
| `execution.max_slippage_bps` | `20` | IOC price-protection envelope |
| `execution.paper_extra_slippage_bps` | `2` | additional paper fill penalty |
| `execution.paper_latency_ms` | `250` | paper execution latency |
| `execution.hedge_retry_count` | `1` | bounded hedge completion retries |
| `live.enabled` | `false` | explicit live configuration switch |
| `live.capital_budget_usdt` | `0` | explicit live budget; zero disables live |
| `live.approval_manifest_path` | `data/live-approval.json` | manual approval manifest |
| `live.canary_promotion_path` | `data/live-promotion.json` | manual promotion manifest |
| `live.canary_max_positions` | `1` | pre-promotion position limit |
| `live.canary_notional_per_leg_usdt` | `100` | pre-promotion per-leg cap |
| `notifications.wecom_enabled` | `false` | Enterprise WeChat notifications |

</details>

Environment variables are never stored in YAML:

| Variable | Used for |
|---|---|
| `BINANCE_API_KEY` | signed Portfolio Margin access |
| `BINANCE_API_SECRET` | signing; redacted from representations and errors |
| `WECOM_WEBHOOK_URL` | optional Enterprise WeChat bot |
| `RUN_MODE` | explicit process-level `paper` or `live` override |

The package deliberately does not auto-load `.env`. Export variables through your process
manager, shell, or secret store. Never commit a populated `.env` file.

## Expected-net-edge model

Entries are ranked by expected net USDT, then net basis points, then notional liquidity. The
24-hour estimate is:

```text
forecast funding income
- spot and perpetual entry fees
- reserved spot and perpetual exit fees
- executable entry price impact
- current opposite-side exit impact (minimum 5 bps reserve)
- 95th-percentile adverse overlapping 24h basis move
= expected next-24h net profit
```

The nearest funding observation is used only for the nearest settlement. Later settlements use
an exponentially weighted median of up to 21 finalized observations, so one spike cannot be
copied into the whole horizon. Negative observations are preserved.

The credential-free fallback fee schedule is intentionally conservative: 10 bps spot taker and
5 bps perpetual taker. Account-specific fee discovery is not claimed as verified; adjust the
implementation only after validating your tier and preserving the cost-complete tests.

## Entry, hedge, and exit behavior

Entry is spot-first. The engine persists an order intent before submission, sends a protected IOC
spot order with `NO_SIDE_EFFECT` (automatic borrowing disabled), and shorts only the actual spot
fill. It permits one hedge-completion attempt. An incomplete hedge, excessive mismatch, or a
five-second deadline breach triggers rollback.

Normal exit is derivative-first: buy back the perpetual with `reduceOnly`, then sell the spot.
This leaves temporary long spot exposure instead of an unintended naked short if the second close
is delayed.

A normal exit needs two consecutive healthy checks where expected next-24-hour net profit is at or
below zero. A negative nearest-funding forecast also needs two healthy checks, then receives
priority before settlement. Stale or failed checks reset confirmation; risk exits bypass it.

## Strict paper acceptance

Generate the paired Markdown and JSON report with:

```bash
bstock-funding-carry report --config config/config.yaml
```

The command returns a non-zero exit code until every condition passes:

1. at least 72 continuous healthy hours with no oversized heartbeat gap;
2. at least three complete open-to-flat cycles;
3. at least six finalized funding records;
4. positive aggregate net P&L after execution prices, fees, and funding;
5. zero unresolved one-leg incidents above five seconds;
6. zero unresolved state, idempotency, recovery, or unknown-order incidents;
7. all forced normal/freeze/reduce/emergency risk scenarios pass.

See the sanitized, intentionally failing format example in
[`docs/examples/acceptance-report.example.md`](docs/examples/acceptance-report.example.md) and its
matching [`JSON artifact`](docs/examples/acceptance-report.example.json). Example artifacts are
not valid live approvals.

## Live double lock and canary

Live use requires all of the following—not merely API keys:

1. edit a private config so `live.enabled: true` and `live.capital_budget_usdt > 0`;
2. complete a strict paper `PASS` report;
3. manually bind that report to a clean Git revision, the actual source digest, and the
   non-secret config digest;
4. use a Portfolio Margin API key with only the required read/trade permissions and no withdrawal
   permission;
5. pass signed account, collateral-rate, leverage, database, stream-capability, and foreign-position
   preflight;
6. remain inside one-position/100-USDT canary limits until manual promotion.

```bash
export BINANCE_API_KEY='...'
export BINANCE_API_SECRET='...'

bstock-funding-carry approve-live \
  --config config/private-live.yaml \
  --report reports/acceptance-<timestamp>-<digest>.json

bstock-funding-carry run \
  --config config/private-live.yaml \
  --mode live
```

`approve-live` rejects a failing or modified report, any tracked worktree edit, and any source,
config, or Git revision mismatch. The first clean canary round trip does not auto-promote:

```bash
bstock-funding-carry promote-live \
  --config config/private-live.yaml \
  --position-id live-<underlying>-<id>
```

Promotion verifies an open-to-flat transition history, no unknown/rejected order, no unresolved
symbol incident, and the same approval/config binding. Risk-reducing owned exits remain available
even when an entry approval becomes stale.

## CLI reference

| Command | Purpose | Credentials |
|---|---|---|
| `scan` | discover and rank public candidates | no |
| `run --mode paper` | simulate scheduled paired execution | no |
| `status` | inspect database integrity and recovery counts | no |
| `report` | generate strict Markdown/JSON acceptance artifacts | no |
| `approve-live --report ...` | manually bind a paper PASS | no signed exchange call |
| `promote-live --position-id ...` | manually lift canary overlay after a clean cycle | no signed exchange call |
| `run --mode live` | signed, gate-checked execution | yes |

Use `bstock-funding-carry <command> --help` for exact options.

## Architecture and audit trail

```text
src/bstock_funding_carry/
├── binance/      public data, signed PAPI adapter, Portfolio Margin stream
├── strategy/     pair discovery, funding forecast, expected-net-edge model
├── risk/         collateral haircut, account tiers, stressed entry checks
├── engine/       Top 3 allocation, runner, state machine, paired execution
├── brokers/      identical paper/live IOC interface and live gates
├── storage/      versioned transactional SQLite ledger
├── reporting/    strict acceptance, digests, approval, canary promotion
└── notify/       bounded secret-safe Enterprise WeChat delivery
```

SQLite records decisions, heartbeats, state transitions, order intents, exchange results, fills,
funding, risk snapshots, incidents, reports, approvals, and promotions. Client order IDs are unique;
events are idempotent; intents are committed before exchange submission. A POST timeout is
`UNKNOWN` and must be reconciled by client order ID before any retry.

User-stream capability is provided through the CCXT Pro package included with CCXT. Stream errors
mark health degraded and freeze new entries; REST reconciliation and owned risk exits remain in
scope. Binance also documents Portfolio Margin
[`riskLevelChange`](https://developers.binance.com/legacy-docs/derivatives/portfolio-margin/user-data-streams/Event-riskLevelChange)
events, which the project normalizes for emergency policy input.

## Recovery boundaries

The ledger exposes unknown-order and non-terminal-position recovery queries. Within a running
process, partial fills, one retry, rollback, duplicate event suppression, and explicit recovery
states are automated. On startup, the public CLI deliberately refuses to submit new orders when it
finds unresolved local state; inspect the ledger and reconcile the exchange by client order ID
before restarting. Automatic cross-process takeover is not claimed.

Do not edit the SQLite database to force a PASS or approval. Approval digests bind the immutable
report, clean Git revision, actual source digest, and strategy-relevant configuration.

## Verification status

| Check | Status in this public repository |
|---|---|
| Unit, fault, lint, strict typing, package build | **VERIFIED 2026-07-17**: Ruff, strict MyPy, 101 tests, sdist, and wheel passed locally |
| Credential-free public scan | **VERIFIED 2026-07-17**: 38 suffix mappings; `AR` and `B` false suffix matches rejected by price parity; no entry at the observed cost-complete edge; freshness can change the final candidate count |
| Signed Portfolio Margin read-only preflight | **UNVERIFIED** |
| Account-specific bStock collateral eligibility/rate | **UNVERIFIED** |
| Continuous 72-hour strict paper gate | **UNVERIFIED** |
| First live canary and promotion | **UNVERIFIED** |

No account-specific item becomes verified merely because the code or unit tests pass.

## Development

```bash
python -m pip install -e '.[dev]'
ruff check .
mypy src
pytest
python -m build
git diff --check
```

Tests use public fixtures and fakes only; they never send live orders. See
[`CONTRIBUTING.md`](CONTRIBUTING.md), [`SECURITY.md`](SECURITY.md), and the implementation
[`design`](docs/superpowers/specs/2026-07-17-bstock-funding-carry-engine-design.md).

## Security

- Keep API keys and webhook URLs outside Git; tracked examples contain names only.
- Disable withdrawals on trading keys and use the narrowest account permissions available.
- Treat logs, reports, SQLite databases, approval manifests, and screenshots as account-sensitive.
- Revoke and rotate a key immediately if exposure is suspected.
- Review current Binance API/product documentation before deployment because endpoints, symbols,
  leverage tiers, collateral rates, and regional eligibility can change.

Report vulnerabilities privately using the process in [`SECURITY.md`](SECURITY.md).

## License and disclaimer

Released under the [MIT License](LICENSE).

This software is provided “as is,” without warranty. It does not guarantee profit, delta
neutrality, liquidity, funding income, collateral eligibility, order execution, or protection from
liquidation. bStocks are not the same as direct share ownership, and equity perpetuals, tokenized
securities, leverage, corporate actions, basis moves, oracle behavior, exchange outages, and
jurisdiction restrictions can cause substantial or total loss. You are solely responsible for
legal eligibility, tax treatment, exchange terms, credentials, configuration, monitoring, and all
trading outcomes.
