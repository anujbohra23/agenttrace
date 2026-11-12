# AgentTrace API

Base URL `http://127.0.0.1:8000/api` (the UI proxies it as `/api`). Interactive schema: `/docs`.
**Local use only: no authentication.**

Conventions
* JSON in and out. Errors use one shape: `{"error": {"code", "message", "details?"}}`, where `code` is one of
  `not_found` (404), `invalid_request` (422 or 409), `validation_error` (422) or `internal_error` (500).
* Lists: `{"items": [...], "total"?, "limit", "offset"}`. `limit` is bounded (≤ 200).
* Long-running operations return **202** immediately with a `PENDING` resource; poll its GET.
* `Idempotency-Key` header (or an `idempotency_key` body field) on POSTs returns the original resource
  (`"created": false`). Reusing a key with a different execution body returns 409.

## System
| Method | Path | Description |
|---|---|---|
| GET | `/health` | Liveness (no dependencies touched) |
| GET | `/ready` | DB, Ollama (models, default available), retrieval model warm-up, worker. 503 only if the DB is down; `can_run_agents` is false when the LLM is unavailable |

## Agents & executions
| Method | Path | Description |
|---|---|---|
| GET | `/agents`, `/agents/{id}` | Registered agents: config JSON schema, defaults, strategies, fault catalogue |
| POST | `/executions` | `{agent_id, input: {question}, config}` → 202 `PENDING` execution |
| GET | `/executions?agent_id&status&limit&offset` | Playground executions (eval executions excluded) |
| GET | `/executions/{id}` | Status, output, `error_category`, `error_message`, `trace_id` |
| POST | `/executions/{id}/evaluate` | Deterministic scoring against the dataset case with the same question (if any) |

Research agent config (`ResearchAgentConfig`, unknown keys rejected): `model`,
`retrieval_strategy` (`bm25|dense|hybrid|hybrid_rerank`), `top_k`, `candidate_k`, `max_passages`,
`max_followups` (0–2), `prompt_variant` (`v1|v2`), `temperature`, `llm_timeout_s`, `max_steps`,
`max_tool_calls`, `max_llm_calls`, `execution_timeout_s`, `fault` (synthetic, see `/agents`).

## Traces
| Method | Path | Description |
|---|---|---|
| GET | `/traces?agent_id&status&q&since&until&has_errors&eval_run_id&experiment_id&synthetic&limit&offset` | Trace summaries incl. evaluation outcome |
| GET | `/traces/{id}` | Trace, ordered spans (with `offset_ms`), kind breakdown, execution output, diagnoses |
| GET | `/traces/{id}/spans/{span_id}` | One span |
| GET | `/metrics/overview?agent_id=` | Dashboard aggregates computed in SQL (rates, p50/p95, tools, tokens, distributions, daily) |
| POST | `/ingest/traces` | Idempotent ingestion `{trace_id(32 hex), agent_id, started_at, status, ended_at?, spans[≤500]}`; returns `accepted` / `ignored_duplicates` |

## Evaluation
| Method | Path | Description |
|---|---|---|
| GET | `/datasets`, `/datasets/{id}` | Frozen datasets (content hash) and their cases |
| POST | `/eval-runs` | `{dataset_id, mode: agent|retrieval, config, case_keys?, name?}` → 202 |
| GET | `/eval-runs?dataset_id&include_experiments`, `/eval-runs/{id}` | Status, progress, aggregate |
| GET | `/eval-runs/{id}/results?passed=` | Per-case results with metrics and trace links |
| POST | `/eval-runs/{id}/resume` | Resume a FAILED run or retry infrastructure failures; scored agent outcomes are kept |

## Experiments
| Method | Path | Description |
|---|---|---|
| POST | `/experiments` | `{name, dataset_id, mode, baseline_config, candidate_config, baseline_label?, candidate_label?, case_keys?}` (identical configs rejected) → 202 |
| GET | `/experiments`, `/experiments/{id}` | Summary / full comparison (metrics, CI, sign test, per-case pairs with trace ids) |
| POST | `/experiments/{id}/resume` | Resume after interruption or retry infrastructure failures |
| POST | `/experiments/{id}/repair` | `{arm, case_keys[], reason: infrastructure_failure|resource_contention}`: re-run named cases; previous measurements recorded in the repair log |

## Diagnosis
| Method | Path | Description |
|---|---|---|
| POST | `/diagnoses` | `{trace_id, use_llm=true, model?}` → 202 (409 if the trace is still running) |
| GET | `/diagnoses?trace_id`, `/diagnoses/{id}` | Report: `summary`, `observed_facts`, `findings[]` (category, observed, hypothesis, method, rule_id, confidence, evidence span ids, alternatives, verification, remediation, `validated=false`), `evidence_timeline`, `reference`, `llm` usage |

## Example
```bash
curl -s -X POST localhost:8000/api/executions -H 'content-type: application/json' \
  -H 'Idempotency-Key: demo-1' \
  -d '{"agent_id":"research_agent","input":{"question":"Why did the Gullhaven battery fail to restart the grid?"},"config":{"retrieval_strategy":"hybrid_rerank"}}'
curl -s localhost:8000/api/executions/<execution_id>     # poll until COMPLETED / FAILED
curl -s localhost:8000/api/traces/<trace_id>
```

