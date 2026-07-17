# bStock Funding Carry Engine Implementation Plan

**Date:** 2026-07-17

**Design:** `docs/superpowers/specs/2026-07-17-bstock-funding-carry-engine-design.md`

**Objective:** Implement a typed, paper-first Binance Portfolio Margin bStock funding-carry engine that is safe to publish on GitHub and cannot enter live mode without the approved gates.

## Execution Rules

- Work only inside this standalone repository.
- Preserve the approved strategy and risk defaults; configuration may make limits stricter, never looser than hard caps.
- Use `Decimal` for financial values and UTC for persisted timestamps.
- Keep exchange I/O behind typed protocols so all tests run without credentials or live orders.
- Never add a secret, account response, SQLite database, or webhook to Git.
- Do not claim the 72-hour paper gate, signed Portfolio Margin preflight, bStock collateral eligibility, or live canary passed unless each actually runs.
- Commit each completed task separately after its focused tests pass.

## Task 1: Create the Package and Open-Source Baseline

### Files

- Create `pyproject.toml`.
- Create `src/bstock_funding_carry/__init__.py` and `py.typed`.
- Create empty package initializers for `binance`, `strategy`, `engine`, `brokers`, `risk`, `storage`, `reporting`, and `notify`.
- Create `.gitignore`, `.env.example`, `config/config.example.yaml`, `LICENSE`, `SECURITY.md`, and `CONTRIBUTING.md`.
- Create `tests/test_package.py`.
- Create `.github/workflows/ci.yml`.

### Requirements

- Python `>=3.11`.
- Runtime dependencies: `ccxt` and `PyYAML` only.
- Development extras: `pytest`, `ruff`, `mypy`, and `build`.
- Configure Ruff, strict MyPy, pytest, and a `bstock-funding-carry` console entry point.
- CI runs lint, type checking, tests, and package build without credentials.
- Public defaults use paper mode, zero live budget, and no webhook.

### Verification

```bash
python -m pip install -e '.[dev]'
ruff check .
mypy src
pytest tests/test_package.py
python -m build
```

### Commit

`chore: scaffold typed open-source package`

## Task 2: Implement Typed Domain Models and Configuration

### Files

- Create `src/bstock_funding_carry/models.py`.
- Create `src/bstock_funding_carry/config.py`.
- Create `tests/test_config.py` and `tests/test_models.py`.

### Requirements

- Define enums for run mode, position state, order state, side, and risk tier.
- Define frozen dataclasses for symbol rules, pair mapping, order-book levels, market/account snapshots, funding observations, edge estimates, order intents/fills, paired positions, and risk decisions.
- Load YAML first, then approved environment-variable overrides.
- Validate hard caps: normal 500 USDT per leg, Top 3, 2x leverage, 50% extra collateral factor, 10-basis-point edge, 60-second scan, five-second one-leg deadline, and canary 100 USDT/one position.
- Reject unknown modes, negative money, non-finite decimals, live mode without an explicit budget, and attempts to exceed hard caps.
- Redact secret values from representations and errors.

### Verification

```bash
pytest tests/test_config.py tests/test_models.py
mypy src/bstock_funding_carry/config.py src/bstock_funding_carry/models.py
```

### Commit

`feat: add typed configuration and domain models`

## Task 3: Add Transactional SQLite Persistence

### Files

- Create `src/bstock_funding_carry/storage/database.py`.
- Create `src/bstock_funding_carry/storage/repositories.py`.
- Create `tests/test_database.py` and `tests/test_repositories.py`.

### Requirements

- Initialize a versioned schema transactionally.
- Store strategy decisions, state transitions, order intents, exchange acknowledgements, fills, risk snapshots, funding ledger entries, incidents, reports, live approvals, and canary promotions.
- Serialize decimals as strings and timestamps as normalized UTC text.
- Persist order intent before exchange submission.
- Enforce unique client order IDs and idempotent event insertion.
- Expose recovery queries for non-terminal positions and unknown orders.

### Verification

```bash
pytest tests/test_database.py tests/test_repositories.py
mypy src/bstock_funding_carry/storage
```

### Commit

`feat: add transactional strategy ledger`

## Task 4: Implement Binance Public Market Data and Dynamic Pair Discovery

### Files

- Create `src/bstock_funding_carry/binance/market_data.py`.
- Create `src/bstock_funding_carry/strategy/universe.py`.
- Create `tests/fixtures/binance/` with sanitized public payloads.
- Create `tests/test_market_data.py` and `tests/test_universe.py`.

### Requirements

- Wrap separate spot and USDⓈ-M CCXT clients behind a typed public-data protocol.
- Fetch exchange metadata, order books, marks, funding observations/history, and spot/perpetual candles.
- Map `XYZBUSDT` spot to `XYZUSDT` perpetual only after validating both symbol rule sets.
- Preserve exchange and receive timestamps and enforce the 10-second freshness limit.
- Calculate executable book prices at a requested notional rather than using mid prices.
- Label insufficient-history instruments as paper-only.
- Implement bounded retry/backoff for safe public reads and surface rate-limit state.

### Verification

