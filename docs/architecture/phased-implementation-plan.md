# AgentTrace v2 platform: phased implementation plan

Status: **proposed, awaiting review** · Date: 2026-11-17 · Depends on: `current-system-audit.md`, `agenttrace-v2-rfc.md`.
Paths marked *(new)* don't exist yet; all others were verified on `main` @ `960bad9`.

> **Update 2026-11-17 (proposed, AD-11):** the milestone order in "Ordered roadmap" below is superseded by the
> reordered roadmap in `architecture-decisions.md` §4:
> - runner proof of concept in parallel with M1;
> - runner MVP as M2, giving the first end-to-end external-agent evaluation demo;
> - tenancy M3, Agent CI M4, OIDC M5, OTLP M6.
>
> The phase contents below are unchanged. The detailed M1 plan is in `m1-implementation-plan.md`, and the proof of
> concept is in `runner-poc.md`. The original order is kept for reference until the reorder is approved.

**Rules for every phase:**
- Additive migrations only.
- V1/V2/V3 compatibility tests stay green.
- Every phase ends with CI green and a written acceptance check.
- No phase relaxes an existing policy, release invariant, dataset or partition.

```mermaid
flowchart LR
  P1["Phase 1<br/>Infra + security foundation"] --> P2["Phase 2<br/>Universal observability + OTel"]
  P1 --> P3["Phase 3<br/>Evaluation platform + runners<br/>(ends with Agent CI)"]
  P2 --> P3
  P3 --> P4["Phase 4<br/>Diagnosis + candidate generation"]
  P4 --> P5["Phase 5<br/>Closed-loop improvement"]
  P3 --> P6["Phase 6<br/>GitHub, release, monitoring, hardening"]
  P5 --> P6
```

Recommended change to the brief's order: the **GitHub check-run part of Phase 6 (Agent CI) moves to the end of Phase
3**. It needs only runners, evaluators and gates, and it's the first commercially usable deliverable. PR generation
for code patches stays in Phase 6.

---

## Phase 1 — Production infrastructure and security foundation

**Goal:** the existing system can run as separate, containerized, authenticated, tenant-scoped services, and
CI verifies every change.

**Dependencies:** none.

**Modules likely to change**
- `backend/app/main.py`: stop starting the worker by default in production; factory reused by the worker.
- `backend/app/execution/worker.py`: graceful shutdown (SIGTERM drains, leases released).
- `backend/app/worker_main.py` *(new)*: worker entrypoint.
- `backend/app/core/config.py`:
  - environment-driven paths (no repo-relative defaults in production);
  - configurable provider allow-list;
  - refuse `auth_mode=local` on a non-loopback bind.
- `backend/app/auth/` *(new)*: users, workspaces, memberships, roles, OIDC login, sessions. `v3/auth.py` API keys
  move under it (compatible).
- `backend/app/db/models.py`, `backend/app/db/session.py`: `workspace_id` on all tenant tables;
  `SET LOCAL app.workspace_id` per transaction.
- `backend/alembic/versions/` *(new migrations)*: workspace columns, backfill, RLS policies, users/memberships tables.
- `backend/app/api/*`: workspace dependency on every router; role checks (approve endpoints require `approver`).
- `backend/app/registry/service.py`, `backend/app/autopilot/review.py`: actor = authenticated identity.
- `frontend/`: login, workspace switcher, session handling in `lib/api.ts`.
- `backend/Dockerfile`, `frontend/Dockerfile` *(new)*; `docker-compose.yml` (add api, worker, web; keep Postgres).
- `.github/workflows/ci.yml` *(new)*.

**Tasks**
1. CI: ruff, mypy, backend pytest against a Postgres service container, Vitest, typecheck, lint, Playwright smoke
   against the compose stack. Cache dependencies. Real-model (`ollama`) tests stay manual.
2. Container images for api/worker (one image, two commands) and web. Health (`/api/health`) and readiness (DB +
   migrations at head) endpoints.
3. Split the worker into its own process. Keep an `in_process` mode for development.
4. Tenancy:
   - Add `workspace_id` (default `'default'`) to every tenant table and backfill.
   - Add composite indexes starting with `workspace_id`.
   - Add RLS policies, applied to an application DB role (not the owner).
