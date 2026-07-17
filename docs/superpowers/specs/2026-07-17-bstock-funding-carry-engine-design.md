# bStock Funding Carry Engine Design

**Date:** 2026-07-17

**Status:** Approved design, pending implementation plan

**Project:** `bstock_funding_carry_engine`

## 1. Purpose

Build an independent, open-source Python trading engine for a Binance Portfolio Margin account. The strategy buys a Binance bStock spot instrument and shorts the corresponding USDⓈ-M equity perpetual to collect positive funding while keeping directional exposure close to neutral.

The first release prioritizes risk containment, observable execution, paper validation, and recovery over capital efficiency. It must not reuse secrets or modify the existing projects in the parent workspace.

This software is not investment advice and must ship with an explicit risk disclaimer.

## 2. Confirmed Product Decisions

- Use a new standalone repository rather than retrofitting an existing engine.
- Use one Binance Portfolio Margin account for the spot and perpetual legs.
- Discover eligible bStock/perpetual pairs dynamically; do not hard-code a static universe.
- Maximum normal live notional is 500 USDT per leg per symbol.
- Maximum normal concurrency is three paired positions: at most 1,500 USDT spot plus 1,500 USDT perpetual gross notional.
- Perpetual leverage must be set to and verified at no more than 2x.
- Rank entry candidates by expected 24-hour net profit in USDT.
- Enter only when all modeled costs and basis risk have been deducted and at least 10 basis points of net safety edge remain.
- Exit when expected next-24-hour net profit is non-positive on two consecutive healthy checks.
- If the next projected funding rate is negative on two consecutive healthy checks, exit immediately with priority before that settlement.
- Default scan interval is 60 seconds, so the two exit confirmations are normally at least 60 seconds apart. Missing or stale data does not count as a confirmation.
- Paper validation must run for at least 72 hours and also satisfy every strict acceptance criterion in this document.
- Live mode is never enabled automatically.
- Read Binance's actual collateral rate for each bStock, then apply another 50% internal haircut.
- Treat a missing, zero, stale, or failed collateral-rate response as zero internal collateral value.
- First live rollout is a canary limited to one position and 100 USDT per leg. Normal limits require a clean canary round trip and a second manual configuration change.

## 3. Scope

### 3.1 In Scope

- Public spot and USDⓈ-M market-data collection.
- Dynamic bStock/perpetual pair discovery.
- Funding history and current funding observation collection.
- Conservative 24-hour funding and cost estimation.
- Portfolio Margin account, balance, collateral, order, position, and user-stream access through Binance PAPI.
- Paper and live execution brokers behind the same interface.
- Multi-symbol state machines coordinated by one global portfolio manager.
- SQLite persistence, recovery, structured logs, enterprise WeChat notifications, Markdown/JSON reports, and a CLI.
- Open-source repository hygiene, MIT license, safe example configuration, tests, and documentation.

### 3.2 Out of Scope for V1

- Other exchanges, brokers, asset classes, or arbitrage directions.
- Borrowing bStock or opening a spot short.
- Automatic USDT borrowing or automatic asset borrowing.
- Web dashboard, mobile application, task queue, or external database.
- Automatic live activation, automatic capital-limit increases, or management of positions created by another strategy or a human.
- Sector classification, correlation optimization, or portfolio optimization beyond the fixed Top 3 rule.

## 4. Repository and Package Architecture

The repository will use a `src` layout and Python 3.11 or newer.

```text
bstock_funding_carry_engine/
├── src/bstock_funding_carry/
│   ├── cli.py
│   ├── config.py
│   ├── models.py
│   ├── binance/
│   │   ├── market_data.py
│   │   ├── portfolio_client.py
│   │   └── user_stream.py
│   ├── strategy/
│   │   ├── universe.py
│   │   ├── funding_forecast.py
│   │   └── edge_model.py
│   ├── engine/
│   │   ├── state_machine.py
│   │   ├── portfolio_manager.py
│   │   └── order_executor.py
│   ├── brokers/
│   │   ├── base.py
│   │   ├── paper.py
│   │   └── live.py
│   ├── risk/
│   │   ├── collateral.py
│   │   └── manager.py
│   ├── storage/
│   │   ├── database.py
│   │   └── repositories.py
│   ├── reporting/
│   │   ├── acceptance.py
│   │   └── report.py
│   └── notify/wecom.py
├── tests/
├── config/config.example.yaml
├── docs/
├── pyproject.toml
├── .env.example
├── .gitignore
├── LICENSE
├── SECURITY.md
└── README.md
```

