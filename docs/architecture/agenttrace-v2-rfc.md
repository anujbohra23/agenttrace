# RFC: AgentTrace v2 platform

Status: **partly approved** · Date: 2026-11-17 · Inputs: `current-system-audit.md`, the v2 brief.
Nothing in this RFC is implemented. Existing code is referred to as V1/V2/V3, the proposal as "the platform".

> **Decision status** (authoritative list: `architecture-decisions.md`)
> - **Approved** (2026-11-17):
>   - modular monolith control plane (AD-01);
>   - customer-hosted runner separate from the control plane (AD-02);
>   - framework-agnostic contracts with thin adapters (AD-03).
> - **Proposed:** everything else in this RFC, including the deployment model (AD-04), the first product (AD-06), the
>   CI-job runner form (AD-09) and the roadmap reorder (AD-11).
> - **Open:** customer demand for Agent CI (see the validation criteria in `architecture-decisions.md` §3).

---

## 0. Summary

The platform is a **modular monolith plus a separately deployed runner**:

- **Control plane** (FastAPI + PostgreSQL + object storage + worker processes): ingests traces (OTLP and native),
  stores datasets and experiments, evaluates policies, diagnoses failures, proposes changes, orchestrates
  experiments, gates releases and opens pull requests.
- **Runner** (a small package customers run in their own infrastructure, outbound-only): executes the customer's agent on
  evaluation cases with virtualized tools, and reports results and traces through the same event contract.

Observability-only integrations need no runner. Everything that changes an agent goes through versioned
configurations or reviewable pull requests, behind deterministic gates and human approval.

The current V3 event contract, policy engine, release gates, registry and job queue become the core. The new work
is mostly at the edges: OTLP in, runners out, plugins for evaluators, and tenancy.

## 1. Critical review of the brief

The brief is directionally right but too wide for a first commercial version. I recommend the changes below.

| # | Brief says | Concern | Recommendation |
|---|---|---|---|
| 1 | Agent-agnostic across LangGraph, CrewAI, coding, browser agents | Observation can be framework-agnostic through OpenTelemetry. **Execution can't be**: running an agent on a test case needs an entrypoint, a config surface and control of its tools, and that is per agent | Framework-agnostic **contracts** (manifest, run request/result, events) with thin **adapters**. Ship LangGraph + plain Python first; others via OTel instrumentation for observation |
| 2 | Run external agents on datasets | The hard problem is **side effects**, not orchestration. An unmodified agent calls real tools (email, payments, git push). Running it 50× on a dataset is dangerous | Make **tool virtualization** a first-class contract (fixture / record-replay / sandbox endpoint / deny). The runner refuses to run a write tool without a declared non-live mode |
| 3 | Apply improvements to prompts, configs, workflows and source code | Config and prompt changes are measurable, bounded and reversible. Workflow and code changes are open-ended, hard to validate and risky | Tiered change types. Config and prompt first. Workflow changes only through declared toggles. Code changes **only as pull requests**, last, never auto-merged |
| 4 | Qwen 2.5 7B as the improvement agent | A 7B model is adequate for structured proposals over a declared search space and weak at code or workflow edits. In this repo the measured value came from **evaluators and search discipline**, not model creativity | Keep the model pluggable (the `LLMProvider` Protocol exists). Default to Qwen locally; allow stronger models per workspace. Track proposal acceptance rate per model |
| 5 | AgentTrace-hosted sandboxes | Running untrusted customer code is the highest-risk, highest-cost piece (VM isolation, egress control, secrets) | **Customer-hosted runner only** in the first release. Hosted sandboxes become a later option, using the same runner image inside gVisor/Firecracker |
| 6 | Monitor, trace, cost dashboards | Langfuse, Phoenix, LangSmith and others already compete on tracing UIs. That isn't a differentiator | Interoperate (OTLP in) rather than compete. Differentiate on **gated evaluation and release**: "did this change make the agent better, without breaking safety invariants?" |
| 7 | Iterate until a validated improvement is found | Unbounded loops overfit the dataset and burn budget. Held-out reuse erodes its value | Fixed iteration and cost budgets, one held-out evaluation per job, reuse counted (as V2 already does), "no improvement" is a valid outcome |
| 8 | Monitor deployed versions for regressions | Needs production runs tagged with the config version that produced them. SDK runs report none today | Make `config_version` part of the run contract. Monitoring compares per-version distributions of policies and metrics |
| 9 | "AgentTrace v2" | Collides with internal V2/V3 | Rename the product generation before coding |