5. Identity: OIDC via a maintained library, local accounts for self-hosted, roles. API keys gain a workspace
   binding (exists in schema) and keep scopes.
6. Audit actor = authenticated principal everywhere. In local mode, keep today's behaviour, labelled
   `local-user`.
7. Fix the two known data-honesty issues:
   - Distinct-operation counters on traces (keep the span counters, add `tool_execution_count`,
     `failed_tool_execution_count`).
   - A `superseded` event for recommendations made under an older gate policy.

**Acceptance criteria**
- A PR to `main` runs CI automatically, and a failing test blocks the merge.
- `docker compose up` starts postgres, api, worker and web from images. Killing the worker doesn't affect API
  availability, and its leased jobs re-queue after lease expiry.
- A request authenticated for workspace A reading a workspace-B id gets 404, both through the API and with direct SQL
  as the app role (RLS test).
- Promotion without the `approver` role returns 403. The audit event carries the real user id.
- The full existing test suite passes unchanged in `local` mode.

**Tests**
- RLS isolation tests (per tenant table, generated).
- Auth flow tests with a fake OIDC provider.
- Worker shutdown/lease-recovery test.
- Migration up/down tests on a copy of the dev DB.
- Container smoke test in CI.

**Migration concerns**
- Backfill on large tables (spans): batch it, and add the column with a default before setting NOT NULL.
- RLS requires the app to connect as a non-owner role. Migrations run as owner.
- Existing API keys map to workspace `default`.

**Risks**
- RLS mistakes leaking data. Mitigation: deny-by-default policies and generated tests for every table.
- SQLAlchemy session handling with `SET LOCAL`. Mitigation: one `session_scope` entry point (exists) sets it.
- OIDC scope creep. Keep it to login + roles, with no user-management UI beyond invite/remove.

---

## Phase 2 — Universal agent observability and OpenTelemetry

**Goal:** any agent instrumented with OpenTelemetry (GenAI semantic conventions / OpenInference / OpenLLMetry) or
the SDK shows up as a full trace with tool calls and policies. Ingest stays fast under load.

**Dependencies:** Phase 1 (tenancy, separate worker).

**Modules likely to change**
- `backend/app/v3/otlp.py` *(new)*: OTLP/HTTP receiver (protobuf + JSON) and mapping table (RFC §4.2), using
  `opentelemetry-proto`.
- `backend/app/v3/ingest.py`:
  - staging table write + acknowledge;
  - normalization moves to a job;
  - `_evaluate_finished` becomes the `posthoc_eval` job.
- `backend/app/v3/contracts.py`: `run.config_version`, `run.model`, `run.origin`, `payload_ref`.
- `backend/app/tracing/store.py`, `tracing/queries.py`: read through the canonical event model. V1 spans are exposed as
  span events (a view or dual-read during transition).
- `backend/app/storage/` *(new)*: object-storage client (S3 API; MinIO in compose).
- `backend/alembic/versions/` *(new)*: `ingest_batches`, partitioned span/event tables (new partitioned tables + copy +
  swap, or partition new data only), retention settings.
- `sdk/agenttrace_sdk/`: optional OTLP exporter; `config_version` / `origin` on `trace_run`; `active_config()` helper.
- `frontend/app/runs/*`: origin badge, model/config header for SDK runs, cursor pagination; SSE for live traces.

**Tasks**
1. OTLP receiver + attribute mapping. Unknown attributes are preserved and counted, and tool effect defaults to `unknown`.
2. Ingest staging:
   - `POST` writes raw batches, then returns 202 with a batch id.
   - A normalize job applies events with the existing ledger semantics.
   - Posthoc evaluation becomes a job.
3. Unify read paths so the trace page renders V1, V3-SDK and OTLP traces from one query layer.
4. Partition event tables by month. Add retention per workspace. Offload payloads > N KB to object storage.
5. Make run-level `config_version`/`model` part of the contract (optional field; a missing value is shown as unknown).
6. Instrumentation guides plus verified examples: LangGraph via `LangGraphV3Handler` (exists) and via OpenInference;
   one non-LangGraph framework via its OpenInference/OpenLLMetry instrumentor (chosen in review).