Core boundaries:

- `market_data` reads public exchange state and never places orders.
- `portfolio_client` owns signed PAPI requests and returns typed domain objects.
- `strategy` produces candidates and exit decisions without side effects.
- `risk` decides whether an action is permitted and has no order-placement capability.
- `brokers` implement paper or live execution through one typed protocol.
- `state_machine` controls one symbol; `portfolio_manager` enforces global limits.
- `storage` is the durable source of local strategy intent and audit records.
- `reporting` reads persisted events and never mutates trading state.

V1 production dependencies are limited to `ccxt` and `PyYAML`. SQLite, HTTP notification delivery, hashing, decimal arithmetic, and dataclasses use the Python standard library. Development dependencies are `pytest`, `ruff`, `mypy`, and `build`.

## 5. Market Universe and Data Flow

At startup and periodically thereafter, the universe service:

1. Reads Binance spot and USDⓈ-M exchange metadata.
2. Finds spot base assets ending in `B` and maps `XYZBUSDT` spot to `XYZUSDT` perpetual.
3. Requires both legs to be trading and validates tick size, quantity step, minimum notional, and supported order types.
4. Requires the spot symbol to be buyable in the Portfolio Margin environment and the perpetual to be shortable.
5. Reads live order books at the intended notional, funding observations, funding history, and basis history.
6. Labels instruments with insufficient history as paper-only rather than silently assigning a low risk reserve.

No discovered pair is trusted solely because of its name. A candidate must pass metadata, account, and live-order-rule validation.

Market and account snapshots include an exchange timestamp, receive timestamp, and expiry. A stale snapshot cannot authorize a new order. The default market-data freshness limit is 10 seconds and is configurable only within the reviewed risk configuration.

## 6. Funding Forecast and Net-Edge Model

The engine forecasts all funding settlements whose timestamps fall within the next 24 hours. It reads the settlement interval dynamically.

Initial forecasting method:

- Use the latest exchange funding observation for the nearest settlement.
- Use an exponentially weighted median of the most recent 21 finalized settlements for later settlements in the 24-hour window, with a three-settlement half-life.
- Preserve negative observations; never floor a negative forecast to zero.
- Limit a one-off high observation to the nearest settlement so it cannot inflate all later forecasts.
- Record the inputs and output of every forecast for later evaluation.

The expected net edge is:

```text
projected funding receipts
- spot entry fee
- perpetual entry fee
- reserved spot exit fee
- reserved perpetual exit fee
- executable entry spread and book impact
- reserved exit slippage
- adverse basis-movement reserve
```

Fee rates come from the account when available. A missing account fee uses a more conservative configured fallback and produces a warning.

The basis reserve uses rolling spot/perpetual basis history. The initial implementation uses 14 days of hourly samples and the 95th percentile adverse overlapping 24-hour basis change. A live candidate requires at least seven complete days of valid overlapping history; otherwise it remains paper-only. The exit-slippage reserve is the greater of current opposite-side book impact and a configured 5-basis-point floor.

Entry eligibility requires:

- Expected 24-hour net edge of at least 10 basis points after all deductions.
- Positive expected net profit in USDT.
- Sufficient live depth for both legs at the intended size.
- Passing account, collateral, leverage, stress, and conflict checks.
- An available position slot.

Eligible symbols are ranked by expected net profit in USDT, then net basis points, then liquidity. Existing positions are not rotated merely because another symbol enters the Top 3; they leave only through explicit exit or risk rules.

## 7. Position State Machine and Execution

Each symbol has an independent state machine:

