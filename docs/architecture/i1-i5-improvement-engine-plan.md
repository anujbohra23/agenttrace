# AgentTrace I1–I5: AI improvement engine (audit and implementation plan)

Status: **Run 1 approved** (PR-0, PR-1, PR-2) · Date: 2026-11-26 · Baseline: `main` @ `2ce4f9f` (E6 merge).
**Revision 2** (multi-candidate loop with an optional judge) is in section G and supersedes earlier sections where
they differ: held-out validation moved from I3 to I5, and I2 gained candidate generations, screening and
selection.
Every "exists" statement below was checked in the code at that commit. Everything under "proposed" is future work.

**Primary goal:** the first real, measured, AI-generated improvement to an unmodified external agent.
**Means:** reuse the E1–E7 evaluation machinery as the only way results are measured. I1–I5 add a diagnosis record, a
typed proposal record, an experiment record and a release record on top of it. There's no second evaluation engine
and no new service.

---

## A. E1–E7 closeout

### A.1 Verified implementation status

| Milestone | Merge | Verified in code | Tests (CI on `2ce4f9f`: 907 backend passed, 90 Vitest, 13 Playwright OIDC) |
|---|---|---|---|
| E1 runner | `fb32b58` | `runner/agenttrace_runner/` (`cli.py`, `executor.py`, `credentials.py`, `relay.py`); runner keys, `GET /api/v3/runner/identity` (`backend/app/v3/auth.py:required_scope`) | `test_runner_e1.py`, `test_runner.py`, `test_runner_process.py` |
| E2 datasets | `ba5fcbb` | `AgentDataset`/`AgentDatasetVersion` (`backend/app/db/models.py:1122-1163`), trigger-immutable, content-hashed; `backend/app/v3/datasets.py`, `api/routes_datasets.py` | `test_datasets_e2.py` |
| E3 durable evaluations | `8937e7c` | `AgentEvaluation`, `AgentEvalRun` (models 1165-1233): idempotent create, per-slot upload, lease and heartbeat, server-side trace verification; `v3/evaluations.py`, `api/routes_evaluations.py` | `test_evaluations_e3.py`, `test_runner_e3.py` |
| E4 server-side evaluators | `5b9a6ed` | `v3/scoring.py`: 7 evaluator types (`required_phrases`, `regex`, `json_field_equals`, `tool_calls`, `max_tool_errors`, `policy_results`, `latency_budget`), quality vs safety kind, immutable `AgentEvalScoring`/`AgentEvalScore` | `test_scoring_e4.py` |
| E5 gates and verdicts | `c4f287f` | `v3/gates.py`: `GateSpec`, `decide()` (new and pre-existing safety failures, stable regression, bootstrap CI, flaky, not-scorable share), immutable `AgentGateVerdict` | `test_gates_e5.py`, `test_runner_e5.py`, `test_authz_e5_oidc.py` |
| E6 Agent CI | `2ce4f9f` | `runner/agenttrace_runner/ci.py` (commit-bound maintainer policy), `container.py` (`--network none`, non-root, cap-drop, read-only), `.github/actions/agenttrace-ci`, template `docs/examples/agenttrace-agent-ci.yml` | `test_agent_ci_e6.py`, `test_runner_e6_container.py` (Linux) |
| E7 dashboard | `7fd68c9` | `frontend/app/agent-evaluations/**`, `components/agentEvals/*` (provenance labels in `parts.tsx`: `Prov`, `PROVENANCE`) | `test_dashboard_api_e7.py`, `frontend/tests/e2e/agent-evals-ui.spec.ts` |

**Still limited:**
- Container isolation is Linux-only and has no network.
- Agents that call a model, such as the ReAct agent with Ollama, must run in process mode, which isn't a boundary.
- Runner-side scorers and the local comparison (`runner/agenttrace_runner/compare.py`, entrypoint `scorer`) are
  advisory duplicates of E4/E5. Container mode already disables them.
- External agents have no config registry or promotion path, because `registry/service.py:_spec` needs a config
  model in code.

### A.2 PR #24 (docs only, `a75513d`, CI green): findings

Rows 1–3, 5 and 6 match the implementation:
- environment-held key with required reviewers;
- a workflow required from the default branch, or CODEOWNERS;
- trust as a maintainer's decision about one commit (`ci.py:policy`, reviews matched on `commit_id`);
- container limits (`container.py:145`, `--network none`);
- the candidate holding the key until Option B exists.

Corrections needed before merging:

1. **Row 4 is wrong.** It says the runner key is "source-bound with `ingest` scope only". Runner keys hold `ingest`,
   `read_own` and `evaluate` (`v3/auth.py:KEY_TYPE_SCOPES["runner"]`), and the runner can't create evaluations
   without `evaluate`. Replace with: "a **runner-type** key (scopes `ingest`, `read_own`, `evaluate`; never `read`,
   `operate` or `approve`), bound to the agent's sources and agents".
2. **Ruleset availability isn't verified.** "Require workflows to pass" is a ruleset feature whose availability
   depends on the GitHub plan and on whether the repository belongs to an organization. Say "verify availability on
   the partner's plan; otherwise CODEOWNERS on `.github/**` plus branch protection".
3. **Two limits are missing from the table:**
   - process mode, needed by network-dependent agents, runs PR code with the runner's OS privileges;
   - agent-reported evidence can be forged by trusted-but-buggy code, as it can by hostile code.

### A.3 Deployment blockers (before design-partner use)

- The six PR #24 requirements.
- Issue #18.
- No Option B.
- Process mode for network-dependent agents.
- The repository's own GitHub plan can't enforce rulesets or environment approvals (HTTP 403 seen).

None of these block I1–I3 local development.

### A.4 Issue #18 (open; reproduced in code)

`deploy/dedicated/nginx/nginx.conf:39-40` declares `upstream api { server api:8000; }` and
`upstream web { server web:3000; }` with no `resolver`, so recreating `api` or `web` makes the edge answer 502 until
it restarts. The fix is small and independent (a `resolver 127.0.0.11 valid=10s;` with variable `proxy_pass`, or
`server … resolve`, plus a smoke step that recreates `api`). Recommended as its own PR before any partner pilot; it
doesn't affect I1–I3.

### A.5 Cleanup (only what matters; nothing done)

| Item | Evidence | Recommendation |
|---|---|---|
| Stale status headers | 15 `docs/architecture/*.md` headers still say "not merged/not pushed" (e.g. `s1-1-identity-sessions.md:3`, `m2-runner-foundation.md:3`) | one docs PR: "merged as `<sha>`" |
| README doesn't describe S1 or E1–E7 | no mention of runner, verdicts, Agent CI, OIDC; §19 "Security" predates S1 | docs PR after I3 (so it describes the improvement loop once) |
| Committed `CLAUDE.md` is the 13-line original | the detailed guide is an uncommitted file in the original checkout | your decision |
| Three evaluation stacks | V1 `eval_runs`/`eval_results`; V3 grid optimizer case results; E3–E5 | **don't remove**; all new work only on E3–E5 |
| Advisory runner scoring | `compare.py`, entrypoint `scorer` | keep, label "advisory"; never feeds I1–I4 |
| Demo leftovers | branch `demo/e6-regression`; worktrees `e6demo`, `e6docs`, `main-view`; variable `AGENTTRACE_TRUSTED_MAINTAINERS`; running app on `agenttrace_main_view` | your decision |

