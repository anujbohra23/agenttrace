# AgentTrace Autopilot — Architecture

**Observe → Diagnose → Improve → Verify → Approve.** Autopilot takes a recorded failure,
reconstructs and diagnoses it from persisted evidence, proposes bounded configuration changes,
tests them with real counterfactual executions, checks for regressions and held-out performance,
and recommends a change only when an explicit policy's gates pass. A human approves every promotion;
rollback is always available.

```
 failed trace ─► Replay engine ──► reconstruction (read-only) · reproduction (full replay)
                      │
                      ▼
 Autopilot Optimizer (LangGraph, traced as agent "autopilot_optimizer")
   load_target → reconstruct_evidence → diagnose_failure → select_dimensions → generate_hypotheses
   → generate_candidates → validate_candidates → run_target_replays → rank_initial_candidates
   → run_regression_search (successive halving) → validate_finalists (held-out)
   → apply_promotion_policy → compose_recommendation → await_human_review
                      │                               (any stage can stop early → policy → recommendation)
                      ▼
 Configuration registry: immutable versions · active pointer (optimistic concurrency) · audit log
```

## Building blocks (and what is reused from v1)

| Component | Module | Reuses |
|---|---|---|
| Replay engine | `app/replay/service.py` | `create_execution`/`run_execution`, tracer, `evaluate_case` |
| Checkpoints | `research_agent/graph.py` (`on_checkpoint`), `ReplayCheckpoint` | agent graph state |
| Prompt library | `research_agent/prompts.py` (`SYNTHESIS_INSTRUCTIONS`) | v1 prompts (empty list = v1 prompt, byte-identical) |
| Search space | `app/autopilot/search_space.py` | `ResearchAgentConfig` validation |
| Partitions | `app/autopilot/partitions.py` | frozen datasets (`EvalDataset.content_hash`) |
| Selection & stats | `app/autopilot/selection.py` | `stats.paired_bootstrap_ci`, `sign_test_p` |
| Policy | `app/autopilot/policy.py` | — |
| Runtime / budget | `app/autopilot/runtime.py` | execution service, evaluators, `INFRA_FAILURES` |
| Optimizer graph | `app/autopilot/optimizer.py` | `traced_node`, `call_structured`, investigator evidence tools + `apply_rules` |
| Jobs / review | `app/autopilot/service.py`, `review.py` | durable job queue (batch lane), registry |
| Registry | `app/registry/service.py` | — |
| SDK | `sdk/agenttrace_sdk` | `POST /api/ingest/traces` (idempotent) |

## Replay

* **Reconstruction**: assembled from execution, spans, eval result, provenance and checkpoint rows.
  No model or tool call is made. Lists what is missing (for example, pre-v2 traces have no provenance and no checkpoint).
