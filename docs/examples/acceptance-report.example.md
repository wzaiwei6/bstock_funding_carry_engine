# bStock Funding Carry — Paper Acceptance Report

> Sanitized format example. This artifact is intentionally `FAIL` and cannot authorize live use.

**Overall result:** `FAIL`

- Report digest: `9303ee3d7321cf86cdc98692a072ad0c71951d938a54e4397edca02aa02b33b7`
- Git revision: `UNVERIFIED`
- Config digest: `0000000000000000000000000000000000000000000000000000000000000000`
- Created at: `2026-07-17T00:00:00+00:00`
- Data window: `None` to `None`

## Strict checks

| Check | Result | Requirement | Actual |
|---|---:|---|---|
| `continuous_operation` | FAIL | at least 72 continuous hours with no unhealthy or oversized heartbeat gap | duration=0h, heartbeats=0, unhealthy=0, max_gap=None seconds |
| `complete_cycles` | FAIL | at least 3 complete open-to-flat paper cycles | 0 |
| `funding_settlements` | FAIL | at least 6 finalized funding settlement records | 0 |
| `cost_complete_pnl` | FAIL | aggregate net P&L after execution prices, fees, and funding must be positive | 0 USDT |
| `one_leg_exposure` | PASS | zero unresolved one-leg exposure incidents above five seconds | 0 |
| `state_integrity` | PASS | zero unresolved state, idempotency, recovery, or unknown-order incidents | 0 |
| `forced_risk_scenarios` | PASS | all deterministic risk-tier and emergency-event scenarios must pass | all passed |

## P&L attribution

| Component | USDT |
|---|---:|
| Funding | 0 |
| Execution price P&L | 0 |
| Fees | -0 |
| **Net P&L** | **0** |
| Maximum drawdown | 0 |

This file demonstrates the generated schema only. Run `bstock-funding-carry report` against your
own uninterrupted paper ledger to create an approval-eligible artifact.