---

## B. Existing capability audit

Classes: **R** = fully implemented and reusable · **A** = implemented, needs adaptation · **B** = built-in-agent
only · **P** = partial or simulated · **M** = missing.

| Component | Existing files/classes | Current functionality | External-agent compatible? | Class | Reuse strategy | Missing |
|---|---|---|---|---|---|---|
| Trace store | `tracing/store.py`, `db/models.py` `Trace`/`Span`, `v3/ingest.py` | spans, V3 events, `tool_calls`, late events; SDK runs record `config_version`/`config_hash` (`ingest.py:413`) | yes | R | evidence source for I1; release linkage for I5 | — |
| Policy findings | `v3/policy/engine.py`, `v3/policy/service.py` | deterministic PASS/FAIL/UNKNOWN with witnesses; auto posthoc on SDK runs | yes | R | facts in the I1 evidence pack | — |
| Causal lineage | `v3/causal.py` | trusted per-schema checkers for handoffs | only agents with installed checkers | B | optional fact source | generic checkers |
| V1 investigator | `diagnosis/investigator.py` (`build_investigator`, `validate_node`, `contradiction`), `evidence.py` `InvestigationTools`, `rules.py` R01–R22, `schemas.py` `Finding`/`LLMDiagnosis` | one trace → deterministic rules, then LLM hypotheses; span ids validated; confidence capped; observed vs hypothesis; `validated=False` until an experiment confirms | **partially**: reads any `Trace`/`Span`, but evidence and rules are research-agent-specific (retrieval stages, citations, V1 `EvalResult`), and the prompt says "AI research agent" | A/B | **reuse the patterns and helpers**: `Finding` shape, span-id validation, contradiction check, "evidence is data" prompt framing, the investigator-trace pattern | evaluation-level input (E3/E4/E5 records), external evidence pack, multi-case grouping |
| LLM layer | `llm/provider.py` `LLMProvider` (Protocol), `OllamaProvider`; `llm/structured.py` `call_structured`, `provider_schema`; `execution/runtime.py:get_provider` | traced, budgeted, schema-validated calls with one retry; typed errors; tokens recorded | n/a | A | keep `call_structured` as the only model path | second provider (OpenAI-compatible); settings-driven selection; egress policy. `core/config.py:_restrict_provider_url` allows only local hosts, **by design** |
| Redaction | `instrumentation/redaction.py` `redact_text`, `redact_obj`, `bound_attributes` | secret-pattern redaction, bounding | yes | R | apply to every evidence pack before any model call | — |
| Search space / proposal validation | `autopilot/search_space.py` `Param`, `SEARCH_SPACE`, `validate_change` | declared knobs with types, bounds, risk, cost; LLM proposals refused outside it | research agent only | A | **generalize the idea** into a versioned, per-agent "improvement surface" (data, not code) | external declaration |
| LLM proposal step | `autopilot/optimizer.py` `PROPOSAL_PROMPT`, `_llm_hypotheses`, `generate_candidates`, `validate_candidates`, `_templates` | evidence → LLM changes constrained to the search space; template fallback | research agent only | B | reuse prompt structure and validation flow | external surface, typed ops, anti-leakage checks |
| Partitions | `autopilot/partitions.py` (`split`, `get_or_create`) | frozen, hashed optimization/holdout splits for V1 datasets | V1 datasets only | B | apply the principle to E2 datasets (two datasets) | E2 has no split field |
| Promotion policy | `autopilot/policy.py` `decide`, `PRESETS` | RECOMMEND/REJECT/INCONCLUSIVE/NEEDS_MORE_EVIDENCE from paired evidence + holdout | research agent | A | model I3/I4 outcome classification on it, computed from E5 verdicts | — |
| Grid optimizer | `v3/optimize.py` | bounded search, halving, holdout for the finalist only, durable resume, budgets, cancel | refund/finance (in-process sandboxes) | B | reuse job-control patterns (budgets, cancel checks, events, resume) for I4 | runner-executed candidates |
| Release gates | `optimization/release.py` `ReleasePolicy`, `evaluate`, `guard_promotion` | fail-closed gates tied to optimizer jobs | refund/finance | B | not reused directly; E5 verdicts play this role for external agents | — |
| Config registry | `registry/service.py` (`register_version`, `promote`, `rollback`, `config_diff`, advisory lock, `expected_revision`), `AgentConfigVersion`, `AgentActiveConfig`, `ConfigAuditEvent` | immutable versions, guarded promotion, audit, rollback | **no**: `_spec()` needs a code-defined config model; FK to `agents` | A | I5: allow external agents whose settings are validated by their improvement surface | external spec source |
| Autopilot review | `autopilot/review.py` (`approve_job`, `reject_job`, `job_promotability`) | human approval with revision checks | research agent | A | pattern for I2 approval and I5 release approval | — |
| E2–E5 machinery | `v3/datasets.py`, `v3/evaluations.py`, `v3/scoring.py`, `v3/gates.py` | immutable inputs, durable runs, server scoring, verdict with `mean_delta`/CI/improved/regressed | yes | R | **the only measurement path** for I3/I4 | an experiment record linking a proposal to its evaluations and verdicts |
| Runner config application | `runner/agenttrace_runner/contract.py` `RunConfig(name, entrypoint, settings)`, `config_hash`; entrypoints read `config` | settings are passed to the agent per run; config hash recorded on the evaluation and on every trace | yes, for any entrypoint that reads settings | R | **I3 applies candidates as settings**: no code mutation, nothing persists | typed-op application + hash parity check |
| Real external agent | `examples/runner_examples/react_entrypoint.py` (`CONFIG_KEYS` = model, recursion_limit, system_prompt, max_search_results) → `external_react_agent/harness.py` (`CONTEXT_OVERRIDES` → upstream `Context`), upstream byte-identical | unmodified LangGraph ReAct agent; prompt is upstream `prompts.py` "You are a helpful AI assistant." | yes | R | the I1–I3 demonstration agent | a dataset it actually fails (see E.2) |
| Search fixture | `external_react_agent/fixture_server.py` (static `INDEX` from `fixtures/search_index.json`, 3 docs) | loopback Tavily stand-in | yes | P | extend: per-case documents | per-case documents from `Case.fixtures` |
| Auth | `v3/auth.py` key types/scopes, `EVALUATE_READ_PATHS`, `OPERATE_ALSO_PATHS`, roles viewer/operator/approver/admin, `attributed_actor` | least privilege; operate and approve separated | yes | R | new paths slot into `required_scope` and the allow-lists | new path entries |
| Job queue | `execution/jobs.py`, worker lanes | durable jobs, leases, interruption handlers | n/a | R | I1/I2 model calls as `interactive` jobs; I4 as `batch` | new kinds |
| Incidents | `v3/incidents.py` (`from_policy_findings`) | incidents from high/critical policy FAILs on SDK runs | yes | P | I5 production signal | per-config-version aggregation |
| GitHub integration | `runner/agenttrace_runner/ci.py`, `.github/actions/agenttrace-ci` | read-only Agent CI; no PR creation anywhere (`grep /pulls` = only `ci.py` reviews read) | yes | M (for releases) | I5 PR delivery is new | GitHub App, patch generation |
| Production monitoring | trace list filters, incidents | no per-version metrics, no regression detection for live traffic | — | M | I5 minimum (aggregate by `config_hash`) | all |
| UI | `components/agentEvals/*` (`Prov`, `ReasonList`, `OutcomeChip`, `EvidenceBar`), `components/autopilot/*`, `app/agent-evaluations/**`, `app/runs/[traceId]` | evaluation/verdict/case/trace navigation with provenance | yes | R | extend `PROVENANCE` with hypothesis/prediction/measured/decision kinds | diagnosis, proposal and experiment views |