**A simpler, commercially sharper path exists: "Agent CI".** This means running the customer's agent against their
evaluation set on every pull request, with paired comparison against `main` and deterministic gates, reported as a
GitHub check. It needs only the runner, evaluator plugins and gates (Phases 1–3 below). It is easy to explain, slots
into existing workflows, and produces the per-case results the improvement loop needs later. **I recommend Agent CI
as the first commercial milestone**, with autonomous improvement built on top of it rather than before it.

## 2. Goals and non-goals

**Goals:**
- observe any agent through OTLP or the SDK;
- execute registered agents on versioned datasets through customer-hosted runners;
- deterministic and pluggable evaluation;
- evidence-linked diagnosis;
- bounded, iterative improvement with a pluggable model;
- delivery through versioned configs or pull requests;
- per-version regression monitoring;
- tenant isolation, RBAC, audit;
- backward compatibility with V1/V2/V3 APIs and data.

**Non-goals (first release):**
- hosted sandboxes;
- auto-merge or auto-deploy;
- arbitrary code generation outside a PR;
- our own tracing-UI feature race;
- microservices;
- Kafka, Redis or ClickHouse before measurements require them.

## 3. Component boundaries

```mermaid
flowchart TB
  subgraph CUST["Customer infrastructure"]
    PROD["Production agents<br/>(any framework)"]
    OTELI["OTel instrumentation<br/>OpenInference · OpenLLMetry · agenttrace_sdk"]
    RUN["agenttrace-runner<br/>(outbound HTTPS only)"]
    AGT["Agent under test<br/>via adapter (LangGraph / Python)"]
    TV["Tool virtualization<br/>fixture · record/replay · sandbox · deny"]
    SEC["Customer secrets<br/>(never leave)"]
  end
  subgraph CP["AgentTrace control plane (modular monolith)"]
    GW["API gateway layer<br/>auth · RBAC · tenancy · rate limits"]
    ING["Ingestion<br/>OTLP/HTTP + native /v3/ingest<br/>→ staging → normalizer"]
    TRC["Trace store<br/>(V3 event model, partitioned)"]
    REL["Reliability<br/>policies · diagnosis · incidents"]
    DS["Datasets<br/>versioned, hashed"]
    EVAL["Evaluator plugins"]
    ORCH["Experiment orchestrator<br/>paired runs · halving · holdout"]
    IMP["Improvement agent<br/>(pluggable LLM)"]
    RM["Release manager<br/>gates · registry · approvals"]
    GH["GitHub App integration<br/>checks · PRs"]
    MON["Version monitors"]
    WK["Worker pool<br/>Postgres job queue"]
    WEB["Web UI (Next.js)"]
  end
  PG[("PostgreSQL<br/>RLS per workspace")]
  OBJ[("Object storage<br/>S3-compatible")]
  LLM["Model providers<br/>Ollama · OpenAI-compatible"]

  PROD --> OTELI -->|"OTLP / events"| ING
  RUN <-->|"lease jobs · report results + events"| GW
  RUN --> AGT --> TV
  AGT -.-> SEC
  WEB --> GW
  GW --> ING & DS & ORCH & RM & REL
  ING --> TRC
  TRC --> PG
  ING -.->|"enqueue"| WK
  WK --> REL & EVAL & ORCH & IMP & MON
  ORCH --> EVAL
  ORCH --> IMP --> LLM
  REL --> LLM
  ORCH --> RM --> GH
  DS --> OBJ
  TRC --> OBJ
  RM --> PG
```

| Component | Responsibility | Built from |
|---|---|---|
| API layer | authn (OIDC sessions, API keys, runner tokens), RBAC, workspace scoping, rate limits | new `auth/` + existing `v3/auth.py` scopes |
| Ingestion | OTLP/HTTP receiver, native V3/V2 ingest, staging table, async normalization, ledger | existing `v3/ingest.py` + new OTLP module |
| Trace store | canonical V3 event model; V1 spans become a span event type | existing tables, partitioned |
| Reliability | policy engine, preflight gateway (for runner tools), diagnosis rules, LLM investigator, incidents | existing `v3/policy`, `diagnosis/`, `v3/incidents.py` |
| Datasets | versioned, content-hashed datasets; import from production traces; partitions | existing `evaluation/datasets.py`, `autopilot/partitions.py` |
| Evaluator plugins | typed metrics per case, deterministic by default | existing evaluators ported to plugins |
| Experiment orchestrator | paired arms, halving, holdout, stats, budgets, stop conditions | V2 Autopilot + V3 grid unified |
| Improvement agent | proposes typed ChangeSets from evidence | existing hypothesis/candidate stages, generalized |
| Release manager | release gates, registry, approvals, rollback, PR delivery | existing `optimization/release.py`, `registry/service.py` |
| Version monitors | per-version metric/policy distributions from production traces; alerts | new |
| Runner | leases run jobs, executes agent via adapter, virtualizes tools, streams events | new package, uses the SDK |
| Worker pool | all background work; separate processes | existing queue, moved out of the API process |