**Acceptance criteria**
- The existing unmodified external ReAct agent, instrumented only with an off-the-shelf OpenTelemetry instrumentor
  (no AgentTrace SDK), produces a trace with LLM and tool spans. The `search_errors` policy FAILs on the injected
  HTTP 500 exactly as with the SDK.
- Re-sending the same OTLP batch creates no duplicates.
- Ingest acknowledgement p95 and normalize throughput are measured on reference hardware and recorded. Targets are set
  from that baseline in review, not guessed now.
- All existing V2/V3 ingest tests pass. The trace page renders all three sources.

**Tests**
- Mapping table tests per attribute family.
- Golden OTLP fixtures from real instrumentors.
- Idempotency and out-of-order tests (reuse V3 tests).
- A partition-pruning query test.
- A load test script (not in CI by default).

**Migration concerns**
- Partitioning existing large tables: prefer "new partitioned table for new data + view over old table" to avoid a
  long rewrite.
- Dual-read period for V1 spans.
- SDK backward compatibility (old SDK versions keep working).

**Risks**
- GenAI semantic conventions are still evolving. Mitigation: version the mapping table and keep raw attributes.
- Tool-effect information is absent from OTel. Mitigation: the manifest declares effects, and unknown stays unknown.
- The scope creep of building a tracing product. Mitigation: no new analytics dashboards in this phase.

---

## Phase 3 — Evaluation platform and external-agent execution runners

**Goal:**
- A registered external agent can be executed on a versioned dataset through a customer-hosted runner, with
  virtualized tools.
- Results are evaluated by plugins and compared in paired experiments.
- The phase ends with **Agent CI**.

**Dependencies:** Phase 1; Phase 2 (contract fields, object storage).

**Modules likely to change**
- `runner/agenttrace_runner/` *(new package)*:
  - lease loop, signature verification, heartbeats;
  - adapters `langgraph`, `python`;
  - tool virtualization (`fixture`, `record_replay`, `sandbox`, `deny`);
  - event streaming via the SDK.
- `backend/app/runners/` *(new)*:
  - runner registration and tokens;
  - lease/heartbeat/result endpoints;
  - job kind `run_case`;
  - signed RunRequests.
- `backend/app/execution/jobs.py`: workspace-scoped claim. Jobs claimable by runners vs internal workers (a
  `target` column).
- `backend/app/agents/manifest.py` *(new)*: manifest schema, storage and hashing. Capability computation extended with
  EXECUTE (`backend/app/v3/capabilities.py`).
- `backend/app/evaluation/`:
  - `Evaluator` protocol and entry-point loading *(new `plugins.py`)*;
  - port `correctness.py`, `ir_metrics.py`, grounding and policy-as-metric into plugins;
  - `runner.py` becomes runner-agnostic.
- `backend/app/evaluation/datasets.py`: versioned datasets in object storage; import cases from production traces.
- `backend/app/experiments/`: arms executed via `run_case` jobs (local runner for built-in agents).
- `examples/research_agent`, `examples/refund_agent`, `examples/finance_workflow`: first-party manifests; a built-in
  "local runner" executes them (parity path).
- `backend/app/integrations/github/` *(new)*: GitHub App auth and check runs (Agent CI).
- `frontend/app/`: runners page, datasets page, experiment pages showing runner-executed arms, agent manifest view.

**Tasks**
1. Manifest schema + validation, and capability EXECUTE.
2. Runner protocol (RFC §5), plus the runner package with LangGraph and Python adapters.
3. Tool virtualization. Fixtures come from datasets or recorded traces (record mode captures real read-tool responses
   once; replay mode serves them).
4. Evaluator plugin interface; port the existing evaluators; `policy:<id>` evaluator.
5. Experiments over runner-executed arms (reuse paired stats, inconclusive handling and circuit breaker).
6. Parity:
   - Built-in agents run through the local runner, and their evaluation aggregates must match the in-process
     path on the same config and seed.
   - Where a model is involved, compare per-case outcomes; tolerances are agreed in review.
7. Agent CI: on a PR, run the base and the head on the dataset, gate the result, and post a check run with per-case
   links.