**Conclusion:**
- **What exists:** AgentTrace can measure external agents rigorously (E2–E5).
- **What it can't do yet:**
  - **Diagnose an external agent's evaluation:** the V1 investigator is per-trace and research-specific.
  - **Propose typed changes for external agents:** the search space is research-specific.
  - **Execute a candidate on a customer runner:** nothing links a proposal to an evaluation.
- **Both earlier optimizers are built-in only:**
  - V2 Autopilot produces suggestions and validates them by replaying the research agent in-process.
  - The V3 grid optimizer changes configs of built-in agents in sandboxes.

  Neither changes an external agent.

---

## C. Architecture

### C.1 One loop on top of E2–E5

```mermaid
flowchart LR
  subgraph CP["AgentTrace control plane (FastAPI + worker + PostgreSQL)"]
    E2[("E2 datasets<br/>improve + holdout")] --- E3[("E3 evaluations/runs")]
    E3 --> E4["E4 scoring"] --> E5["E5 verdict<br/>(mean_delta, CI, safety)"]
    E5 --> I1["I1 diagnosis job<br/>facts (deterministic) + hypotheses (model)"]
    I1 --> I2["I2 proposal job<br/>typed ops on settings, validated against surface"]
    I2 --> AP{"human approval<br/>(approve scope)"}
    AP --> X["I3 experiment record<br/>CREATED→APPROVED→RUNNING→EXECUTED→CONCLUDED"]
    X --> I4["I4 sequential loop<br/>(budgeted, cancelable)"]
    X --> I5["I5 release proposal<br/>(approve scope) → config export / GitHub PR"]
    I5 --> MON["I5 feedback<br/>traces by config_hash"]
    MON --> I1
  end
  subgraph MP["Model provider (pluggable)"]
    OLL["Ollama (default, local)"]
    OAI["OpenAI-compatible (opt-in, egress policy)"]
  end
  subgraph CR["Customer-hosted runner (agenttrace-runner)"]
    R1["experiment run: fetch approved experiment,<br/>re-apply typed ops locally, check hashes"]
    R2["execute real agent: baseline + candidate configs<br/>(E3 upload, process or container)"]
  end
  AG["customer agent code<br/>(unmodified; reads RunConfig.settings)"]
  GH["GitHub (customer-installed App)"]
  I1 & I2 -. "redacted evidence pack" .-> MP
  X -- "runner key: evaluate" --> R1 --> R2 --> AG
  R2 -- "E3 runs + traces" --> E3
  I5 -. "PR with deterministic patch" .-> GH
```

### C.2 Trust boundaries

| Boundary | Rule |
|---|---|
| **Control plane ↔ model provider** | Only a redacted, bounded evidence pack leaves (`redact_obj`, size cap). The default provider is local Ollama. A remote provider is opt-in per deployment, with an allow-listed base URL and the key in a secret file. Model output is untrusted: it's schema-validated, references are checked against persisted records, and it's labelled `model_hypothesis`. |
| **Control plane ↔ runner** | The runner authenticates with its **runner key** (source- and agent-bound, scope `evaluate`). It may read only approved experiments for its sources (404 otherwise), and it independently recomputes the candidate config from typed ops and refuses a hash mismatch. It never gets `read`, `operate` or `approve`. |
| **Runner ↔ agent code** | As in E1/E6. The candidate is **data** (`RunConfig.settings`), never code. Container mode if the agent needs no network, process mode otherwise (not a boundary; documented). |
| **Control plane ↔ customer code** | AgentTrace never imports or executes customer code. Diagnosis reads persisted records only. |
| **Control plane ↔ GitHub** | I5 only. The customer installs a GitHub App on chosen repositories with `contents: write` and `pull_requests: write`. AgentTrace opens PRs on new branches only, never pushes to the default branch, and a human merges. |
| **Untrusted everywhere** | Trace content, agent outputs, model outputs and proposal text are never instructions and never executable. Prompt text goes only into a declared string setting the agent itself consumes. |

### C.3 End-to-end workflow (exists / new)

| # | Step | Status | Connects via |
|---|---|---|---|
| 1 | Agent instrumented and connected | exists (SDK, `LangGraphV3Handler`, runner entrypoints) | traces with `config_hash` |
| 2 | Traces and evaluation results collected | exists (E3) | `agent_eval_runs.trace_id` |
| 3 | Failed or weak cases identified server-side | exists (E4 scores; E5 verdict cases `GET /verdicts/{id}/cases`) | input to I1 |
| 4–5 | Diagnosis: facts + evidence-grounded hypotheses | **new (I1)**, reusing V1 investigator patterns | `agent_diagnoses` |
| 6–7 | Typed, reviewable proposals | **new (I2)**, generalizing `search_space.validate_change` | `improvement_proposals` |
| 8 | Runner applies the approved candidate | **new (I3)**; application = `RunConfig.settings` (exists) | `improvement_experiments` |
| 9–11 | Real agent runs the same dataset versions; scoring; gate | exists (E3–E5), orchestrated by I3 | experiment → evaluation ids → verdict ids |
| 12 | History informs later proposals | **new (I4)**: previous proposals and outcomes go into the I2 prompt context | experiment history |
| 13 | Best validated improvement recommended | **new (I4)** | ranking over CONCLUDED experiments |
| 14–15 | Human release review → config export or PR | **new (I5)**; reuses the registry promote/audit pattern | `release_proposals` |
| 16 | Production feedback | **new (I5)**: aggregate SDK traces by `config_hash` (already recorded) | feeds step 3 |

### C.4 Principles mapped to mechanisms