```bash
pytest tests/test_market_data.py tests/test_universe.py
mypy src/bstock_funding_carry/binance/market_data.py src/bstock_funding_carry/strategy/universe.py
```

### Commit

`feat: discover tradable bstock carry pairs`

## Task 5: Implement Funding Forecast and Expected-Net-Edge Ranking

### Files

- Create `src/bstock_funding_carry/strategy/funding_forecast.py`.
- Create `src/bstock_funding_carry/strategy/edge_model.py`.
- Create `tests/test_funding_forecast.py` and `tests/test_edge_model.py`.

### Requirements

- Forecast all settlements in the next 24 hours using the approved nearest-observation plus 21-settlement exponentially weighted median model.
- Preserve negative rates and prevent one spike from populating later settlements.
- Calculate round-trip fees, executable entry impact, five-basis-point minimum exit reserve, and 95th-percentile adverse 24-hour basis reserve.
- Require seven complete days of basis history for live eligibility.
- Return an immutable attribution record for every included cost.
- Rank by expected net USDT, then net basis points, then liquidity.
- Require both positive expected net profit and at least 10 basis points after costs.

### Verification

```bash
pytest tests/test_funding_forecast.py tests/test_edge_model.py
mypy src/bstock_funding_carry/strategy
```

### Commit

`feat: rank carry opportunities by conservative net edge`

## Task 6: Implement Collateral, Account, and Portfolio Risk Decisions

### Files

- Create `src/bstock_funding_carry/risk/collateral.py`.
- Create `src/bstock_funding_carry/risk/manager.py`.
- Create `src/bstock_funding_carry/engine/portfolio_manager.py`.
- Create `tests/test_collateral.py`, `tests/test_risk_manager.py`, and `tests/test_portfolio_manager.py`.

### Requirements

- Calculate internal collateral as quantity times mark times official rate times 50%.
- Treat absent, zero, stale, invalid, or failed rate reads as zero.
- Implement internal `uniMMR` tiers at 3.0, 2.5, and 2.0 exactly as approved.
- Stress every entry with candidate collateral at zero, extreme adverse basis, fees, and exit reserve.
- Enforce explicit strategy budget, normal Top 3, 500-USDT per-leg hard cap, canary one/100, and 2x leverage.
- Detect and reject pre-existing target-symbol positions.
- Select reductions by lowest expected edge and never propose changes to foreign positions.

### Verification

```bash
pytest tests/test_collateral.py tests/test_risk_manager.py tests/test_portfolio_manager.py
mypy src/bstock_funding_carry/risk src/bstock_funding_carry/engine/portfolio_manager.py
```

### Commit

`feat: enforce fail-closed portfolio margin risk`

## Task 7: Implement State Machine, Broker Protocol, and Paper Execution

### Files

- Create `src/bstock_funding_carry/brokers/base.py`.
- Create `src/bstock_funding_carry/brokers/paper.py`.
- Create `src/bstock_funding_carry/engine/state_machine.py`.
- Create `src/bstock_funding_carry/engine/order_executor.py`.
- Create `tests/test_state_machine.py`, `tests/test_order_executor.py`, and `tests/test_paper_broker.py`.

### Requirements

- Implement every approved normal and recovery state with an explicit transition table.
- Generate deterministic unique client order IDs.
- Enter spot first, hedge only actual fills, allow one bounded hedge completion, and roll back unmatched spot.
- Exit perpetual first, then spot.
- Reject final hedge mismatch above 0.5% except one exchange quantity step.
- Use a monotonic five-second exposure deadline.
- Simulate IOC fills by walking live/fixture order books with configured latency and additional slippage.
- Book funding only at finalized settlement timestamps.
- Ensure paper and live brokers implement the same protocol.

### Verification

```bash
pytest tests/test_state_machine.py tests/test_order_executor.py tests/test_paper_broker.py
mypy src/bstock_funding_carry/brokers src/bstock_funding_carry/engine
```

### Commit

`feat: add recoverable paired execution and paper broker`

## Task 8: Implement Signed Portfolio Margin Access and Guarded Live Broker

### Files

- Create `src/bstock_funding_carry/binance/portfolio_client.py`.
- Create `src/bstock_funding_carry/binance/user_stream.py`.
- Create `src/bstock_funding_carry/brokers/live.py`.
- Create `tests/test_portfolio_client.py`, `tests/test_user_stream.py`, and `tests/test_live_broker.py`.

### Requirements

- Audit the installed CCXT PAPI raw methods against current official Binance Portfolio Margin documentation before coding each signed endpoint.
- Implement typed account, balance, collateral-rate, UM leverage, margin order, UM order, open-order, position, and client-order lookup methods.
- Keep secrets in environment variables and redact signed URLs and payloads.
- Treat order POST timeout as unknown; reconcile by client order ID before retry.
- Use the user stream when CCXT's included capabilities support the Portfolio Margin stream; otherwise fail closed to REST reconciliation and mark stream health degraded. Do not add an unapproved runtime dependency.
- Set and read back 2x leverage before an owned-symbol entry.
- Require approval manifest, code/config digest match, paper PASS, and canary/promotion limits before live order submission.
- Unit tests use fakes only and assert that every missing gate prevents an order call.