**Acceptance criteria**
- The vendored external ReAct agent is registered with a manifest (`search` = `record_replay`), executed by a locally
  started runner on a ≥ 10-case dataset, evaluated, and compared across two configs in a paired experiment.
  - The upstream source stays byte-identical (the existing SHA-256 test).
  - In fixture/replay mode with egress blocked, the run succeeds; a test proves no outbound connection other than the
    model endpoint.
- A write tool without a declared non-live mode makes the runner refuse the run (`status=refused`). The refusal is
  recorded and the case is not scored.
- Killing a runner mid-experiment loses no case: leases expire and cases re-run.
- Built-in agent parity check passes.
- A sample repository's PR receives an Agent CI check that fails when a seeded regression is introduced and passes
  when it's reverted.

**Tests**
- Runner protocol contract tests (shared fixtures used by server and runner).
- Lease expiry/duplicate-result tests.
- Tool-mode enforcement tests.
- Evaluator plugin conformance tests.
- Parity tests.
- GitHub App tests against recorded API fixtures.

**Migration concerns**
- Job table gains `target` and `workspace_id`. Existing job kinds default to `internal`.
- Existing datasets are imported as version 1 of their dataset with unchanged hashes. Partitions keep their hashes.

**Risks**
- **Side effects of external agents (highest).** Mitigation: deny-by-default for write/irreversible/unknown tools,
  refusals recorded, a documented egress-blocked profile.
- Adapter fragility across framework versions. Mitigation: pin supported versions and run adapter tests per version
  in CI.
- Model nondeterminism making pairs noisy. Mitigation: seeds and temperature where supported, repeated runs as an
  experiment option, and inconclusive stays inconclusive.

---

## Phase 4 — AI diagnosis and actionable candidate generation

**Goal:** diagnosis works on any agent's canonical events, and the improvement agent produces validated, typed
ChangeSets for any manifest.

**Dependencies:** Phase 3 (manifests, evaluators, runner-executed results).

**Modules likely to change**
- `backend/app/diagnosis/rules.py`: split into generic rules (tool errors, budget exhaustion, timeouts, invalid
  outputs, policy FAILs, retry storms) over canonical events, and domain rule packs (research/RAG rules R-series kept
  as a pack).
- `backend/app/diagnosis/investigator.py`, `evidence.py`: evidence tools over the canonical model (still read-only
  transactions); provider from workspace settings.
- `backend/app/llm/provider.py`: `OpenAICompatibleProvider` *(new class)*; per-workspace model config; cost
  accounting fields.
- `backend/app/improvement/` *(new)*: ChangeSet types (RFC §4.5), deterministic proposers, LLM proposer (generalizing
  `autopilot/optimizer.py` `generate_hypotheses` / `generate_candidates` / `validate_candidates`), held-out leakage
  check, proposal-quality metrics.
- `backend/app/prompts/` *(new)*: versioned prompt templates as registry-managed config (generalizing V2's registered
  instruction blocks).
- `frontend/app/diagnoses/*`, a new proposals view.

**Tasks**
1. Generic rule pack over canonical events. Keep R01–R22 as the RAG pack, mapped through the event model.
2. OpenAI-compatible provider; workspace model settings; token/cost accounting where providers report it (unknown
   stays null).
3. ChangeSet schema and validators (knob allow-list, ranges, prompt size/leakage, protected fields).
4. Deterministic proposers (rule-derived, grid seeds) and the LLM proposer with evidence links.
5. Proposal-quality metrics per model.

**Acceptance criteria**
- For the external ReAct agent's injected-HTTP-500 trace, the generic rule pack reports the tool failure
  deterministically (no LLM) with witnesses.
- For a seeded prompt-sensitive failure, the improvement agent produces at least one valid `prompt_patch`. Invalid
  proposals are rejected with a recorded reason.
- No held-out case text appears in any LLM prompt (test, as in V2 today).
- Switching the workspace model from Ollama to an OpenAI-compatible endpoint requires configuration only.

**Tests**
- Rule-pack tests on golden traces.
- Validator tests (protected fields, out-of-range values, leakage).
- Provider contract tests (recorded responses).
- A test that the proposer never receives held-out data.

**Migration concerns**
- Existing diagnoses remain readable. New diagnoses record the rule-pack version.