Deployables: `api`, `worker`, `web` and `runner`. That's four images, not microservices: api and worker are the same
codebase with different entrypoints.

## 4. Universal contracts

### 4.1 Agent manifest (`agenttrace.yaml`, in the customer repo)

```yaml
schema_version: "1"
agent_id: support-triage
framework: langgraph            # langgraph | python | (adapters added over time)
entrypoint: "triage.graph:build_graph"   # resolved by the runner, never by the control plane
config:
  schema: ./config.schema.json  # JSON Schema of the agent's runtime config
  knobs:                        # the only fields optimizers may change
    temperature: {type: number, min: 0, max: 1}
    retrieval_top_k: {type: integer, enum: [3, 5, 8]}
    prompt.system: {type: prompt_ref}      # versioned prompt template
  protected: [approval_threshold, model]   # never searched
tools:
  - {name: search_kb, effect: read,  eval_mode: record_replay}
  - {name: create_ticket, effect: write, eval_mode: fixture}
  - {name: send_email, effect: irreversible, eval_mode: deny}
evaluators: [exact_match, json_schema_valid, policy:support.*]
capabilities_requested: [observe, execute, optimize]
```

The control plane stores the manifest as data. It never imports or executes code from it. The granted capability
is still decided server-side: EXECUTE requires a registered runner and a declared, non-live `eval_mode` for every write
or irreversible tool, and OPTIMIZE also requires at least one knob.

**Capability levels:** OBSERVE < EXECUTE < REPLAY < OPTIMIZE.
- EXECUTE is new: the agent can be run on dataset cases.
- REPLAY needs stage checkpoints.

### 4.2 Event contract

The canonical model is the existing V3 contract (`v3/contracts.py`): `run`, `span`, `tool_call`, `handoff`,
`state_transition`, `link`, `metric`, `evaluation`, with `(source, event_id)` idempotency. It is extended with:
- `run.config_version` and `run.model` (required for monitoring);
- `run.origin` (production | experiment | replay | playground | ci);
- `payload_ref` for large inputs/outputs stored in object storage;
- `workspace_id`, set by the server from credentials and never trusted from the payload.

**OTLP mapping** (receiver at `POST /v1/traces`, OTLP/HTTP protobuf and JSON):

| OTel input | Canonical event |
|---|---|
| span with `gen_ai.operation.name` = chat / text_completion | `span(kind=llm)` + model, `gen_ai.usage.*` tokens |
| span with `gen_ai.operation.name` = execute_tool, or OpenInference `openinference.span.kind=TOOL` | `span(kind=tool)` + `tool_call` (effect from manifest, else `unknown`) |
| OpenInference `AGENT` / `CHAIN` spans | `span(kind=agent/node)` |
| span links | `link` |
| `agenttrace.*` attributes (handoff, state transition, effect, attempt) | the matching V3 event |
| resource `service.name`, `service.version` | agent id / version (mapped via workspace settings) |

Unknown attributes are kept and counted, as today. Tool effect defaults to `unknown`, which policies treat as
UNKNOWN (fail-closed for preflight, blocking for release gates).

### 4.3 Run request and result (control plane ↔ runner)

```text
RunRequest  { run_id, workspace_id, agent_id, manifest_hash, case {id, input, dataset_hash},
              config (fully resolved, hash), tool_modes {tool: mode}, fixtures_ref,
              budgets {max_steps, max_llm_calls, max_tool_calls, deadline_s, max_cost},
              trace_context (traceparent), attempt }
RunResult   { run_id, status (completed|failed|timeout|refused|cancelled), output | output_ref,
              error {category, message}, usage {tokens_in, tokens_out, cost?}, runner_version,
              tool_effects_attempted [{tool, mode, applied_effect}], started_at, ended_at }
```

Rules carried over from V1–V3:
- A failed run is never scored as success.
- Infrastructure failures make a pair inconclusive.
- Unknown usage stays null.

### 4.4 Evaluator plugin interface