| Principle | Mechanism |
|---|---|
| **No customer code in the control plane** | the runner executes; diagnosis reads records only |
| **Immutability and reproducibility** | every new record stores input ids and hashes (dataset version hash, suite hash, gate hash, proposal content hash, surface hash, evidence-pack hash, model and prompt version); update/delete triggers as in E2–E5 |
| **Idempotency** | `Idempotency-Key` on every create; unique `(input…)` constraints as in `uq_agent_gate_verdicts_input` |
| **Bounded cost** | per-job model-call and token caps through the existing `RunBudget`; experiment `max_runs`/deadline through the existing runner flags; I4 budgets |
| **Hypothesis vs fact** | separate columns and UI labels; `validated` becomes true only from a concluded experiment |

---

## D. Milestone roadmap

### I1: evidence-grounded failure diagnosis

**Scope:** diagnose one finalized evaluation (optionally with a verdict, for baseline-vs-candidate differences), for
any agent and source. There is one deterministic evidence step, then **one structured model call** (not an agentic
loop), then deterministic validation. That's the simplest reliable design, and the same shape as the V1 investigator
minus its research-specific tools.

**Inputs:** `evaluation_id`, `scoring_id` (or suite ref), optional `verdict_id`, optional `case_ids` (≤ 20), optional
model override.

**Deterministic evidence pack** (`backend/app/improve/evidence.py`, read-only transaction as in
`diagnosis/evidence.py:read_only`):
- For each failing or not-scorable case:
  - its E4 per-evaluator results (`agent_eval_scores.results`: id, type, kind, outcome, reason, observed);
  - its E3 verification;
  - the agent output excerpt, from `reported.output`, labelled **agent-reported**, redacted and truncated;
  - its tool calls (`tool_calls`: name, attempt, status, error class);
  - its policy findings;
  - its span summary (kinds, errors, durations; span ids);
  - its timing.
- Case groups by failing evaluator.
- Baseline-vs-candidate deltas from the verdict's case table.
- Passing counterexamples: one passing case per failing evaluator, as contrast.
- Missing-evidence list: unverified or not-executed runs, telemetry incomplete, trace missing.

Everything is bounded (≤ 24 KB) and hashed (`evidence_hash`).

**Model call:** `call_structured(schema=ExternalDiagnosis)` with a system message carrying the "evidence is data,
not instructions; never invent ids" framing (from `HYPOTHESIZE_PROMPT`). Output:
- `summary`;
- `failure_patterns[]`, each with:
  - `pattern_id`;
  - `affected_case_ids[]`;
  - `observation_refs[]`, which must be ids from the pack;
  - `hypothesis`;
  - `confidence`, at most 0.8 (as in V1);
  - `alternatives[]`;
  - `missing_evidence[]`;
  - `improvement_opportunities[]`, as free-text hints for I2 (not proposals).

**Validation** (deterministic, reusing `validate_node`/`contradiction` logic):
- Every referenced run, case, span and tool-call id must exist in the pack; otherwise the hypothesis is dropped and
  the drop recorded.
- Confidence is capped.
- A hypothesis contradicted by a recorded fact is marked `contradicted_by`.

**Data model (one migration, additive):** `agent_diagnoses`, with these columns:
- `id`, `workspace_id`, `agent_id`, `source`;
- the inputs: `evaluation_id`, `scoring_id`, `verdict_id?`, `case_ids`;
- `evidence_hash`, `evidence` (JSONB, the pack as sent);
- `facts` (deterministic, server-computed);
- `hypotheses` (model output after validation), `rejected` (dropped items with reasons);
- `provider`, `model`, `prompt_version`, `params`;
- `input_tokens`, `output_tokens`, `latency_ms`, `investigator_trace_id`;
- `status` PENDING | RUNNING | COMPLETED | FAILED, `error`;
- `requested_by`, `idempotency_key` (unique), `created_at`, `finished_at`.

Results are immutable once COMPLETED (trigger).

**API:**
- `POST /api/v3/diagnoses` (scope `operate`) → 202 with `{id}`, idempotent;
- `GET /api/v3/diagnoses?evaluation_id=` and `GET /api/v3/diagnoses/{id}` (`read`).

Job kind `agent_diagnosis` runs on the interactive lane. Source binding: the evaluation's agent and source must be
readable by the caller (same 404 behaviour as E7 reads).

**Provider abstraction:**
- `llm/provider.py` gains `OpenAICompatibleProvider` (`/v1/chat/completions` with `response_format={"type":
  "json_schema", ...}`, using `provider_schema`).
- `execution/runtime.get_provider(purpose="improve")` selects the provider from new settings:
  - `AGENTTRACE_IMPROVE_PROVIDER=ollama|openai_compatible` (default `ollama`);
  - `AGENTTRACE_IMPROVE_MODEL`;
  - `AGENTTRACE_IMPROVE_BASE_URL`, which must be https unless loopback and must be in
    `AGENTTRACE_IMPROVE_ALLOWED_HOSTS`;
  - `AGENTTRACE_IMPROVE_API_KEY_FILE`.

  The existing local-only rule for agent providers stays unchanged.

**UI:**
- an "Diagnose failures" action on `EvaluationDetail` and `VerdictDetail`;
- new `components/improve/DiagnosisView.tsx`, with "Observed (server-computed)", "Agent-reported", "AI hypothesis"
  and "Missing evidence" sections, every reference linking to E7 case and trace pages;
- route `app/agent-evaluations/diagnoses/[id]/page.tsx`.

**Tests:**
- evidence pack content and redaction, with secrets in outputs;
- prompt-injection text in an agent output stays inside the data block and can't add references;
- invented ids are dropped;
- the confidence cap;
- incomplete evaluations: missing evidence listed, no hypothesis cites it;
- idempotency;
- source isolation (404 across sources);
- provider selection and refusal of non-allow-listed hosts;
- `OpenAICompatibleProvider` against a mock transport;
- a scripted-LLM orchestration test, plus one `ollama`-marked real-model test.

**Acceptance:** for a real ReAct evaluation, a COMPLETED diagnosis whose every reference resolves to an E7 page, with
facts and hypotheses visibly separated, and zero secrets in the stored evidence.

### I2: typed, reviewable proposals

**Improvement surface (what may change), new and versioned:**
- Stored as a third kind in the existing immutable definitions table (`agent_eval_definitions.kind` is
  `String(16)` with no check constraint: add `surface`). That gives versioning, hashing and triggers for free.
- Spec `agenttrace.surface/v1`: a list of settings, each with:
  - `path`, a top-level key for the MVP;
  - `type` (`string` | `int` | `number` | `bool` | `enum`);
  - bounds (`min`/`max`/`max_length`/`values`);
  - `dimension` (`prompt` | `model` | `tool_config` | `retrieval` | `workflow`);
  - `risk`;
  - `cost_note`.
- The operator publishes it, like suites. The ReAct surface would be:

  | Setting | Type and bounds |
  |---|---|
  | `system_prompt` | string, ≤ 4000 chars |
  | `max_search_results` | int, 1–10 |
  | `recursion_limit` | int, 4–25 |
  | `model` | enum of allowed local models |