**Risks**
- LLM proposals that overfit dataset phrasing. Mitigation: the leakage check, held-out discipline, and the generic
  prompt-block policy carried over from V2.
- Weak proposals from small models. Mitigation: deterministic proposers first; measure acceptance rate.

---

## Phase 5 — Closed-loop experimentation and self-improvement

**Goal:** a single orchestrator iterates propose → execute → evaluate → feedback within budgets and stops honestly.
Recommendations pass release gates before a human sees an Approve button.

**Dependencies:** Phases 3 and 4.

**Modules likely to change**
- `backend/app/orchestrator/` *(new)*: unified job (strategy plugins `grid`, `halving`, `llm_guided`), iteration
  state, stop conditions, budget accounting, experiment manifest.
- `backend/app/autopilot/` and `backend/app/v3/optimize.py`: become strategies, or are kept read-only for historical
  jobs.
- `backend/app/optimization/registry.py`, `release.py`: release policies per manifest (safety invariants declared as
  policies/evaluator thresholds); every gated agent defines invariants (no `NOT_DEFINED` for new agents).
- `backend/app/autopilot/partitions.py`: generalized partitions; holdout reuse counting kept.
- `frontend/app/optimize`, `autopilot`: one optimization view with iterations, per-iteration evidence, SSE progress.

**Tasks**
1. Orchestrator state machine (RFC §7) with durable per-iteration state and resume. Runner cases are idempotent.
2. Feedback packet for the improvement agent: tried ChangeSets plus measured deltas, without held-out content.
3. Stop conditions and budgets (iterations, cost, runner minutes, no-improvement streak).
4. Experiment manifest for reproducibility; comparability check between jobs.
5. Port V2 and V3 behaviour as strategies and prove parity on historical scenarios:
   - V3 refund default baseline → BLOCKED_UNSAFE;
   - safe baseline → ELIGIBLE;
   - research multi-09 → RECOMMEND (with the real model, manual run).

**Acceptance criteria**
- The V3 refund scenarios reproduce the documented decisions through the new orchestrator.
- An injected regression in a candidate is eliminated by the hard gate in every run.
- A job interrupted mid-iteration resumes without re-running completed cases.
- Budgets are never exceeded (test with tight budgets).
- Promotion of any recommendation still requires an `approver` and, for gated agents, an ELIGIBLE decision.

**Tests**
- Strategy conformance tests.
- Stop-condition tests.
- Budget tests.
- Resume tests.
- Parity tests against V3 scenarios.
- Held-out reuse counting.

**Migration concerns**
- `autopilot_*` tables are reused (as V3 already does) or a new `optimization_jobs` table is added with a view for
  history. Old job pages keep working.

**Risks**
- Cost blow-up from loops times runners times cases. Mitigation: budgets enforced in the orchestrator, not the UI.
- Statistical overconfidence from small datasets. Mitigation: show CIs and the "non-inferiority only" caveat
  automatically when the baseline saturates (as V2 does).

---

## Phase 6 — GitHub integration, release workflows, monitoring, production hardening

**Goal:**
- Code-level changes arrive as reviewable PRs.
- Deployed versions are monitored for regressions.
- The platform meets basic production operations standards.

**Dependencies:** Phase 5 (code ChangeSets), Phase 2 (`config_version` on production runs), Phase 3 (GitHub App).

**Modules likely to change**
- `backend/app/integrations/github/`: branch creation, commit of `code_patch`, PR body with experiment report.
  Never merges.
