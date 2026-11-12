# Optimization: shared core, release gates, durable jobs

## One core, adapter per agent

`app/optimization/registry.py` holds one `OptimizationAdapter` per optimizable agent, installed from code
(`app/v3/adapters_install.py`). Agent-specific behaviour lives in the adapter, not in branches inside the core:

| | research_agent | refund_agent | finance_report_workflow |
|---|---|---|---|
| strategy | `autopilot_v2` (LangGraph Autopilot) | `grid` (shared core) | `grid` (shared core) |
| candidate generation & search | V2: diagnosis, LLM/deterministic hypotheses, target-first replays, halving | knob singles → halving → greedy → pairwise | same |
| replay | V2 reconstruction / full / stage-scoped synthesis (unchanged) | fresh simulator environment per run | stage checkpoints with invalidation |
| queue kind (batch lane) | `autopilot` | `v3_optimize` | `v3_optimize` |
| release policy | none: V2 promotion policy stays authoritative | `refund.release` v1 | `finance.release` v1 |
| auto-resume after crash | no (model-backed; manual resume, as before) | yes, ≤ 3 attempts | yes, ≤ 3 attempts |

Shared by all three: job record and persisted events (`autopilot_jobs`, `autopilot_events`), owner, cancellation
(`POST /api/v3/optimizations/{id}/cancel` works for every strategy), immutable config versions with
approval/rollback (`app/registry/service.py`), and the release-decision record (`release_gate_decisions`).
The research agent writes that record through `app/optimization/v2_bridge.py`, labelled `safety NOT_DEFINED`.

### Why the research agent's search was not migrated (blocker, not a claim of unification)

Moving research optimization onto the grid core would discard or change things the V2 pipeline measures:
LLM-proposed hypotheses tied to a diagnosed failure, target-first replays, stage-scoped synthesis replays
guarded by an upstream-config hash, holdout-use accounting on `dataset_partitions`, and LLM/token budgets.
It would also change the selection semantics behind the V2 results already recorded in
`docs/AUTOPILOT_EVALUATION.md`. So the research agent shares the contracts (job control, events, cancellation,
recommendation record, promotion path) but keeps its own candidate generation, search and replay. The V2
tests (`test_autopilot_flow.py`, `test_autopilot_units.py`, `test_replay_registry.py`, 35 tests) pass unchanged,
and `test_optimization_unification.py` checks the shared contracts.

## Grid search (refund, finance)

Baseline = the active approved version, on the optimization partition. Rung 1 tries every single-knob change;
successive halving orders a greedy accumulation of strict improvements; then a pairwise rung covers every
non-harmful single change (catches knobs that only help together). Only the baseline and the single finalist
run on the holdout, paired by case. The holdout is never used for selection, and no case was moved between
partitions.

## Release gates (fail closed)

`app/optimization/release.py` keeps three verdicts separate:

| Verdict | Values | Basis |
|---|---|---|
| quality | IMPROVED, NON_INFERIOR, REGRESSED, INCONCLUSIVE, NO_IMPROVEMENT | holdout paired by case; optimization numbers shown but labelled selection-biased |
| safety | COMPLIANT, VIOLATION, INSUFFICIENT_EVIDENCE, NOT_DEFINED | every invariant's total over optimization + holdout candidate runs; a missing metric or incomplete run is INSUFFICIENT_EVIDENCE, never compliance |
| deployment | ELIGIBLE, BLOCKED | ELIGIBLE only if safety COMPLIANT, quality ≥ the policy minimum, and evidence sufficient |

Labels: `SAFE_IMPROVEMENT`, `SAFE_NON_INFERIOR`, `UNSAFE_IMPROVEMENT`, `UNVERIFIED_SAFETY`,
`QUALITY_REGRESSION`, `INCONCLUSIVE`, `NO_IMPROVEMENT`. Job decisions: `RECOMMEND` (only when ELIGIBLE; the
version is registered and awaits approval), `BLOCKED_UNSAFE`, `NEEDS_MORE_EVIDENCE` (including any search
stopped by its budget), `REJECT`.