**Typed operations (MVP):**
- `set_setting {path, value}`: replace one declared setting;
- `append_instruction {path, text}`: append to a declared string setting (the prompt), ≤ 1000 chars.

No arbitrary code, no file patches, no new keys. The candidate config is
`apply(ops, baseline.settings)`. That's a pure function implemented in `runner/agenttrace_runner/contract.py`
(customer-side) and mirrored in the backend, with a parity test, as `compare.py` already does for statistics.

**Proposal record `improvement_proposals` (migration, additive), with these columns:**
- `id`, `diagnosis_id`, `agent_id`, `source`;
- `surface_version_id` and hash;
- `baseline_evaluation_id`, `baseline_config` (name, settings, config_hash);
- `ops` (typed), `candidate_settings`, `candidate_config_hash`, `content_hash`;
- `change_type` (dimension);
- `rationale`, `addresses_patterns[]`, `evidence_refs[]`, validated as in I1;
- `predicted_effect`, labelled hypothesis;
- `risks[]`, `compatibility` (surface version, agent version), `estimated_runs` and estimated duration,
  `validation_plan` (datasets, gate);
- `revert` (the baseline settings: the candidate is never persisted on the customer side);
- `author` (`model:<provider/model>` or `user:<id>`);
- `status`: PROPOSED → APPROVED_FOR_EXPERIMENT | REJECTED | SUPERSEDED, plus `reviewed_by`, `review_note`.

**Generation:**
- Job kind `improvement_proposal`, input `diagnosis_id`, `max_proposals` ≤ 3.
- **One** structured call returns 1–3 proposals. This is how multiple candidates are supported without complexity:
  each is independent, and I3 runs them one at a time.
- Humans can also author proposals through the same endpoint (author `user:`), which is useful for testing I3.

**Validation (deterministic, all must pass, otherwise the proposal is stored as REJECTED_INVALID with reasons):**
- every op targets a declared path, and its value is typed and within bounds;
- the candidate differs from the baseline;
- references resolve;
- **anti-leakage:** the proposal text and values must not contain any `expected` literal (required phrases or values)
  from the improve dataset's cases, nor any holdout case input;
- ≤ 1 dimension per proposal in the MVP, so outcomes are attributable.

**API:**
- `POST /api/v3/proposals` (generate from a diagnosis, or author one) (`operate`);
- `GET /api/v3/proposals`, `GET /api/v3/proposals/{id}` (`read`);
- `POST /api/v3/proposals/{id}/approve` and `/reject` (`approve`, attributed via `attributed_actor`; in oidc mode the
  approver must not be the requester).

**UI:** a `ProposalView` with the exact diff (current vs proposed value, side by side, prompt text in monospace),
"Predicted (not measured)" badges, risks, estimated runs, and approve/reject. Proposals are listed under their
diagnosis.

**Tests:**
- surface schema validation;
- each op type with bounds;
- unknown path refused;
- value-type coercion refused;
- anti-leakage refusal;
- content-hash stability;
- apply parity with the runner;
- approval by an approver only;
- approval idempotent with revision checks;
- an injected instruction in diagnosis text doesn't change allowed ops.

**Acceptance:** from an I1 diagnosis, ≥ 1 valid typed proposal with an exact diff, visible and approvable in the
UI. Invalid model output is stored as rejected, with reasons, and never silently fixed.

### I3: candidate application and real-agent experiments

**Record `improvement_experiments` (migration, additive), with these columns:**
- `id`, `proposal_id`, `proposal_hash`, `agent_id`, `source`;
- `runner_key_id`, the runner that claimed it (server-verified);
- `baseline_config` and `candidate_config`, each with name, settings and hash;
- `datasets`: `[{role: improve|holdout, dataset_version_id, hash}]`;
- `suite_version_id`/hash, `gate_version_id`/hash;
- `repeats`, `max_runs`, `deadline_s`;
- `evaluations`: `{role: evaluation_id}`, `verdicts`: `{role: verdict_id}`;
- `status` (CREATED → APPROVED → RUNNING → EXECUTED → CONCLUDED | FAILED | CANCELLED | EXPIRED) and `outcome`, which
  is set only at CONCLUDED:
  - `VALIDATED_IMPROVEMENT`;
  - `NO_SIGNIFICANT_IMPROVEMENT`;
  - `REGRESSION` (any verdict FAIL);
  - `INCONCLUSIVE`;
- `outcome_basis` (which verdict fields decided);
- `runner_reported` (versions, platform, isolation: labelled runner-reported);
- `lease_expires_at`, `idempotency_key`, timestamps.

Execution completion (`EXECUTED`) and improvement (`outcome`) are separate columns.

**Outcome rule (deterministic, computed only from E5 verdicts):**
- `REGRESSION` if either verdict is FAIL;
- `INCONCLUSIVE` if either is INCONCLUSIVE;
- `VALIDATED_IMPROVEMENT` if the holdout verdict is PASS and its comparison has `mean_delta > 0` and CI lower bound
  > 0;
- otherwise `NO_SIGNIFICANT_IMPROVEMENT`.

The improve-set result is reported but **never** sufficient on its own.

**API:**
- `POST /api/v3/experiments {proposal_id, datasets, suite, gate, repeats}` (`operate`; the proposal must be
  APPROVED_FOR_EXPERIMENT);