* **Full replay**: a new execution with the candidate config. The source is never modified. Corpus identity must be
  provable (trace provenance, or the linked dataset's recorded corpus hash); otherwise the request
  is refused unless the caller explicitly acknowledges the unverified corpus, which is recorded.
* **Stage-scoped replay (`stage_synthesis`)**: restores a checkpointed pre-synthesis state (plan, queries,
  candidates, passages, assessment, retrieved-id set) and runs only `synthesize → verify`. Allowed
  only when a checkpoint exists, the agent version and corpus hash match, and the candidate differs
  from the checkpoint's config **only in synthesis-only fields** (`synthesis_instructions`), checked via
  an upstream-config hash. Changing `top_k`, `model` or `prompt_variant` (the system prompt also drives
  planning) is refused as `invalid_replay_boundary`.
* Checkpoints are captured going forward (agent ≥ 1.2.0). Older traces support full replay only.
* Comparison: answers, citations, correctness, missing facts, retrieval metrics, tool/LLM calls,
  tokens, latency, node path, config diff and provenance (reused vs newly executed operations). A replay
  that did not complete is `inconclusive`, never "broke".

## Optimizer behaviour

1. **Diagnosis** uses the v1 deterministic rules. Failure families: synthesis (R22), citation format
   (R13b), retrieval (R20/R21), abstention, grounding, tool policy, infrastructure.
   Infrastructure and synthetic-fault failures stop the job: configuration is not the remedy.
2. **Reproduction**: the source configuration is re-run on current code. If the failure does not reproduce,
   the job stops `INCONCLUSIVE`.
3. **Dimensions**: family → allowed change types, intersected with the user's choice.
4. **Hypotheses**: deterministic templates (evidence-linked), plus optional LLM proposals. LLM proposals are
   validated against the search space and **rejected when contradicted by recorded evidence** (for example,
   retrieval changes when R22 shows all relevant passages were already in context).
5. **Candidates**: baseline ⊕ change, validated by the search space *and* the agent schema, deduplicated by
   config hash, capped by `max_candidates`.
6. **Target replays**: synthesis-only candidates are stage-replayed from the *reproduction* run's
   checkpoint (identical evidence for every candidate). Others are full replays from the original trace.
7. **Initial ranking**: under the default policy, candidates that do not fix the target are eliminated.
   If none fix it, the job stops with `REJECT`.
8. **Regression search (successive halving)**: nested, seeded subsets of optimization cases (`rungs`,
   e.g. 3 then 6). For each case the baseline runs in full (capturing a checkpoint), and synthesis-only
   candidates are stage-replayed from that checkpoint. After each rung:
   * hard-eliminate candidates whose regressions exceed the policy limit;
   * rank by fewest regressions → mean paired Δ → citation validity → median latency;
   * keep ⌈n/2⌉.

   Every elimination and its reason is persisted.
9. **Held-out validation**: finalist vs baseline on seeded held-out cases. These are never shown to the LLM, and
   per-case results are hidden in the API until the job ends. The partition's `holdout_uses` is incremented,
   with a warning when it exceeds 1.
10. **Policy** (`balanced`/`strict`) evaluates gates: target fixed, regressions, optimization delta,
    sample size, optional CI > 0, latency increase, held-out non-inferiority. The decision is
    `RECOMMEND | REJECT | INCONCLUSIVE | NEEDS_MORE_EVIDENCE`.
11. **Recommendation**: what was wrong, what was tried, what improved or regressed, evidence, gates, exact diff and caveats.
    Status `AWAITING_REVIEW` only for `RECOMMEND`.

### Comparable latency and tokens
Stage-replayed candidates do not run planning or retrieval, so their end-to-end latency is not
comparable with full baseline runs. When every candidate is synthesis-only, the job uses the
**synthesis-stage basis** (`node.synthesize + node.verify` time, synthesis LLM tokens) for all arms,
including the baseline. Otherwise it uses end-to-end. The basis is shown in the UI.

### Budget
`max_candidates, max_executions, max_llm_calls, max_tokens, max_wall_clock_s, rungs, holdout_cases`, with
`max_concurrency = 1` enforced (one local generation at a time). Usage is accounted from real spans
after every execution and persisted. Unknown token counts are counted separately and never as zero.
Exhausting a budget stops the search; the policy then usually yields `NEEDS_MORE_EVIDENCE`. Three
consecutive provider failures stop the job as `INCONCLUSIVE`.

### Durability
Jobs run on the worker's batch lane. Every (candidate, case, partition) result is persisted
immediately and is unique, so a resumed job (`POST /api/autopilot/jobs/{id}/resume`) skips completed
work. Hypotheses and candidates are idempotent too (candidates are unique by config hash).

## Configuration registry
* `agent_config_versions`: insert-only, unique `(agent, version)` and `(agent, config_hash)`, with prompt
  hashes, parent, source (baseline / optimization / manual), source job and evaluation references.
* `agent_active_configs`: one row per agent: `version_id` plus `revision`. Promotion and rollback lock the
  row and require `expected_revision`, so a stale revision gets 409.
* `config_audit_events`: registered, baseline_activated, promoted, rolled_back, rejected.
* Ordinary playground or API runs start from the active version. Explicit overrides are allowed, but such runs
  are not attributed to the version (`executions.config_version_id = NULL`). Eval runs and experiments keep their
  explicit configs.
* Approval requires the job's baseline to equal the active configuration; the recommendation was
  measured against it. Rollback targets must have been active before.
* Local-only: `actor` is self-declared, not authenticated.

## SDK and the replay contract
Any Python agent can be **observed** with `agenttrace-sdk` (see SDK.md). Only agents that declare a
tunable search space and a replay contract (deterministic tools, config snapshot, checkpoint
boundaries) can be **optimized**. Today that is the research agent. External agents get observability,
evaluation-by-ingestion and diagnosis evidence, not Autopilot.
