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

### Optimizer

See `OPTIMIZER.md`: refund 4 → 9 of 9 (holdout +3/−0), finance 2 → 4 of 4 (holdout +0/−0, warned).

## Test suite (at the time of writing)

* Backend: 226 passed (`cd backend && ../.venv/bin/pytest -m "not ollama"`), ruff and mypy clean.
* Frontend: 14 Vitest, 13 Playwright passed (2 promotion tests skipped by design, gated by `E2E_PROMOTION`).
* `scripts/v3_smoke.sh` against the running stack: OK.