```python
class Evaluator(Protocol):
    name: str
    version: str
    kind: Literal["deterministic", "model_judge", "human"]
    def evaluate(self, case: Case, result: RunResult, trace: TraceView) -> list[Metric]: ...

@dataclass
class Metric:
    name: str
    value: float | bool | None   # None = could not evaluate (UNKNOWN), never 0
    unit: str | None
    direction: Literal["higher", "lower"]
    evidence: list[EvidenceRef]  # span / tool_call ids, expected vs observed
```

- Evaluators are **Python entry points** in installed packages (`agenttrace.evaluators`). They load in the worker, or
  inside the runner when evaluation needs customer-private data or tools.
- The control plane loads only evaluators that the platform operator has installed. Customer-supplied evaluators run in
  the customer's runner.
- Built-in plugins port today's code: `qa_phrase_groups`, `ir_metrics`, `lexical_grounding`, `json_schema_valid`,
  `exact_match`, `policy:<id>` (any policy as a metric), `simulator_ledger` (refund example), `lineage` (finance
  example).
- Model-judge evaluators are allowed but labelled. Their agreement with deterministic or human labels is tracked per
  dataset, and release gates can exclude them.

### 4.5 ChangeSet (what the improvement agent may propose)

| Tier | Type | Validation | Delivery |
|---|---|---|---|
| 1 | `config_patch`: JSON Patch limited to manifest knobs | schema + allow-list + ranges | registry version |
| 2 | `prompt_patch`: new version of a registered prompt template (diff stored) | size limit, forbidden content (dataset leakage check against held-out text), template variables preserved | registry version |
| 3 | `workflow_patch`: only declared toggles (e.g. enable reflection step, max retries) | as tier 1 | registry version |
| 4 | `code_patch`: unified diff against a commit, limited to manifest-declared paths | applies cleanly, tests pass in runner, diff size limit | **pull request only** |

Every ChangeSet references the evidence that motivated it (trace ids, metric deltas), as V2 hypotheses do today.

## 5. External evaluation runner

**Model:** the runner pulls work, like a self-hosted CI runner. It opens outbound HTTPS to the control plane and
leases `run_case` jobs scoped to its workspace and agents. Nothing connects inbound to customer infrastructure.

```mermaid
sequenceDiagram
  autonumber
  participant O as Orchestrator (worker)
  participant Q as Job queue (Postgres)
  participant API as Control plane API
  participant R as Runner (customer infra)
  participant A as Agent (adapter)
  participant T as Tool virtualization
  O->>Q: enqueue run_case jobs (paired arms)
  R->>API: POST /api/runners/lease (runner token, agents, capacity)
  API->>Q: claim job FOR UPDATE SKIP LOCKED (workspace-scoped)
  API-->>R: RunRequest (signed, config + fixtures ref)
  R->>R: verify signature, manifest_hash, tool modes
  R->>A: invoke entrypoint with config, budgets, traceparent
  A->>T: tool call
  T-->>A: fixture / recorded / sandbox response (live write: refused)
  A-->>R: output
  R->>API: stream V3 events (same ingest contract)
  R->>API: POST RunResult (+ heartbeats during the run)
  API->>Q: complete job
  Q-->>O: case result available → evaluate → next rung
```

Design points:
- **Leases and heartbeats** reuse the existing queue semantics. An expired lease re-queues the case (idempotent by
  `run_id` + attempt), so a lost runner never loses an experiment.
- **Tool virtualization** is enforced in the runner adapter, not by trusting the agent:
  - LangGraph: wrap `ToolNode` tools / bound tools at build time through the adapter.
  - Python: tools registered through `agenttrace_runner.tool(...)`.

  `deny` raises a typed refusal recorded as `attempted=true, applied_effect=false`, the same semantics as the V3
  simulator.
- **Network policy:** in fixture mode the runner can run the agent with egress blocked (container network `none`),
  except to the model endpoint. That is a documented deployment profile, not a guarantee the runner can make about
  arbitrary Python.
- **Secrets** (model API keys, tool credentials) are resolved by the runner from its own environment and never sent to
  the control plane.
- **Data minimization option:** with `payload_mode=reference`, the runner uploads hashes and metrics instead of raw
  inputs and outputs, for customers who cannot export data.
- **Runner identity:** per-runner token (hashed, scope `runner`, bound to a workspace and agent list), rotated. Job specs
  are signed by the control plane so a compromised network path cannot inject jobs.
- **Capacity:** runners declare concurrency; the orchestrator never exceeds a per-agent rate limit.