- `backend/app/improvement/`: `code_patch` proposer limited to manifest-declared paths. Patches are tested in the runner
  (apply + the customer's tests + dataset run) before a PR is opened.
- `backend/app/monitoring/` *(new)*: per-version metric jobs, regression detection, incident creation, rollback
  suggestion.
- `backend/app/registry/service.py`: optional opt-in automatic rollback policy (rollback is already ungated);
  default off.
- Ops:
  - self-observability: OTel traces/metrics of the platform itself, structured logs (exists);
  - backups, restore runbook, SLOs, rate limits and quotas;
  - dependency and container scanning, image signing;
  - load tests.

**Tasks**
1. PR delivery for `code_patch` with evidence. Check runs for PRs opened by AgentTrace.
2. Version monitors and alerting (webhook/email integration through workspace settings).
3. Rollback suggestion flow; optional automatic rollback behind an explicit workspace policy.
4. Hardening:
   - a security review of the runner protocol and tenancy;
   - load tests at target scale;
   - backup/restore drill;
   - runbooks.

**Acceptance criteria**
- A seeded code-level bug in a sample repo leads to a PR whose diff touches only declared paths, whose tests pass in
  the runner, and whose report links per-case evidence. It is never merged by AgentTrace.
- Deploying a seeded regressed config version in a sample production setup raises an incident within the configured
  window and suggests rolling back to the previous version.
- The restore drill succeeds from backup; SLO dashboards exist for ingest, job latency and API errors.

**Tests**
- GitHub App tests with recorded fixtures.
- Path restriction tests for code patches.
- Monitor detection tests on synthetic distributions.
- Chaos tests (worker/runner loss).
- Load test reports.

**Migration concerns**
- None for existing data. GitHub installation records are new tables.

**Risks**
- **Code patches.** They are a security and quality risk: path restrictions, tests in the runner, PR-only
  delivery and human review are all mandatory.
- False-positive regression alerts. Mitigation: minimum sample sizes and CIs, the same discipline as experiments.

---

## Biggest technical risks (cross-phase)

1. **Executing external agents safely.** Tool side effects, egress and secrets. Without tool virtualization, EXECUTE
   must not be granted.
2. **Evaluator quality ceiling.** The loop is only as good as its metrics. Phrase-matching and lexical grounding
   already showed false negatives here; model judges need calibration.
3. **Overfitting and data leakage** in iterative improvement on small customer datasets.
4. **Tenancy retrofit** across 39 tables and three trace generations.
5. **Unifying two trace models and two optimizers** without breaking history or V2/V3 compatibility.
6. **Scope.** Ten capabilities for multiple frameworks is a multi-year roadmap. The phases must ship usable value
   (Agent CI) early.

## First implementation milestone (recommended)

**M1 = "Phase 1a: CI, containers and the worker split"**, about one to two weeks of focused work:
1. `.github/workflows/ci.yml` running the existing suites (ruff, mypy, pytest with a Postgres service, Vitest,
   typecheck, lint).
2. `backend/Dockerfile` (api + worker commands) and `frontend/Dockerfile`; compose with postgres, api, worker, web.
3. `backend/app/worker_main.py` and graceful worker shutdown, with `in_process` kept for development.
4. The two data-honesty fixes (distinct-operation counters, superseded recommendations), each with tests.

**Why this first:** every later phase needs CI and separate processes, it changes no product semantics (low risk),
and it removes the "all verification is manual" gap. Tenancy and OIDC (Phase 1b) follow immediately, because they
touch every table and should land before new tables multiply.

**Parallel de-risking spike (not merged):** a throwaway prototype of the runner lease protocol executing the vendored
ReAct agent with fixture search. Its only purpose is to validate the RunRequest/RunResult and tool-virtualization
contracts before Phase 3 commits to them.

## Ordered roadmap

1. **M1**: CI, containers, worker split, data-honesty fixes (Phase 1a).
2. **M2**: workspaces, RLS, OIDC, roles, authenticated audit (Phase 1b).
3. **M3**: OTLP receiver, ingest staging, posthoc evaluation as a job, run-level `config_version`/`model` (Phase 2 core).
4. **M4**: partitioning, payload offload, unified trace read path (Phase 2 completion).
5. **M5**: manifest + runner protocol + LangGraph/Python adapters + tool virtualization (Phase 3 core).
6. **M6**: evaluator plugins, runner-executed experiments, built-in parity (Phase 3).
7. **M7**: **Agent CI** GitHub check (first commercial release).
8. **M8**: generic diagnosis rule pack, OpenAI-compatible provider, ChangeSet proposals (Phase 4).
9. **M9**: unified orchestrator with iterations, budgets, experiment manifests; V2/V3 parity (Phase 5).
10. **M10**: version monitors and rollback suggestions (Phase 6).
11. **M11**: code-patch PRs (Phase 6).
12. **M12**: hardening: load, backups, security review; then evaluate hosted sandboxes as a separate RFC.
