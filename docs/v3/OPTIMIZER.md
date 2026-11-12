# Generic optimizer (V3)

`app/v3/optimize.py` optimizes any agent that has a trusted `OptimizerSpec`: allow-listed knob values, a
frozen optimization/holdout split, a sandbox `run(case, config)` function and adapter-specific safety gates.
It persists into the existing `autopilot_jobs / autopilot_candidates / autopilot_case_results /
autopilot_events` tables (`goal = "v3_reliability"`) and uses the existing config registry.

## Search (bounded, deterministic)

1. Baseline = the agent's active approved registry version, evaluated on the optimization partition.
2. Rung 1: every single-knob change from the baseline.
3. Successive halving keeps the top half (only those not worse than the baseline) and orders a greedy
   accumulation of changes that strictly improve the pass count.
4. Pairwise rung over every non-harmful single change: catches knobs that only help together. The finance
   workflow needs this: `unit_mode=attach` and `unit_handling=normalize` each do nothing alone.
5. At most `max_candidates` (default 40) candidates; invalid configurations are recorded as `invalid`.

## Decision

The holdout is never used for selection: only the baseline and the single finalist run on it, paired by case.

| Gate | Fails when |
|---|---|
| optimization_improvement | (implicit) no candidate beat the baseline → REJECT |
| holdout_non_inferiority | any holdout case regresses or is inconclusive |
| holdout_improvement | warn only: no holdout case improved, so the gain may not generalize |
| adapter safety gates | refund: more over-refunded dollars or more critical policy FAILs than baseline (plus a warn on any residual over-refund); finance: more confident-wrong reports or more localized corruption |

RECOMMEND registers a new config version (`source=v3_optimizer`) and sets the job to `AWAITING_REVIEW`.
Nothing is promoted automatically. Approval uses `POST /api/agents/{id}/promotions` with
`autopilot_job_id` and `expected_revision` (optimistic concurrency; refused if the active config no longer
equals the job's baseline). Rollback uses `POST /api/agents/{id}/rollback`. Protected deployment settings
(`enforcement`, `approval_threshold`, `model`) are not knobs.

## Measured results (deterministic sandbox runs; reproduced by `scripts/v3_seed_demo.py`)

| Agent | Optimization (pass) | Holdout (paired) | Change | Gates | Decision |
|---|---|---|---|---|---|
| refund_agent | 4 → 9 of 9 | +3 / −0 of 9 | workflow_template=checked, amount_source=eligible_cap | over-refund $370 → $100 (pass, **warn** residual $100), critical FAILs 13 → 0 | RECOMMEND |
| finance_report_workflow | 2 → 4 of 4 | +0 / −0 of 3 | period_match=strict, unit_mode=attach, unit_handling=normalize | confident-wrong 3 → 1, localized corruption 3 → 1, **warn** no holdout improvement | RECOMMEND |

What these show honestly:

* The refund optimizer did not find `idempotency=stable_key` or `recheck_before_issue`: the cases that need
  them (timeout-retry, stale-state) are only in the holdout, so the residual $100 over-refund is reported
  rather than hidden. A stricter policy would make that warn a fail.
* The finance holdout did not improve because `fw-tamsin` needs `prefer_latest_source`, which no
  optimization case exercises. The recommendation is non-inferior, not proven better, and says so.
* The research agent is still optimized by the V2 Autopilot (model-backed, LangGraph); it was not ported
  onto this core.