## 6. AI improvement agent

The improvement agent generalizes the V2 Autopilot stages that already work:
- `diagnose_failure`
- `generate_hypotheses`
- `generate_candidates`
- `validate_candidates`

It differs in two ways: it targets any manifest (knobs, prompt templates, toggles, declared code paths), and its
model is configurable.

- **Inputs** (built by the orchestrator, never by the model): failing cases with their evidence, deterministic
  diagnosis findings, current config, knob schema, the history of tried ChangeSets and their measured outcomes. Held-out
  cases and their content are excluded (a test asserts this, as today).
- **Output:** `list[ChangeSet]` through `call_structured` (schema-constrained, validated locally, one retry).
- **Deterministic proposers run first** (rule-derived candidates, grid over small knob spaces). The LLM adds candidates;
  it doesn't replace search.
- **Models:** `LLMProvider` implementations for Ollama (exists) and OpenAI-compatible APIs (new). They are configured
  per workspace, with a cost budget per job, and the model digest is recorded on every proposal.
- **Quality tracking:** per model and workspace: proposals made, valid, fixed target, survived gates, promoted. This
  tells customers whether a larger model is worth paying for.

## 7. Iterative optimization loop

```mermaid
sequenceDiagram
  autonumber
  participant U as User / CI trigger
  participant O as Orchestrator
  participant I as Improvement agent
  participant R as Runners
  participant E as Evaluators
  participant G as Gates
  participant H as Human approver
  U->>O: start job (target cases or failing trace, budget, policy)
  O->>R: reproduce baseline on target + optimization rung 1
  R-->>O: results
  O->>E: evaluate
  loop until budget, max iterations, or no-improvement streak
    O->>I: evidence + history (no held-out content)
    I-->>O: ChangeSets
    O->>O: validate (allow-list, schema, size, leakage)
    O->>R: target runs, then successive halving rungs (paired)
    R-->>O: results
    O->>E: evaluate → paired deltas, regressions
    O->>O: eliminate regressions (hard gate), keep top ⌈n/2⌉
  end
  O->>R: finalist vs baseline on held-out (once)
  O->>G: quality · safety (absolute invariants) · evidence sufficiency
  G-->>O: RECOMMEND / REJECT / INCONCLUSIVE / BLOCKED_UNSAFE / NEEDS_MORE_EVIDENCE
  O-->>H: recommendation with caveats
  H->>O: approve → registry version or pull request
```

**Stop conditions:**
- iteration cap (default 3);
- cost/runner-time budget;
- two consecutive iterations without a candidate that fixes more target cases;
- the first candidate that passes all gates, if the policy is `first_eligible`;
- user cancellation (exists).

**Reproducibility:** every job writes an **experiment manifest**: dataset hash, partition hash, manifest hash,
config hashes, evaluator versions, runner versions, model digests, seeds and policy hash. Two jobs with the same
manifest are comparable; otherwise the UI says why not.

The two optimizers merge into one orchestrator with **strategy plugins** (`grid`, `halving`, `llm_guided`). Both
existing engines map onto these strategies, and V2/V3 jobs remain readable.

## 8. Release, delivery and monitoring

- **Config delivery:** the registry is unchanged (immutable versions, `expected_revision`, release guard inside
  `promote`, ungated rollback). Production agents fetch the active version through
  `GET /api/agents/{id}/active-config` (cacheable, ETag) or the SDK helper. Tagging runs with `config_version`
  closes the loop.
- **Code delivery:** a GitHub App with minimal permissions (`contents: write` on non-default branches,
  `pull_requests: write`, `checks: write`) opens a PR. The PR contains the diff, the experiment report and per-case
  evidence links. It never merges, and branch protection stays the customer's.
- **Agent CI:** a check run on PRs: the runner executes the PR head and the base on the dataset, then the gates decide
  pass/fail.
- **Version monitors:** periodic jobs compare production traces per `config_version` (policy FAIL rates, tool error
  rates, latency, cost, evaluator metrics where computable online) against the previous version, using the same paired
  statistics where cases overlap and distribution tests otherwise. A breach opens an incident and suggests a rollback;
  a human executes it. Rollback stays ungated.

## 9. Security, sandboxing and tenant isolation