```text
FLAT
  -> ENTRY_QUEUED
  -> OPENING_SPOT
  -> HEDGING_PERPETUAL
  -> OPEN
  -> EXIT_PENDING
  -> CLOSING_PERPETUAL
  -> CLOSING_SPOT
  -> FLAT
```

Any inconsistent or unknown state moves to `RECOVERY_REQUIRED`. That state blocks new orders and permits only reconciliation, reduction, rollback, or closure.

### 7.1 Entry

1. Revalidate market data, net edge, account risk, portfolio limit, and target-symbol conflicts immediately before order placement.
2. Buy the less-liquid bStock leg first with a marketable IOC limit order bounded by the configured maximum slippage.
3. If spot fills zero, cancel entry.
4. If spot partially fills, hedge only the actual filled spot notional after exchange precision rounding.
5. Short the perpetual using a bounded marketable IOC limit order.
6. Permit one immediate hedge completion attempt for a partial perpetual fill.
7. If the hedge remains incomplete, cancel open orders and sell the unmatched spot exposure.

The completed pair must have no more than 0.5% notional mismatch, except for a residual below one minimum exchange quantity step. A one-sided exposure older than five seconds is a severe incident: the engine attempts immediate rollback, records a gate failure, and alerts the operator.

### 7.2 Exit

Normal exit closes the perpetual first, then sells spot. This removes derivative liquidation exposure first and leaves a temporary long spot position rather than a naked short if the second leg is delayed.

Normal profitability exit triggers when expected next-24-hour net profit is at or below zero on two consecutive healthy 60-second checks. A negative nearest-funding forecast on two consecutive healthy checks triggers an immediate priority exit rather than waiting for settlement.

Risk exits can bypass profitability confirmation.

### 7.3 Idempotency and Recovery

- Every intent and order has a deterministic unique client order ID.
- Persist intent before sending an order and persist every response and fill.
- A timed-out order is `UNKNOWN`, not failed; query it by client order ID before any retry.
- Use the user data stream for primary fill updates and REST reconciliation as fallback.
- On startup, compare SQLite intent with actual balances, open orders, and perpetual positions before enabling new entries.
- A conflicting manual or foreign-strategy position is not adopted or modified.

## 8. Portfolio Margin and Risk Model

The internal bStock collateral value is:

```text
quantity × mark price × Binance collateralRate × 50%
```

A missing, zero, stale, or failed collateral-rate read produces zero internal collateral value. The engine immediately freezes new entries and recomputes existing risk. It reduces only this strategy's positions if required to restore internal limits.

The project does not assume that every bStock has a non-zero collateral rate. This remains unverified for the user's real account until a signed read-only preflight succeeds with valid Portfolio Margin permissions.

The strategy requires an explicit capital budget and never treats all account buying power as its budget. It does not borrow USDT or bStock in V1.

Internal `uniMMR` rules:

- `uniMMR >= 3.0`: entry evaluation is allowed.
- `2.5 <= uniMMR < 3.0`: freeze entries.
- `2.0 < uniMMR < 2.5`: exit strategy positions from lowest expected edge upward until at least 2.5 is restored.
- `uniMMR <= 2.0`, `MARGIN_CALL`, `REDUCE_ONLY`, or `FORCE_LIQUIDATION`: emergency-close every position owned by this strategy.

These are internal conservative controls, not representations of Binance liquidation thresholds.

Every entry must also pass a pre-trade stress calculation that:

- Values the candidate bStock collateral at zero.
- Applies the historical extreme adverse basis shock.
- Includes entry fees and reserved exit costs.
- Requires stressed internal risk ratio to remain at least 3.0.

The engine sets target-symbol UM leverage to 2x and verifies the exchange response before entry. It refuses to change leverage or trade when a pre-existing target-symbol position is present.

## 9. Paper Broker and Acceptance Gate

Paper mode consumes live exchange data but never calls a trade endpoint. It:

