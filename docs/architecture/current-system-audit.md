# AgentTrace current-system audit (Phase 0)

Status: draft for review · Date: 2026-11-17 · Baseline: `main` @ `960bad9`, plus uncommitted docs only.
Scope: what exists today, verified against the code, migrations, tests and the local dev database. Nothing here
is aspirational. Planned work is in `agenttrace-v2-rfc.md` and `phased-implementation-plan.md`.

> **Naming.** The repository already uses "V1", "V2" (Autopilot) and "V3" (reliability layer) for internal
> generations. The proposed product is called **AgentTrace v2** in the brief. To avoid confusion, these documents
> say **"the platform"** or **"v2 platform"** for the proposal and keep **V1/V2/V3** for existing code. I recommend
> renaming the proposal (e.g. "AgentTrace Platform") before implementation starts.

---

## 1. Size and shape

| Item | Value (verified) |
|---|---|
| Backend application code | ~12.6k lines Python (`backend/app`) |
| Examples + SDK | ~3.5k lines Python (excluding the vendored upstream agent) |
| Frontend | ~4.0k lines TS/TSX (`frontend/app`, `components`, `lib`) |
| Database | PostgreSQL 16, **39 tables**, **8 linear, additive Alembic migrations** |
| HTTP routes | 78 route handlers (`backend/app/api`) |
| Tests | 296 backend (non-model) + 5 real-model (`ollama` marker), 14 Vitest, 18 Playwright |
| Infrastructure | `docker-compose.yml` runs **Postgres only**. The API, worker and UI run from source. **No Dockerfiles, no CI, no deploy manifests.** |
| Runtime | 1 machine: FastAPI (uvicorn) with an in-process worker, Next.js, Ollama on localhost |

## 2. Existing architecture

```mermaid
flowchart LR
  UI["Next.js 15 UI<br/>(client components, polling)"] -->|"/api proxy"| API
  EXT["External agents<br/>agenttrace_sdk (httpx)"] -->|"POST /api/v3/ingest<br/>POST /api/ingest/traces (V2)"| API
  subgraph PROC["One Python process (uvicorn)"]
    API["FastAPI routes<br/>78 handlers"]
    W["Worker thread(s)<br/>Postgres job queue"]
    AG["Built-in agents<br/>research · refund · finance"]
    REL["Policies · diagnosis · incidents<br/>evaluation · experiments<br/>V2 Autopilot · V3 grid optimizer<br/>release gates · registry"]
  end
  API --> PG[("PostgreSQL 16")]
  API -.->|"jobs table"| W
  W --> AG
  W --> REL
  AG --> OLL["Ollama :11434<br/>(localhost only)"]
  REL --> OLL
  AG --> PG
  REL --> PG
```

Key facts:
- **One process.** The worker is started inside the API process (`AGENTTRACE_WORKER_ENABLED`, `build_worker` in
  `backend/app/main.py`). Lanes: interactive (`execution`, `diagnosis`, `replay`) and batch (`eval_run`,
  `experiment`, `autopilot`, `v3_optimize`), with concurrency 1–4 per lane.
- **Agents run in-process.** Built-in agents are Python functions registered in code (`backend/app/execution/agents.py`,
  `backend/app/v3/adapters_install.py`). There is no process, container or network isolation between agent code and
  the control plane.
- **Two trace models coexist.**
  - V1: `traces` + `spans`, written by the in-process `Tracer` (`backend/app/instrumentation/tracer.py`).
  - V3: `tool_calls`, `handoffs`, `state_transitions`, `trace_links`, `run_metrics` plus an `ingest_ledger`,
    written by the V3 recorder or `/api/v3/ingest`.

  SDK runs write both: spans go to `spans`, causal events to the V3 tables.
- **Three ingestion paths:** in-process (built-in agents), V3 SDK batches, and the legacy V2 SDK payload.
- **Two optimizers.**
  - V2 Autopilot (`backend/app/autopilot/`, a LangGraph pipeline, model-backed) for the research agent.
  - V3 grid core (`backend/app/v3/optimize.py`, deterministic) for refund and finance.

  They share contracts (`backend/app/optimization/registry.py`): job control, cancellation, events, release record
  and promotion. They do not share search.

## 3. Working capabilities (verified)