| Concern | Design |
|---|---|
| Identity | OIDC login (any IdP) via a maintained library; local accounts for self-hosted/dev; sessions for the UI; API keys for SDK ingest; runner tokens for runners |
| Authorization | roles per workspace: viewer, operator (run experiments), approver (promote/merge suggestions), admin. Approval requires `approver`; the approver's identity is recorded (no self-declared actors) |
| Tenancy | `workspace_id` on every tenant row, enforced by **Postgres row-level security** with the workspace set per transaction (`SET LOCAL app.workspace_id`), plus application checks. Cross-tenant tests in CI |
| Agent code | never executed in the control plane. Customer code runs in the customer's runner. Hosted sandboxes (later): same runner image under gVisor with no inbound network, egress allow-list, CPU/memory/time limits, ephemeral filesystem |
| Side effects | tool virtualization modes; deny by default for `write`/`irreversible`/`unknown` in evaluation; refusals recorded |
| Secrets | customer secrets stay in the runner; platform secrets from environment/secret manager; nothing secret in Postgres except hashed tokens |
| Data | redaction in SDK and runner (exists in SDK); payload retention per workspace; delete-by-workspace; optional reference-only payload mode |
| Supply chain | evaluator and adapter plugins installed by the operator only; pinned dependencies; image signing; dependency scanning in CI |
| Audit | append-only audit for config, policy, dataset, approval, PR and runner-registration events |
| Abuse | per-workspace rate limits and quotas on ingest and runner jobs |

## 10. Data storage and infrastructure

| Need | Choice | Rejected / deferred |
|---|---|---|
| Relational state, jobs, registry, audit | **PostgreSQL** (existing) | — |
| Trace/event volume | Postgres **declarative partitioning by month** on span/event tables + retention by dropping partitions; BRIN index on time | ClickHouse: defer until measured ingest or query load needs it; keep the trace-store interface narrow so it can be swapped later |
| Large payloads, datasets, artifacts, fixtures | **S3-compatible object storage** (MinIO for self-hosted/dev) | storing blobs in JSONB |
| Background work | **existing Postgres queue**, separate worker processes, per-kind concurrency | Celery/Redis (extra infra, no transactional enqueue); Temporal (strong for long workflows, but a large operational dependency; revisit if orchestration outgrows job + state tables) |
| Ingest buffering | staging table `ingest_batches` (raw, acknowledged on insert) → normalize job | Kafka (unnecessary at expected scale) |
| UI updates | Server-Sent Events for job progress; keep polling as a fallback | WebSockets (no bidirectional need) |
| Models | `LLMProvider`: Ollama, OpenAI-compatible | provider-specific SDKs in core |
| Deployment | Docker images + Compose for self-hosted; Helm chart later | Kubernetes operators |

## 11. Backward compatibility

- V2 ingest payloads, V3 ingest and the V1/V2/V3 APIs keep working. New endpoints are additive, under `/api/v4`
  only where semantics change.
- Migrations stay additive. Existing rows are backfilled with `workspace_id='default'` and `origin` derived from
  `eval_run_id`/`experiment_id` (as verified in the audit).
- Built-in agents become **first-party manifests run by an in-process "local runner"**, so the research, refund and
  finance agents keep working, and their tests become parity tests for the runner path.
- V2 Autopilot and V3 grid jobs remain readable and replayable in the UI. New jobs use the unified orchestrator.
- `local` auth mode remains for development only. *Revised (proposed AD-13):* containers must bind `0.0.0.0` inside
  the container, so the guard is a development-only `local_trusted_cidrs` setting (empty by default) with published
  ports bound to `127.0.0.1`. Local mode is refused in production configuration once session auth exists (M5).

## 12. Open questions for review

> Recommended answers, alternatives and tradeoffs for these five questions are in `architecture-decisions.md` §1
> (AD-04, AD-05, AD-06, AD-07, AD-08). All are **proposed**, not approved.
>
> **Related proposed refinement (AD-09):** the first runner form is a CLI run inside the customer's CI job. The CI job
> already provides isolation, secrets and compute. The long-lived pull runner of §5 is still the target for the
> closed loop (Phase 5). The CI form is a degenerate case that leases all of a run's cases at once.

1. Is the first customer segment self-hosted (data never leaves) or SaaS? This changes priorities: reference-only
   payloads and Helm for self-hosted; RLS and quotas for SaaS.
2. Which second framework adapter matters most commercially (OpenAI Agents SDK, CrewAI, plain function-calling)?
3. Is Agent CI (Section 1) acceptable as the first commercial milestone, ahead of the autonomous loop?
4. Do we allow customer-supplied evaluator code anywhere other than the customer's runner? (Recommendation: no.)
5. Which models must be supported beyond Ollama at launch?
