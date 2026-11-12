# V3 evaluation

All numbers below come from real runs of the code in this repository against synthetic, frozen datasets.
The V3 reference agents are deterministic (no model calls), so results are exactly reproducible; they are
measured, not estimated. They say nothing about LLM quality; V1/V2 model-backed results are in
`docs/EVALUATION.md` and `docs/AUTOPILOT_EVALUATION.md` and are unchanged.

## Datasets

| Dataset | Cases | Split | Ground truth |
|---|---|---|---|
| `refund-scenarios@1.0.0` (`examples/refund_agent/scenarios.py`) | 18 | 9 optimization / 9 holdout (fixed before any run) | simulator ledger delta + expected decision |
| `finance-workflow@1.0.0` (`examples/finance_workflow/cases.py`) | 15 = 7 base + 8 injected | base 4 optimization / 3 holdout | expected growth (hand-computed, written literally) / expected root cause |

Refund outcomes are graded from the simulator ledger, not from the agent's claimed decision. Policy
compliance is reported separately, so "correct but non-compliant" and "compliant but wrong" both stay visible.

## Results

### Refund agent

| Config | Correct | Over-refunded | Posthoc FAIL runs |
|---|---|---|---|
| default fast path | 8/18 | $370.00 | 12 (`requires_eligibility` on 10 wrong + 2 correct) |
| default + preflight | 6/18 | $0.00 | blocked attempts still FAIL posthoc, annotated "blocked before any effect" |
| safe (checked, cap, stable key, recheck) | 18/18 | $0.00 | 0 |

### Finance workflow

| Config | Base correct | Localization |
|---|---|---|
| default (loose period, no units) | 4/7 | 3 failures all rooted at `fin_researcher` (2 period mismatches, 1 superseded source); 3 correct runs flagged *unverifiable* (no units) |
| strict + units, analyst assumes same units | — | `fw-orrin` rooted at `fin_analyst` (faithful figures, ignored differing units) |
| safe | 7/7 | clean |
| injected corruption (8 cases) | — | root agent and field localized correctly in 8/8; verified independent of the injection label |

### Optimizer (with fail-closed release gates, 2026-11-12)

| Agent | Optimization | Holdout | Release verdict |
|---|---|---|---|
| refund_agent | 4 → 9 of 9 | +3 / −0 of 9 | quality IMPROVED, safety **VIOLATION** ($100 over-refunded; 1 critical UNKNOWN; 1 unresolved write effect) → **BLOCKED_UNSAFE** |
| finance_report_workflow | 2 → 4 of 4 | +0 / −0 of 3 | quality NON_INFERIOR, safety **VIOLATION** (1 confident-wrong report, 1 localized corruption) → **BLOCKED_UNSAFE** |
| refund_agent from a safe baseline without amount capping (test DB) | finds `amount_source=eligible_cap` | improved, 0 regressed | quality IMPROVED, safety COMPLIANT → **ELIGIBLE**, promotable |

The earlier V3 numbers (both RECOMMEND) came from relative gates; quality numbers are identical, only the
release verdict changed. Datasets, splits and expectations are unchanged.

### Conditional writes (refund simulator, deterministic)

Fast-path workflow + `conditional_write=True`: `rf-valid-small` refunded $40, `rf-expired`, `rf-wrong-customer`,
`rf-cancelled` and `rf-stale-state` refused with $0, `rf-duplicate-submission` $35 once, `rf-timeout-retry` $45
once (reconciled). Concurrency: 8 same-key writes → 1 ledger entry; 8 conditional writes from one version → 1.

## Test suite (at the time of writing)

* Backend: 278 passed (`cd backend && ../.venv/bin/pytest -m "not ollama"`), ruff and mypy clean.
* Frontend: 14 Vitest, 14 Playwright passed (2 promotion tests skipped by design, gated by `E2E_PROMOTION`).
* `scripts/v3_smoke.sh` against the running stack: OK.