## v2: Replay
| Method | Path | Description |
|---|---|---|
| POST | `/replays` | `{trace_id, mode: reconstruction\|full\|stage_synthesis, config_overrides, acknowledge_unverified_corpus?, idempotency_key?}`. Reconstruction completes immediately (no execution); full and stage replays are queued. Refusals are 422 with `details.replay_error` ∈ `missing_checkpoint, invalid_replay_boundary, missing_corpus_version, corpus_mismatch, incompatible_configuration, incompatible_checkpoint, unsupported_agent` |
| GET | `/replays?source_trace_id`, `/replays/{id}`, `/replays/{id}/comparison` | Provenance (reused vs executed operations, corpus/agent/prompt hashes) and an original-vs-counterfactual comparison |
| GET | `/traces/{id}/reconstruction` | Read-only reconstruction without creating a record |

## v2: Configuration registry
| Method | Path | Description |
|---|---|---|
| GET | `/agents/{id}/configurations` | Versions (immutable), active pointer + revision, audit events |
| GET | `/agents/{id}/configurations/{version}` | One version with its diff from the parent |
| GET | `/agents/{id}/active-configuration` | Active version and `revision` (needed for promotion / rollback) |
| POST | `/agents/{id}/promotions` | `{autopilot_job_id \| version_id, expected_revision, actor, reason}`. Job promotions require decision RECOMMEND and job baseline = active config; a stale revision returns 409 |
| POST | `/agents/{id}/rollback` | `{to_version_id, expected_revision, actor, reason}`. The target must have been active before |
| GET | `/agents/{id}/prompt-library` | Registered synthesis-instruction blocks with hashes |

`POST /executions` takes `use_active_config` (default true): the active version is the base, and `config`
keys override it. Overridden runs are not attributed to the version (`config_version_id = null`).

## v2: Autopilot
| Method | Path | Description |
|---|---|---|
| GET | `/autopilot/options` | Goals, search space, default budget, policy presets |
| POST | `/autopilot/jobs` | `{trace_id, goal, allowed_dimensions, budget, policy, use_llm, idempotency_key}` → 202. Budget keys are bounded and `max_concurrency` must be 1 |
| GET | `/autopilot/jobs?status`, `/autopilot/jobs/{id}` | Status, stage, budget used, diagnosis, Pareto data |
| GET | `/autopilot/jobs/{id}/events?after=` | Persisted progress events |
| GET | `/autopilot/jobs/{id}/hypotheses` | Hypotheses with evidence, status and rejection reasons |
| GET | `/autopilot/jobs/{id}/candidates` | Candidates, diffs, target outcome, per-rung scores and eliminations; held-out case details only after the job ends |
| GET | `/autopilot/jobs/{id}/recommendation` | Decision, gates, evidence, caveats (including caveats derived from stored evidence) |
| POST | `/autopilot/jobs/{id}/resume`, `/autopilot/jobs/{id}/reject` | Resume a FAILED job (completed evaluations kept) / reject a recommendation |
| GET | `/autopilot/partitions` | Frozen partitions: counts, hashes, held-out uses. Held-out keys are not listed |

## v3: Reliability (all under `/api/v3`)

| Method & path | Purpose |
|---|---|
| `GET /agents`, `GET /agents/{id}`, `GET /agents/{id}/overview`, `POST /agents/register` | registry, server-granted capability |
| `POST /ingest` | SDK v3 event batches (≤ 1000) |
| `GET /traces/{id}/events` · `/findings` · `/localization` · `POST /traces/{id}/evaluate-policies` | causal events, policy findings, lineage |
| `GET/POST /policies`, `POST /policies/test`, `GET /findings` | typed policies, dry-run tests |
| `GET /refund/cases`, `POST /refund/run`, `GET /workflow/cases`, `POST /workflow/run` | synthetic sandbox runs (rules interpreter, in-request) |
| `GET /incidents`, `GET /incidents/{id}`, `POST /incidents/{id}/status` | incidents |
| `GET /agents/{id}/replay-spec`, `POST /traces/{id}/replay` | sandbox replay (409 `REPLAY_UNAVAILABLE`, 422 bad overrides) |
| `POST /agents/{id}/optimize` | **202**: queue an optimization (`Idempotency-Key` header; 409 `job_already_active` with `details.job_id`) |
| `GET /optimizations`, `GET /optimizations/{id}` | jobs with owner, progress, recommendation, release decision, candidates, case results |
| `GET /optimizations/{id}/events?after=<id>` | incremental persisted events + progress (live UI) |
| `POST /optimizations/{id}/cancel` | cancel a queued or running job of any strategy (owner, or local mode / `approve` scope) |
| `GET /agents/{id}/release-decisions` | adapter (strategy, gating, policy + hash) and recent release decisions |

Promotion stays on `POST /api/agents/{id}/promotions` (job id or version id). For release-gated agents it
returns **409** unless an ELIGIBLE release decision exists for that version against the current active version
and policy: `error.details.code` is one of `release_gate_missing`, `release_gate_blocked`,
`release_policy_changed`, `release_baseline_changed`, and the refusal is recorded as a `promotion_blocked` audit
event. `POST /api/agents/{id}/rollback` is not gated.

`POST /api/v3/ingest` (202) also returns `policy_evaluation`: for every SDK run finished in the batch, the
policies that FAILed or were UNKNOWN and the number of incidents opened. A `run` event may carry
`synthetic_fault` to label a deliberately injected test failure.