- Walks the real order book for the intended quantity.
- Applies configurable latency and an additional conservative slippage reserve.
- Simulates partial fills, hedge timing, order expiry, and rollback through the same state machine.
- Books funding only after the real settlement timestamp using the finalized published rate.
- Separately records funding, fees, spread, slippage, basis P&L, and total net P&L.

Paper acceptance is `PASS` only when all conditions are true:

- At least 72 continuous hours of valid operation.
- At least three complete open-to-close cycles.
- At least six finalized funding settlement records across managed positions.
- Positive aggregate net P&L after every modeled cost.
- No unresolved one-sided exposure longer than five seconds.
- No unresolved state mismatch, duplicate order, or recovery incident.
- All forced risk scenarios pass.

If elapsed time reaches 72 hours without enough cycles or settlements, paper mode continues. It never weakens the criteria.

The acceptance report is emitted as Markdown and JSON and includes:

- Candidate and rejection history.
- Expected versus simulated result for each trade.
- Funding, fee, slippage, spread, and basis attribution.
- Maximum drawdown and minimum risk ratio.
- Partial fills, rollbacks, data/API failures, and one-sided exposure duration.
- Acceptance checks with explicit PASS/FAIL reasons.
- Git revision, normalized non-secret configuration digest, report digest, and data window.

## 10. Live Approval and Canary

Live mode requires both:

1. `RUN_MODE=live` in the process environment.
2. A manual `approve-live` command referring to a passing report digest.

The approval manifest binds the report digest, Git revision, and normalized risk/strategy configuration digest. A code revision or relevant configuration change invalidates it. The system never writes live approval on its own.

First live activation is forced into canary limits of one position and 100 USDT per leg. A clean completed round trip is necessary but does not automatically increase limits. The operator must run `promote-live` to remove the canary overlay. That command verifies the completed canary cycle and records a second manual approval without altering the already validated strategy configuration. Normal limits remain capped at three positions and 500 USDT per leg.

## 11. Persistence and Observability

SQLite stores at minimum:

- Market and funding observations used in decisions.
- Candidate decisions and rejection reasons.
- Position state transitions.
- Order intents, exchange order IDs, client order IDs, responses, and fills.
- Paper/live funding and P&L ledger entries.
- Risk snapshots, incidents, approvals, and report metadata.

Writes use transactions so an order intent cannot be partially persisted. Logs are structured, timestamped in UTC, and redact API keys, signatures, secrets, and webhook URLs.

The CLI provides:

```text
scan
run --mode paper
status
report
approve-live
promote-live
run --mode live
```

Enterprise WeChat notifications cover startup/preflight failure, entry, exit, partial fill, rollback, recovery state, risk-tier change, live approval invalidation, and acceptance result. Notification failure is recorded and retried but never blocks a required risk exit.

## 12. Error Handling

- Transient network, public-data, and rate-limit errors use bounded exponential backoff with jitter.
- Order POST timeouts are treated as unknown execution outcomes and reconciled before retry.
- Authentication, permission, signing, Portfolio Margin eligibility, and invalid-collateral errors block entry and raise an operator alert.
- Stale market or account data blocks entry but does not disable safe reconciliation or risk exit.
- Repeated user-stream disconnection falls back to REST reconciliation and freezes entry until the stream is healthy.
- Exchange rule changes invalidate cached sizing and require metadata refresh.
- An unavailable exchange leg triggers rollback rather than leaving a deliberate directional position.

Startup preflight validates server time, API permissions, Portfolio Margin account access, balances, collateral rates, user data stream, instrument filters, leverage, foreign positions, database integrity, and live approval state.

## 13. Testing and Verification

Unit tests cover:

- Pair mapping and universe eligibility.
- Decimal sizing, filters, rounding, and minimum notional.
- Funding forecast, fee/slippage/basis deductions, and candidate ranking.
- Top 3 enforcement and existing-position retention.
- Collateral haircut and every fail-closed branch.
- Profitability double confirmation and negative-funding priority exit.
- All state transitions and invalid transitions.

Fault and state-machine tests cover zero fills, partial spot fills, partial hedge fills, hedge retry failure, five-second exposure, duplicate events, POST timeout, crash after each persisted transition, restart reconciliation, and manual-position conflict.