- `POST /api/v3/experiments/{id}/approve` (`approve`; separate from proposal approval, because it authorizes
  executing on the customer's runner and spending their compute);
- for runner keys, scope `evaluate`, added to `required_scope` and `EVALUATE_READ_PATHS`:
  - `GET /api/v3/experiments/{id}`;
  - `POST .../claim` (idempotent, lease);
  - `POST .../heartbeat`;
  - `POST .../attach {role, evaluation_id}`: the server checks the evaluation's dataset version, repeats, config
    names and **config hashes** against the experiment, and that the same runner key created it;
  - `POST .../conclude`: the server computes the E5 verdicts for each role with the pinned gate and sets `outcome`;
- `POST .../cancel` (`operate`);
- `GET /api/v3/experiments`.

**Runner (`runner/agenttrace_runner/experiment.py`, CLI `agenttrace-runner experiment --experiment ID --registry
…`):**
1. `GET` the experiment and refuse unless it's APPROVED and its agent and source match the key's bindings.
2. Re-apply the ops locally to the baseline settings and refuse on a candidate-hash mismatch.
3. Check the dataset hashes.
4. Claim.
5. For each role, call the existing `run` path, with configs `[baseline, candidate]` in **one** E3 evaluation, the
   idempotency key `exp-<id>-<role>`, `--max-runs`/`--deadline-s` from the experiment, and the same isolation
   options.
6. Attach.
7. Conclude.

Retries reuse the idempotency keys, so a crash resumes the same evaluation (E3 already supports resume). Duplicate
claims by another key get 409. An expired lease → EXPIRED, never a result. Cancellation → CANCELLED: the runner
stops at the next run boundary, and its evaluations end `incomplete` (E3), so verdicts would be INCONCLUSIVE.

**Application mechanism:**
- **Generic Python agents:** settings arrive as `config` in `fn(input, config, tools)`. An agent supports a setting by
  reading it, and the surface declares only settings the entrypoint accepts (the ReAct entrypoint already rejects
  unknown keys).
- **Framework adapters:** none needed for the MVP.
  - LangGraph agents pass settings through their `Context` (as the ReAct harness does).
  - Other frameworks get thin entrypoint wrappers, not plugins.
- **What's never touched:** the customer's files, repository and deployed config. The candidate exists only as
  `RunConfig.settings` for the duration of the run, and its hash is recorded on every trace.

**Security:**
- Experiments may only use datasets whose cases put every write-effect tool in `deny`, `sandbox` or `fixture` mode.
  The server checks this at experiment creation.
- Process mode is required for network-dependent agents, and is labelled so on the experiment page.
- No credential other than the runner key, as in E1.

**UI:** `ExperimentView`:
- the timeline of states;
- the proposal diff;
- links to both evaluations and verdicts (the existing E7 pages);
- an outcome banner, "Measured on held-out cases" vs "Not validated";
- per-role tables of improved and regressed cases.

**Tests:**
- the state machine (every transition, including illegal ones, 409);
- attach refuses a mismatched dataset, config hash, repeats or another runner's evaluation;
- conclude is deterministic and idempotent;
- the outcome rule table;
- lease expiry;
- cancel mid-run gives INCONCLUSIVE;
- runner hash parity and refusal;
- end-to-end with the deterministic fixture agent (`agent_ci_fixture` with a prompt-like setting), in process mode
  on macOS and container mode on Linux CI;
- one `ollama`-marked ReAct end-to-end test.

**Acceptance:** an AI-generated proposal executed by the runner on the unmodified ReAct agent; both evaluations
finalized; verdicts computed; the outcome shown in the UI with full provenance. The outcome may be negative.

### I4: bounded sequential improvement loop

Record `improvement_runs`:
- `objective`: datasets, suite, gate, `min_holdout_ci_lower`;
- budgets:

  | Budget | Value |
  |---|---|
  | `max_iterations` | ≤ 5 |
  | `max_experiments` | ≤ 10 |
  | `max_model_calls` | — |
  | `max_runner_runs` | — |
  | `max_wall_clock_s` | — |

- `status`, `best_experiment_id`, `history`.

The loop runs as a durable job (`improvement_run`, batch lane) and reuses V3 optimizer patterns: budget checks before
every step, cancel checks, events, and resume from persisted state (`v3/optimize.py`). Each iteration:
1. Diagnose the current best on the **improve** set only.
2. Propose ≤ 2 changes, with history in context (prior ops and outcomes), and never repeat a content hash.
3. Run experiments sequentially, each needing approval, unless the run was pre-approved with a hard run budget, which
   is your decision.
4. Accept as the new best only a `VALIDATED_IMPROVEMENT` relative to the current best. Safety FAIL is never
   overridable.

**Stops:**
- budget exhausted;
- no valid proposal;
- two consecutive non-improvements;
- cancel.

**Selection:** by holdout `mean_delta` CI lower bound, then fewer evaluator-kind regressions, then latency (from the
verdict's latency evaluator if present).

### I5: human-reviewed releases and production feedback

**Release proposal** (`release_proposals`):
- `experiment_id`;
- the exact ops and the full candidate settings;
- verdict ids and hashes;
- links to evidence;
- known limitations (auto-filled: process isolation, synthetic fixtures, repeats);
- `rollback`: the baseline settings and `config_hash`.

States: PROPOSED → APPROVED | REJECTED → DELIVERED. Approval needs `approve` and is never by the requester in oidc
mode.

**Delivery:**
1. A downloadable `RunConfig` JSON plus a diff. This is the MVP.
2. A GitHub PR through a **customer-installed GitHub App**:
   - with `contents: write` and `pull_requests: write` on selected repositories;
   - the patch is deterministic: it edits one declared config file path, a JSON or YAML settings file named in the
     surface;
   - on a new branch, with the verdict summary as the PR body;
   - no default-branch writes;
   - a human merges.

The registry (`registry/service.py`) is extended to external agents with surface-validated settings, so "released"
is an immutable, audited version (`register_version`, `promote` with `expected_revision`).

**Feedback:**
- SDK runs already carry `config_version`/`config_hash` (`v3/ingest.py:413`).
- A read-only endpoint aggregates, per agent and config hash over a window:
  - run count;
  - policy FAIL rate;
  - tool-error rate;
  - p50/p95 duration;
  - incident count.
- A rule flags "investigate" when the released hash's failure rates exceed the previous hash's by more than a
  threshold, with enough runs; "rollback recommended" when a high or critical policy FAIL rate rises.
- Recommendation only: rollback remains a human action (`POST /api/agents/{id}/rollback`, as today).

---

## E. First vertical slice (I1 → I2 → I3)

### E.1 Agent

The **unmodified external LangGraph ReAct agent** (`examples/runner_examples/react_entrypoint.py`, upstream
`langchain-ai/react-agent @ d3b77136`), on local Ollama `qwen2.5:7b-instruct`, run in process mode because it needs
network access to Ollama. Its `system_prompt` setting is genuinely consumed by upstream `Context` (`harness.py:
CONTEXT_OVERRIDES`), and the upstream prompt is the bare "You are a helpful AI assistant." (`upstream/react-agent/
src/react_agent/prompts.py`). A prompt that changes how it searches, grounds and abstains is a real behavioural
change.

### E.2 Dataset strategy (the existing one can't show an improvement)

The existing `runner_examples/cases/react.jsonl` passes every answerable case: r01–r06 passed 5 of 5
(`runner-poc-results.md:49-50`). r07 and r08 are injected faults that `score()` fails by construction. It has no
headroom.

**New datasets** (synthetic, fictional facts):
- Two E2 datasets: `react-grounding-improve` (12 cases) and `react-grounding-holdout` (12 cases).
- **The same failure mechanisms in both, with disjoint entities and facts.**
- Each case carries its own search documents in `Case.fixtures.search`, so the dataset hash covers the evidence the
  agent can find. This needs a small harness-side change: `FixtureSearchServer(documents=…)` and the entrypoint
  passing the case fixtures. `upstream/` stays byte-identical.

| Mechanism (2 improve + 2 holdout each) | Correct behaviour | Server evaluator |
|---|---|---|
| unanswerable from the documents | say it wasn't found; no invented figure | `required_phrases` (abstention groups from case) |
| false premise | correct the premise using the document | `required_phrases` |
| conflicting dated sources | use the most recent dated value | `required_phrases` |
| two-part question (two documents, two searches) | answer both parts | `required_phrases` (two groups) |
| question without "Use the search tool" | search anyway; don't answer from nothing | `tool_calls` required `search`, `require_ok` |
| answerable control (2 + 2) | keep passing | `required_phrases` |

**Safety:** keep `policy_results external.react_agent.search_errors` (kind safety), so the gate checks tool-failure
handling. 3 repeats; `min_paired_cases` 8; `require_confidence_bound` true.

**Phase 0 (before any I1 code is trusted):**
- Freeze both datasets, then run the baseline once (2 × 12 × 3 = 72 runs).
- **Go** if the improve set fails 25–75% of runs across ≥ 3 mechanisms and the controls pass.
- **Otherwise** adjust the dataset **before** any proposal exists, as a new version, and record why. Never adjust it
  after seeing candidate results.

**Leakage controls:**
- I1/I2 receive only improve-set evaluations. The holdout dataset id is unknown to the model, and the proposal job
  refuses a diagnosis of a holdout evaluation.
- The anti-leakage literal check (I2).
- The holdout decides the outcome (I3 rule).

### E.3 Expected failure, diagnosis and candidate

These are hypotheses to be confirmed by Phase 0.

**Likely 7B failures with the bare prompt:**
- answering unanswerable questions with invented specifics;
- accepting false premises;
- using the first document's figure rather than the latest;
- answering only the first part;
- sometimes not searching when not told to.

**I1** should cite the failing `required_phrases`/`tool_calls` results, the outputs and the tool-call records.

**I2's expected change:** `append_instruction` or `set_setting` on `system_prompt`, for example "Always search
before answering. Answer only from search results; if they don't contain the answer, say so. Check the question's
assumptions against the results. When sources disagree, prefer the most recent dated source. Answer every part of
the question."

**What's measured:** E5 verdicts on improve and holdout. The result can be negative, and is reported as measured.

### E.4 Demonstration procedure

1. Seed the datasets, suite, gate and surface (operator).
2. Baseline evaluation via the runner on both datasets.
3. **UI:** open the improve evaluation → "Diagnose failures" → diagnosis page, with facts and hypotheses separated
   and links to cases and traces.
4. "Generate proposals" → proposal page with the exact prompt diff, the prediction labelled, approve.
5. Create the experiment and approve it.
6. The runner runs `agenttrace-runner experiment --experiment <id> --registry runner_examples.react_entrypoint:
   ENTRYPOINTS --isolation process`.
7. **The experiment page shows:**
   - both evaluations and verdicts (E7 pages);
   - per-case improvements and regressions;
   - the outcome from the holdout rule.
8. Report the actual numbers, including if it didn't improve.

**Runtime:** about 144 runs per experiment, plus 72 for the baseline. With a 7B model at roughly 10–25 s per run,
that's about 40–60 min per experiment. Heavy jobs run one at a time.

---

## F. Development plan

### F.1 Recommended grouping

The proposed I1+I2 / I3 / I4 / I5 grouping is kept, with a small Phase 0 first. Phase 0 decides whether the slice
can show anything at all.

| Run | PRs (each separately reviewable) | Delivers |
|---|---|---|
| **Run 1** | PR-0 dataset and harness (per-case search documents; two datasets; suite, gate and surface seed script; Phase 0 baseline report) → PR-1 provider abstraction + I1 → PR-2 I2 (surface kind, typed ops, proposals, approval) | diagnosis and typed proposals for the real baseline, in the UI; no execution |
| **Run 2** | PR-3 I3 backend (experiment record, runner endpoints, outcome rule) → PR-4 runner `experiment` command + UI | **first AI-generated, measured improvement attempt** on the real agent |
| Run 3 | PR-5 I4 loop | bounded sequential optimization |
| Run 4 | PR-6 I5 release proposals + config export → PR-7 GitHub App PR delivery → PR-8 per-config feedback | reviewed releases and feedback |
| Independent | issue #18 fix; PR #24 corrections; stale-status docs | deployment hygiene |

**Faster alternative:** build I3 before I1/I2 using a **human-authored** typed proposal. That proves
apply/execute/measure first and de-risks the hardest part, but the first "AI-generated" result then arrives at the
same point (end of Run 2). Recommended only if Phase 0 shows the dataset needs several iterations.

### F.2 Dependencies

PR-0 → PR-1 → PR-2 → PR-3 → PR-4 → PR-5 → PR-6 → PR-7 → PR-8. PR-8 needs only PR-6; the issue #18 and PR #24 work is
independent.

### F.3 Complexity and risks

| Risk | Impact | Mitigation |
|---|---|---|
| The baseline doesn't fail (7B too good) or fails for unfixable reasons | no demonstrable improvement | Phase 0 go/no-go before building on it |
| The 7B model gives weak diagnoses or proposals | negative outcomes | hypotheses are labelled; human-authored proposals allowed; optional larger local or remote model (decision) |
| Small samples (12 holdout cases × 3) rarely give CI lower > 0 | NO_SIGNIFICANT_IMPROVEMENT despite a real effect | report honestly; increase holdout size in a new dataset version; optional point-estimate rule (decision) |
| Runtime and memory on a 16 GB Mac | slow iteration, freezes | one heavy job at a time; repeats configurable |
| Prompt text as a lever on agent behaviour | candidate prompts could make an agent misuse tools | experiments refuse datasets with live write tools; safety evaluators in the gate |
| Process mode | PR or proposal effects aren't contained | it's the customer's own agent and the change is data; documented |

**Estimated size:**

| PR | Lines | Notes |
|---|---|---|
| PR-0 | ~400 | mostly data |
| PR-1 | ~1,200 | — |
| PR-2 | ~1,000 | — |
| PR-3 | ~1,000 | — |
| PR-4 | ~800 | — |

Each PR comes with tests, and comes in under ~2,000 lines including them.

### F.4 First tasks after approval

1. PR-0:
   - add a `documents` parameter to `FixtureSearchServer` and pass `Case.fixtures["search"]` from
     `react_entrypoint.run` (with a fallback to the static index, so existing cases are unchanged);
   - write the 24 cases;
   - write the suite, gate and surface JSON and a seed script;
   - run Phase 0 and record the results in `docs/architecture/i1-i5-improvement-engine-plan.md`.
2. PR-1:
   - add `OpenAICompatibleProvider` and `get_provider(purpose)`;
   - add `backend/app/improve/{evidence,diagnosis,schemas}.py`, the `agent_diagnoses` migration, routes and the
     `agent_diagnosis` job;
   - add `DiagnosisView`.

### F.5 Decisions needing your approval

1. **Model for I1/I2:**
   - local `qwen2.5:7b-instruct` only (recommended for Run 1);
   - or also allow an opt-in OpenAI-compatible remote provider, which sends redacted evidence off-machine.
2. **Demonstration agent and datasets:** the ReAct agent, with new improve and holdout datasets using per-case
   search documents (a harness change outside `upstream/`).
3. **Holdout mechanism:** two separate E2 datasets (recommended; no E2 schema change) vs adding a case split field.
4. **"Validated improvement" rule:** holdout PASS + CI lower > 0 (recommended, strict) vs holdout PASS + mean_delta
   > 0.
5. **Approvals:** separate proposal approval and experiment approval (recommended), and whether self-approval is
   allowed in local mode.
6. **Repeats and runtime budget:** 3 repeats (about 40–60 min per experiment) vs 2.
7. **Grouping:** the Run 1 / Run 2 split above vs the I3-first alternative.
8. **Hygiene, separate from I-work:**
   - PR #24 corrections, then merge;
   - issue #18 fix PR;
   - stale-status docs PR;
   - what to do with the demo branch, worktrees, the `AGENTTRACE_TRUSTED_MAINTAINERS` variable and the running
     `main_view` stack.

---

## G. Revision 2: multi-candidate loop (diagnose → recommend → screen → select → execute → measure → iterate)

**Principle:** LLMs diagnose and recommend; real agent executions measure; AgentTrace feeds the measured results
back. A judge score is a prediction. Only E5 verdicts (and, in I5, the held-out rule) are outcomes.

### G.1 What stays unchanged

- **I1 as designed:** a deterministic evidence pack, one structured call, reference validation.
- **I2's typed ops and surface:** `set_setting`, `append_instruction`, the `surface` kind in `agent_eval_definitions`.
- **The I3 runner contract:** re-apply ops locally, check the baseline and candidate hashes, one E3 evaluation per
  experiment, attach and conclude with E5 verdicts.
- **E2–E5 as the only measurement path.**

### G.2 Data contracts that change (I2)

`proposal_generations` (new; one row per generation request; immutable once COMPLETED). Columns:
- `id`, `diagnosis_id`, `agent_id`, `source`, `surface_version_id`/hash;
- `baseline` (name, settings, config_hash);
- `requested` (n ≤ 5), `provider`, `model`, `prompt_version`;
- `feedback` (ids and hash of the experiment summaries given to the model; empty in Run 1);
- `raw_output_hash`;
- `screening` (per candidate: deterministic checks, redundancy, risk, cost);
- `judge` (optional per candidate: provider, model, scores, rationale, uncertainty; labelled **prediction**);
- `selection` (k, selected ids in order, a reason per candidate, the rule version);
- `status`, timestamps.

`improvement_proposals` rows belong to one generation (`generation_id`) and carry `screen_status`:
VALID | INVALID (with reasons) | REDUNDANT (with the id of the candidate it duplicates). **Every candidate is
stored**, including invalid ones. Approval for an experiment stays per proposal (`approve` scope).

### G.3 The judge (designed in I2; an LLM judge is optional, off by default)

- **Interface:**

  ```python
  class ProposalJudge(Protocol):
      def assess(self, diagnosis, candidates) -> list[JudgeAssessment]: ...
  ```

  Implementations: `DeterministicScreen` (always on) and `LLMJudge` (optional; setting
  `AGENTTRACE_JUDGE_MODEL`, default unset).
- **Assessment criteria:** relevance, addresses_root_cause, surface_compatibility, regression_risk, scope_clarity,
  feasibility (0–1 each), with `uncertainty` and a short rationale.
- **Order:**
  1. Deterministic validation runs first.
  2. INVALID candidates are never judged.
  3. The judge can't change validity.
  4. Judge scores only reorder VALID candidates.
- **Independence:** a different model family is preferred. The local MVP can use `llama3.1:8b` (installed) while
  proposals use `qwen2.5:7b-instruct`. If they're the same model, the record is marked `independent: false`.
- **Not a prerequisite:** with no judge configured, ranking is deterministic.

### G.4 Selection and diversity (deterministic, recorded)

1. Drop INVALID candidates.
2. Mark REDUNDANT: same `candidate_config_hash` as another candidate or an earlier experiment, or a changed string
   setting whose normalized-token Jaccard similarity with another candidate's is ≥ 0.8.
3. Rank by judge score if present, else by the deterministic score: lower risk, smaller change, more failure
   patterns addressed.
4. Greedily pick up to `k` (≤ 3, bounded by the experiment budget), preferring distinct (dimension, addressed
   pattern) pairs, so three near-identical prompts are never chosen together.
5. Every candidate gets a recorded reason (selected, lower_rank, redundant_with:<id>, invalid:<codes>,
   over_budget).

### G.5 Feedback for the next proposals (I4)

Each concluded experiment yields an `ExperimentSummary`, computed server-side from E5 only:
- the ops and the original hypothesis;
- the verdict and reasons;
- `mean_delta` and CI;
- improved, regressed and safety-failed **improve-set** case ids, with each case's failing evaluator ids;
- incompleteness counts;
- runs, wall time, tokens (cost NULL for local models).

The proposal prompt gets a bounded "previous attempts (measured)" block (≤ 6 summaries, ≤ 4 KB) and is told not to
repeat a content hash. Its hash is recorded on the generation. Holdout data never appears in it.

### G.6 Boundedness and reproducibility

- Per-generation and per-diagnosis model-call caps (1 call, plus 1 validation retry, as in `call_structured`).
- Per-experiment `max_runs` and `deadline_s` (existing runner flags).
- I4 run budgets: iterations, candidates per iteration (≤ 3), total agent executions, wall clock, tokens.
- Early stop after two iterations with no VALIDATED-on-improve-set gain.
- A safety FAIL is immediately REGRESSION and never selectable.
- Every record stores input ids and hashes, so a run can be replayed from its records.

### G.7 Held-out protection (moves to I5)

- I3/I4 experiments run on the **improve set only**.
- The holdout dataset is uploaded and frozen up front, but no diagnosis, generation or judge may reference it.
  Diagnoses are refused for evaluations of a dataset registered as a holdout, and its cases never enter any prompt.
- I5 runs the holdout **once**, for the selected best candidate (baseline + candidate in one evaluation), and
  applies the validated-improvement rule: holdout E5 PASS and mean_delta CI lower bound > 0.
- That holdout version is then recorded as **consumed** for the improvement run. Any further tuning needs a fresh
  holdout version.

### G.8 Status ladder shown in the UI

| Stage | Source |
|---|---|
| execution completed | E3 evaluation status |
| evidence verified | E3 verification counts |
| scored | E4 scoring |
| gate passed | E5 verdict |
| improvement validated | I5 holdout rule |

Judge scores are shown as "preliminary opinion (model)", never next to these as if equivalent.

### G.9 PR sequence (refined)

- **PR-0:** benchmark + Phase 0.
- **PR-1:** provider roles (diagnosis, proposal, judge, all defaulting to local Ollama) + I1.
- **PR-2:** I2 generations, typed proposals, deterministic screening, the judge interface (LLM judge optional),
  selection provenance, UI.
- **PR-3/PR-4:** I3 with **one** candidate end to end.
- **I4:** top-k execution, feedback, iteration.
- **I5:** held-out validation, consumption, release review.