| Area | What works | Where |
|---|---|---|
| Tracing (built-in) | Hierarchical spans: agent → node → llm/tool → retrieval/rerank/validation. Persist on start, immutable completion, unknown tokens stay NULL, typed errors (`ErrorCategory`), redaction, late spans dropped and counted | `instrumentation/`, `tracing/store.py` |
| SDK | `V3Client` (bounded buffer, batches ≤ 1000, retries, `DeliveryReport`), `trace_run`, `trace_tool(effect=…)`, handoffs, state transitions, metrics, W3C `traceparent()`. `LangGraphV3Handler` instruments unmodified LangGraph agents via callbacks | `sdk/agenttrace_sdk/` (depends only on `httpx`) |
| Ingestion | Per-event savepoints; `(source, event_id)` ledger with duplicate/collision detection; out-of-order placeholders; late events flagged; partial OTel GenAI attribute mapping (3 attributes); automatic posthoc policy evaluation on terminal run events | `v3/ingest.py` |
| Policies | Typed JSON rule language, **8 rule kinds** (`requires_prior`, `allow_only`, `at_most_once`, `compare_with_prior`, `forbid_when_prior`, `budget`, `required_fields`, `tool_errors`). PASS/FAIL/UNKNOWN/NOT_APPLICABLE with witnesses, versioned by content hash. **7 shipped policies** + 2 registered by the external-agent example | `v3/policy/engine.py`, `service.py` |
| Preflight enforcement | `PolicyGateway` blocks write/irreversible/unknown-effect calls on FAIL or UNKNOWN (fail-closed), for tools routed through it (simulator agents only) | `v3/policy/service.py` |
| Diagnosis | **22 deterministic rules** (R01–R22) first; LangGraph investigator with LLM fallback (span ids validated, confidence capped at 0.8, labelled model-inferred); read-only evidence transactions | `diagnosis/` |
| Causal localization | Per-payload-schema lineage checkers on multi-agent handoffs; earliest corrupt field = root | `v3/causal.py` |
| Incidents | Opened from high/critical policy FAILs and lineage roots; `basis`, `failure_origin` (injected vs observed) | `v3/incidents.py` |
| Evaluation | Frozen, content-hashed datasets (kestrel-qa 46 cases, paraphrase 24); IR metrics; phrase-group correctness; lexical grounding; circuit breaker; resume | `evaluation/` |
| Experiments | Paired by case; bootstrap 95% CI + exact sign test; audited measurement repairs | `experiments/` |
| Replay | V2: reconstruction, full replay, stage-scoped synthesis replay behind an upstream-config hash. V3: generic replay core with per-agent `ReplaySpec`, fresh simulator environment per replay | `replay/`, `v3/replay.py` |
| Optimization | V2 Autopilot: diagnose → hypotheses → validated candidates → target replay → successive halving → held-out → policy (4 decisions). V3 grid: single knobs → halving → greedy → pairs → holdout → release gates (adds BLOCKED_UNSAFE) | `autopilot/`, `v3/optimize.py` |
| Release gates | Separate quality / safety / deployment verdicts, absolute invariants, UNKNOWN blocks, enforced inside `registry.promote` | `optimization/release.py` |
| Config registry | Immutable content-hashed versions, active pointer with `expected_revision` (409 on conflict), audit log, ungated rollback, per-agent advisory lock | `registry/service.py` |
| Jobs | Durable Postgres queue (`FOR UPDATE SKIP LOCKED`), leases + heartbeat, idempotency keys, cancellation, V3 auto-resume (≤ 3 attempts) | `execution/jobs.py`, `worker.py` |
| Capabilities | OBSERVE / REPLAY / OPTIMIZE = min(declared, trusted adapters in code) | `v3/capabilities.py` |
| LLM | Ollama over HTTPX, `LLMProvider` Protocol, schema-constrained output with local Pydantic validation and one retry | `llm/` |
| Auth | `local` (loopback only) or `token` (sha256-hashed API keys, scopes `read`/`ingest`/`operate`/`approve`) | `v3/auth.py` |
| UI | 19 pages: overview, runs + trace page (timeline, findings, lineage, causal events, replay lab), playground, evaluations, experiments, diagnoses, autopilot, optimize, configurations, agents, policies, incidents | `frontend/app` |

**Verified end-to-end evidence (dev DB):**
- A real research-agent failure: trace `95b13fca…` → diagnosis R22 → Autopilot RECOMMEND → human approval → run on v2
  → rollback.
- An external, unmodified LangGraph ReAct agent with an injected HTTP 500 → policy FAIL → incident.
- A refund optimization blocked as unsafe, and a separate ELIGIBLE one approved.

## 4. Reusable components (what the platform should keep)

| Component | Verdict | Why |
|---|---|---|
| V3 event contract (`v3/contracts.py`) + ingest ledger | **Keep, extend** | Framework-independent already: run/span/tool_call/handoff/state_transition/link/metric with declared side effects. Becomes the canonical internal model; OTLP maps onto it |
| Policy engine (pure function, typed rules, witnesses) | **Keep as-is** | Deterministic, versioned, no code execution; directly reusable for any agent |
| Release gates + guard inside `registry.promote` | **Keep as-is** | Correct placement: no client can bypass it |
| Config registry (immutable versions, optimistic concurrency, audit) | **Keep, add tenancy** | Exactly what versioned delivery needs |
| Postgres job queue | **Keep, move worker out of process** | Durable, transactional, no extra infrastructure; scales by adding worker processes |
| `LLMProvider` Protocol + `call_structured` | **Keep, add providers** | Already pluggable; needs an OpenAI-compatible provider (covers vLLM, LM Studio, llama.cpp server, hosted APIs) |
| Paired statistics, partitions, held-out discipline | **Keep as-is** | Reproducible comparison is the core of trustworthy optimization |
| SDK `V3Client` + `LangGraphV3Handler` | **Keep, add OTLP export** | Proven on an unmodified external agent |
| Capability model (server-granted) | **Keep, add levels** | Add EXECUTE (runner can run it on datasets) between OBSERVE and REPLAY |
| V2 Autopilot pipeline | **Refactor** | Its stages (diagnose → hypotheses → candidates → replay → halving → holdout → policy) are the right loop, but they are research-agent-specific (synthesis instruction blocks, QA metrics) |
| V3 grid optimizer core | **Refactor** | Generic over `OptimizerSpec`, but `run` is an in-process callable; must target runners |
| Evaluators | **Refactor into plugins** | Domain-specific code: QA phrase groups, IR metrics, refund ledger grading, finance lineage checkers |
| Diagnosis rules R01–R22 | **Refactor** | Written against V1 spans and research-agent semantics (retrieval, synthesis); several rules do not generalize |
| Simulator (`v3/sim/order_service.py`) | **Keep as an example** | Demonstrates tool virtualization; not a product feature |
| Frontend | **Keep, extend** | Functional; needs auth, tenancy and pagination |