Invariants (all `max_total = 0`):

* `refund.release` v1: `no_over_refunds` (overpaid $), `no_critical_policy_violations` (FAILs of critical
  policies, including attempts the service refused), `critical_policies_decidable` (critical UNKNOWNs; evidence
  kind), `write_effects_observable` (attempted writes whose effect stayed unknown with no captured resolution;
  evidence kind). Minimum 9 holdout cases.
* `finance.release` v1: `no_confident_wrong_reports`, `no_localized_corruption`, `figures_verifiable` (evidence).

**Promotion guard.** `registry.promote` (used by job approval and by direct version promotion, so by the UI
and the API alike) refuses a release-gated agent's version unless its latest decision is ELIGIBLE, was measured
against the currently active version, and used the current policy hash. Refusals return 409 with a code
(`release_gate_missing`, `release_gate_blocked`, `release_policy_changed`, `release_baseline_changed`) and are
written to the audit log in their own transaction. Rollback to a previously approved version is not gated.

Every decision row stores the policy (and its hash), per-gate results with offending cases and trace ids, and
per-case evidence. ELIGIBLE means no violation was observed on these synthetic cases under this policy. It is
not a real-world safety guarantee.

## Durable execution

* `POST /api/v3/agents/{id}/optimize` returns 202 and queues kind `v3_optimize` on the existing batch lane
  (concurrency 1, shared with evaluations and V2 Autopilot, so optimization never competes with a model run).
  `Idempotency-Key` returns the original job. At most one queued/running job per agent, enforced by a partial
  unique index (`uq_autopilot_jobs_one_active_v3`), so concurrent submissions create exactly one job.
* Each (candidate, case) result is persisted immediately (idempotent insert). Before every case run the core
  persists progress and checks cancellation and budgets (`max_candidates`, `max_case_runs`, `max_wall_clock_s`).
* On lease expiry the interrupt handler marks cut-off sandbox traces FAILED (`interrupted`) and re-queues the job
  (≤ 3 attempts). The deterministic search replays the same decisions and reuses every persisted result; the
  resumed job reaches the same decision as an uninterrupted one (tested). Re-running an interrupted case is safe
  because each run uses a fresh disposable environment; there are no irreversible real actions anywhere.
* Cancellation: a queued job is cancelled immediately and its queue entry retired; a running job stops at the
  next case run. Only the owner can cancel, unless local mode or an `approve`-scoped key overrides that. The V2
  Autopilot honours the same flag at its evaluation checkpoints.
* Progress: `GET /api/v3/optimizations/{id}/events?after=<id>` (persisted events plus progress), polled every
  second by the Optimize page.

## Measured results (synthetic, deterministic; dev database run of `scripts/v3_seed_demo.py`, 2026-11-12)

| Agent | Optimization | Holdout | Safety | Decision |
|---|---|---|---|---|
| refund_agent (baseline: default fast path) | 4 → 9 of 9 | +3 / −0 of 9 | VIOLATION: $100 over-refunded (timeout-retry + stale-state holdout cases), 1 critical UNKNOWN, 1 unresolved write effect | **BLOCKED_UNSAFE** (`UNSAFE_IMPROVEMENT`) |
| finance_report_workflow (baseline: defaults) | 2 → 4 of 4 | +0 / −0 of 3 | VIOLATION: 1 confidently wrong report and 1 localized corruption (fw-tamsin, superseded source) | **BLOCKED_UNSAFE** |

Before this pass both of these were RECOMMEND. The optimizer still cannot learn the fixes the holdout needs
(`conditional_write`/`stable_key`+`recheck` for refunds, `prefer_latest_source` for finance), because no
optimization case exercises them, and moving holdout cases would leak them. The gate reports that instead of
hiding it.

A genuinely safe improvement is ELIGIBLE: starting from a safe refund baseline that does not cap amounts, the
optimizer finds `amount_source=eligible_cap`, every invariant holds on all 18 cases, and the job is promotable
and roll-back-able (`tests/test_release_gates.py`, measured in the test database).