Integration tests use recorded or synthetic Binance payloads and fake brokers; they never send live orders. A public-data paper smoke test validates discovery and one scan cycle without credentials.

Required local verification after implementation:

```bash
ruff check .
mypy src
pytest
python -m build
```

A signed read-only Portfolio Margin preflight and live canary cannot be claimed as verified without the user's valid account permissions. Reports must label these checks `UNVERIFIED` until they actually run.

## 14. Open-Source and Security Requirements

- MIT license.
- No API key, secret, webhook, account ID, position, or local database in Git history.
- `.env.example` contains names and explanations only.
- `.gitignore` excludes `.env`, SQLite files, logs, reports containing account data, build artifacts, and virtual environments.
- `SECURITY.md` explains private vulnerability reporting and credential revocation.
- README clearly separates paper operation, live prerequisites, risks, and unverified account-specific behavior.
- Live mode remains disabled in the public default configuration.
- CI runs lint, type checking, tests, and package build without credentials.
- Public documentation must not claim guaranteed profit, guaranteed delta neutrality, or guaranteed bStock collateral eligibility.

### 14.1 Public README Experience

The repository ships an English-first `README.md` and a structurally equivalent Chinese `README.zh-CN.md`. Each document links to the other at the top. The English README is the default GitHub landing page so international and Chinese users can both evaluate and operate the project.

Both READMEs use the same product-entry structure:

1. Centered project title, concise positioning, and language switch.
2. Restrained badges for real static facts such as Python version, MIT license, paper-first default, and gated live mode.
3. A plain-language explanation of the bStock spot-long and equity-perpetual-short carry strategy.
4. One Mermaid flow diagram covering discovery, net-edge ranking, Top 3 selection, paired execution, monitoring, and exit.
5. A risk-parameter table showing the 500 USDT per-leg cap, Top 3 concurrency, 2x perpetual leverage, extra 50% collateral haircut, 72-hour paper gate, and 100 USDT canary.
6. Installation and a five-minute paper-mode quick start.
7. Configuration and environment-variable reference with secret-safe examples.
8. CLI command reference.
9. Expected-net-edge methodology and cost deductions.
10. Paper acceptance rules and links to generated report examples.
11. Live double lock, canary, and manual promotion workflow.
12. Architecture, SQLite audit trail, idempotency, and recovery behavior.
13. Development, verification, contribution, security, license, and risk-disclaimer sections.

The visual style is professional and restrained: clear hierarchy, short paragraphs, compact tables, one Mermaid diagram, and collapsible advanced configuration where useful. It does not rely on decorative emoji or excessive badges.

Installation commands, configuration keys, CLI examples, and output samples are added only after they have been verified against the implemented package. The README must not contain fabricated returns, screenshots, stars, CI status, or account output. Account-specific checks that have not actually run are labeled `UNVERIFIED`.

## 15. Delivery Definition

The implementation is complete when:

- The repository structure, package, CLI, configuration, persistence, strategy, risk, paper broker, guarded live broker, notifications, reports, and documentation are present.
- The required local verification commands pass.
- A credential-free public scan/paper smoke path works where Binance public endpoints are reachable.
- The Git working tree is clean and contains no detected secret material.
- The repository is ready for the user to create a GitHub remote and push.

Completion does not mean the 72-hour paper gate or account-specific live preflight has passed; those require elapsed market time and valid user credentials and must be reported honestly.

## 16. References

- Binance Developer API catalog: <https://developers.binance.com/en/docs/catalog>
- Binance Portfolio Margin risk-level stream: <https://developers.binance.com/legacy-docs/derivatives/portfolio-margin/user-data-streams/Event-riskLevelChange>
- Binance bStocks overview: <https://academy.binance.com/ka-GE/articles/what-are-bstocks-a-guide-to-tokenized-stocks-on-binance>
- Binance equity perpetual overview: <https://academy.binance.com/ur-PK/articles/how-to-trade-stock-perpetual-contracts-on-binance>