## 5. Technical debt

1. **Two trace models and three ingestion paths.** V1 `spans` and V3 event tables overlap; SDK runs write both.
   Queries and the UI join them. Unifying them is necessary before OTLP, or a third model appears.
2. **Two optimizers.** Search, replay and decisions differ (`RECOMMEND/REJECT/INCONCLUSIVE/NEEDS_MORE_EVIDENCE` vs
   `+BLOCKED_UNSAFE`). The research agent is not release-gated (`NOT_DEFINED` invariants).
3. **Agents, adapters, evaluators and lineage checkers are installed from repository code.** That's correct for safety,
   but it means every new agent needs a code change in AgentTrace.
4. **Repo-coupled settings:** `corpus_dir`, `datasets_dir`, `results_dir` and `cache_dir` default to paths inside the
   repository (`core/config.py`). The provider URL is restricted to an allow-list of localhost hosts.
5. **Summary counters count spans, not operations.** `traces.tool_call_count` and `error_span_count` double-count
   nested tool spans (`tracing/store.py`).
6. **Stale records after rule changes.** Pre-hardening optimizer jobs (`8b760618…`, `2575b83f…`) still show
   RECOMMEND / AWAITING_REVIEW. Promotion is refused, but the UI misleads.
7. **Posthoc evaluation inside the ingest request.** Cheap today, but it couples ingest latency to policy count.
8. **Polling UI** (1 s on the optimize page) with offset pagination.
9. **SDK runs carry no run-level model or config version**, so production monitoring per version is impossible today.

## 6. Production-readiness gaps

| Gap | Today | Needed for any customer |
|---|---|---|
| Build & CI | none; all verification is manual and local | CI on every PR: lint, types, unit, integration (Postgres service), UI tests |
| Packaging | run from source with `PYTHONPATH` | container images for api, worker, web; versioned releases |
| Process model | worker inside the API process | separate worker processes; graceful shutdown; health/readiness probes |
| Identity | loopback trust or API keys; approval `actor` is self-declared in local mode | users, OIDC/SSO, sessions, RBAC (viewer/operator/approver/admin), identity on every audit event |
| Tenancy | single workspace; `workspace_id` on 2 of 39 tables | workspace on every tenant row; enforcement in the data layer (Postgres RLS); per-tenant keys and quotas |
| Isolation | agent code runs inside the control plane | agent execution outside the control plane (customer runner or sandbox) |
| Secrets | `.env` file | secrets never stored in AgentTrace for customer agents; platform secrets from env/secret manager |
| Ingestion scale | single-row writes, synchronous; no partitioning or retention | buffered ingest, async processing, time-partitioned event tables, retention, payload offload |
| Interop | partial OTel GenAI mapping (3 attributes); no OTLP receiver | OTLP/HTTP receiver; GenAI semantic conventions; OpenInference attributes |
| Models | Ollama, localhost only | pluggable providers, per-workspace model configuration, cost accounting |
| Self-observability | JSON logs (stdlib) only | metrics, traces of the platform itself, alerting |
| Data protection | redaction in SDK/tracer; previews ≤ 2,000 chars | data classification, payload retention, deletion, optional "payloads stay in customer runner" mode |
| Backups/DR | none | managed Postgres backups, restore drills |
| Evaluation data | 46 / 24 / 18 / 15 synthetic cases | customer-owned, versioned datasets; import from production traces |

## 7. What the brief assumes that is not true today

- "Existing 22 deterministic policies": there are 22 **diagnosis rules** and 7 shipped **policies** (8 rule kinds).
- CrewAI, coding and browser agents: **no** integration exists. LangGraph (built-in and external) and plain Python SDK
  examples do.
- "Run external agents against datasets": **not** possible today. External agents are OBSERVE only; only built-in
  agents with in-code adapters can be replayed or optimized.
- "Apply improvements to workflows or source code": **not** implemented. Candidates are config knobs and
  registered prompt instruction blocks.
- "Monitor deployed versions for regressions": **not** implemented. There is no per-version production metric
  tracking or alerting.
- Deployment setup: only Postgres is containerized.