### Verification

```bash
pytest tests/test_portfolio_client.py tests/test_user_stream.py tests/test_live_broker.py
mypy src/bstock_funding_carry/binance src/bstock_funding_carry/brokers/live.py
```

### Commit

`feat: add gated portfolio margin live broker`

## Task 9: Implement Orchestration, Exit Confirmation, CLI, and Notifications

### Files

- Create `src/bstock_funding_carry/engine/runner.py`.
- Create `src/bstock_funding_carry/cli.py`.
- Create `src/bstock_funding_carry/notify/wecom.py`.
- Create `tests/test_runner.py`, `tests/test_cli.py`, and `tests/test_wecom.py`.

### Requirements

- Run discovery, ranking, global risk, per-symbol state machines, reconciliation, and reporting on the configured schedule.
- Require two consecutive healthy checks for non-positive 24-hour edge and nearest negative funding exits.
- Do not count stale or failed checks as confirmations.
- Freeze entry during degraded market/account/user-stream health while retaining reconciliation and risk exits.
- Implement `scan`, `run --mode paper`, `status`, `report`, `approve-live`, `promote-live`, and `run --mode live`.
- Deliver enterprise WeChat notifications with the standard library, bounded retry, and secret redaction.
- Notification failure must never block a risk exit.

### Verification

```bash
pytest tests/test_runner.py tests/test_cli.py tests/test_wecom.py
mypy src/bstock_funding_carry/engine/runner.py src/bstock_funding_carry/cli.py src/bstock_funding_carry/notify
```

### Commit

`feat: orchestrate paper and guarded live workflows`

## Task 10: Implement Acceptance Reports and Cryptographic Approval Binding

### Files

- Create `src/bstock_funding_carry/reporting/acceptance.py`.
- Create `src/bstock_funding_carry/reporting/report.py`.
- Create `tests/test_acceptance.py` and `tests/test_report.py`.
- Create sanitized report fixtures under `docs/examples/` only after they are generated by tests.

### Requirements

- Evaluate all strict conditions: 72 continuous hours, three complete cycles, six finalized funding events, positive cost-complete P&L, no unresolved one-leg exposure above five seconds, no unresolved state/idempotency incident, and forced risk-test success.
- Emit matching Markdown and JSON reports with attribution and explicit PASS/FAIL reasons.
- Hash normalized non-secret configuration, Git revision, report content, and data window.
- Bind `approve-live` to a passing digest and invalidate it on relevant code/config changes.
- Bind `promote-live` to a clean completed canary round trip without altering the approved strategy digest.

### Verification

```bash
pytest tests/test_acceptance.py tests/test_report.py
mypy src/bstock_funding_carry/reporting
```

### Commit

`feat: add strict paper acceptance and live approvals`

## Task 11: Write and Verify the Public Documentation

### Files

- Create `README.md`.
- Create `README.zh-CN.md`.
- Update `config/config.example.yaml`, `.env.example`, `SECURITY.md`, and `CONTRIBUTING.md` if implementation details require it.

### Requirements

- Follow the approved English-first product-entry README structure.
- Keep English and Chinese headings, examples, tables, and safety statements structurally equivalent.
- Include only commands that run against the implemented package.
- Include one Mermaid strategy flow, restrained factual badges, risk caps, Paper quick start, CLI/config reference, report gates, live double lock, canary/promotion, architecture, recovery, development, security, license, and disclaimer.
- Label signed account preflight, collateral eligibility, 72-hour gate, and live canary `UNVERIFIED` unless current evidence proves otherwise.
- Do not include performance claims, fabricated screenshots, account output, GitHub stars, or a CI badge before a real remote/workflow exists.

### Verification

```bash
bstock-funding-carry --help
bstock-funding-carry scan --help
bstock-funding-carry run --help
python -m build
```

- Run every credential-free command shown in both READMEs.
- Check every local link and confirm both language switches resolve.
- Confirm every documented config key exists in the loader.

### Commit

`docs: add professional bilingual user guide`

## Task 12: Run Full Verification and GitHub Readiness Audit

### Actions

- Run the full lint, type, test, and build suite.
- Run a credential-free public Binance scan/paper smoke cycle when network access is available.
- Inspect the distribution contents.
- Search tracked files and Git history for likely credentials, webhook URLs, account IDs, SQLite files, logs, reports, and environment files.
- Verify live mode cannot place an order with default configuration or without every approval gate.
- Verify `git status --short` is empty.
- Record verified, failed, and unverified checks separately in the handoff.

### Verification

```bash
ruff check .
mypy src
pytest
python -m build
git diff --check
git status --short
```

### Commit

`chore: finalize open-source release readiness`

## Final Handoff

The final response will include:

- Repository path and commit summary.
- Test, type-check, lint, build, and public smoke results.
- Direct links to both READMEs.
- Exact items still `UNVERIFIED`, especially the account-specific collateral rate, signed Portfolio Margin preflight, elapsed 72-hour acceptance gate, and live canary.
- GitHub push instructions without creating or publishing a remote unless the user explicitly asks.
