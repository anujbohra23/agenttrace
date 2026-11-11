# AgentTrace — Architecture

AgentTrace runs AI agents, records their real execution as traces, scores them against frozen
datasets, diagnoses failures with an evidence-grounded investigator agent, and compares
configurations in paired experiments.

```
                ┌──────────────────────── Next.js UI (:3000) ────────────────────────┐
                │ Overview · Playground · Run explorer · Trace · Evaluations ·        │
                │ Experiments · Diagnosis workspace        (polls; /api proxied)      │
                └───────────────────────────────┬─────────────────────────────────────┘
                                                │ HTTP/JSON
┌───────────────────────────────── FastAPI (:8000) ─────────────────────────────────────┐
│ api/  routes: agents, executions, traces, ingest, datasets, eval-runs, experiments,   │
│       diagnoses, metrics, health/ready          → only validate, enqueue, read        │
│                                                                                       │
│ execution/ ── jobs table (FOR UPDATE SKIP LOCKED) ── Worker (2 lanes: interactive,    │
│      service (lifecycle)       ▲                     batch; heartbeat + lease recovery)│
│      agents registry           │ enqueue                          │ runs              │
│                                │                                  ▼                   │
│  research_agent (LangGraph) ──► instrumentation: Tracer ─► DbTraceSink ─► tracing/store│
│  retrieval_probe              (spans: agent/node/llm/tool/retrieval/rerank/validation) │
│  failure_investigator (LangGraph, read-only evidence tools)                            │
│                                                                                       │
│ llm/ Ollama provider (HTTPX) + call_structured   retrieval/ BM25 · dense · RRF · CE   │
│ evaluation/ datasets · IR metrics · correctness · runner · aggregate                  │
│ experiments/ paired compare · bootstrap CI · sign test                                │
│ diagnosis/ evidence tools · deterministic rules · investigator graph                  │
└───────────────────────┬───────────────────────────────────┬───────────────────────────┘
                        │ SQLAlchemy 2 / psycopg3            │ HTTP
                 PostgreSQL 16 (Docker Compose)        Ollama (local LLM)
```

## Request flow: one agent run

1. `POST /api/executions` validates input and config against the agent's Pydantic models,
   creates an `executions` row (`PENDING`) and a `jobs` row in **one transaction**. An
   `Idempotency-Key` returns the original execution on retry (409 if reused with a different body).
2. The worker claims the job with `UPDATE … WHERE id = (SELECT … FOR UPDATE SKIP LOCKED)`, so
   two workers can never run the same job. A heartbeat renews the lease.
3. `run_execution` atomically flips `PENDING → RUNNING` (a second call is a no-op), creates a
   `Tracer`, opens the root `agent` span and invokes the agent.
4. Every span start and end is written immediately (short transactions). The UI therefore
   shows real progress, and a crash leaves a partial trace rather than nothing.
5. On exit the execution becomes `COMPLETED`, `FAILED` (with a taxonomy category) or
   `TIMED_OUT` (deadline). Exceptions are classified and persisted, never swallowed or turned
   into success.

## Tracing model

| Concept | Implementation |
|---|---|
| Trace | one execution; 128-bit hex id (OTel width); status, duration, model, config, token totals, error category, `synthetic_fault` label |
| Span | 64-bit hex id, `parent_span_id`, kind (`agent,node,llm,tool,retrieval,rerank,validation,evaluation,custom`), monotonic duration, redacted+truncated previews, attributes, tokens, error category/message |
| Parenting | `ContextVar` holds the current span; nested `with tracer.span(...)` builds the tree. Tool calls run in a thread pool via `contextvars.copy_context()` so retrieval spans stay children of their tool span. A context parent from another trace is never used. |
| Instrumentation points | `traced_node` (LangGraph nodes), `call_structured` (LLM), `ToolRegistry.call` (tools), `RetrievalEngine.search` (stages). Agents contain no logging code. |
| Persistence rules | span start: `INSERT … ON CONFLICT DO NOTHING`; span end: upsert that only updates a row still `RUNNING` (completed spans are immutable; duplicates detected via `RETURNING`); trace end: counts/tokens recomputed in SQL; spans still `RUNNING` are closed as `interrupted`. |
| Unknown vs zero | token columns are nullable; `SUM` over unknown stays unknown; cost is `NULL` for local models. |
| External producers | `POST /api/ingest/traces` uses the same idempotent store functions. |

We use OpenTelemetry *concepts* (ids, parent/child spans, attributes). We do **not** claim
OTLP or collector compatibility.

## Research agent (`examples/research_agent`)

LangGraph `StateGraph`:
`plan → search → inspect ─(insufficient & follow-ups left)→ followup → inspect`, then
`inspect → synthesize → verify → END`.

* **plan** (LLM, JSON schema `TaskPlan`): task type, 1–3 queries, plus the original question.
* **search**: `search_documents` per query; candidates are merged by best rank.
* **inspect**: `retrieve_passages` for the top passages; optional LLM `EvidenceAssessment`.
* **followup**: at most `max_followups` extra searches.
* **synthesize** (LLM, `DraftAnswer`): answer, abstention flag, citations (passage IDs), uncertainty, conflicts.
* **verify**: `verify_citation` per citation, deterministic. Checks that the passage exists, that it was
  retrieved in *this* run, and that the claim has lexical support with numbers matching. Verdict:
  `verified | partially_supported | unsupported | invalid_citations | abstained`.

Bounds: step budget (every node), tool-call and LLM-call budgets, follow-up cap, LangGraph
recursion limit, per-tool timeouts, per-call LLM timeout, overall execution deadline, and a
repeated-identical-call guard. Tools are read-only views over the corpus; there is no shell or
filesystem tool. Documents are framed as untrusted data in the system prompt.

## Retrieval (`backend/app/retrieval`)

* Corpus: 18 markdown documents → 75 passages, stable ids `doc#n`, content-hashed.
* **BM25**: implemented directly (k1=1.5, b=0.75, non-negative IDF), with light stemming that keeps numbers.
* **Dense**: `all-MiniLM-L6-v2`, normalised embeddings, cosine; vectors cached on disk by (model, corpus hash).
* **Hybrid**: Reciprocal Rank Fusion (k=60) over the top-20 of each.
* **Rerank**: `ms-marco-MiniLM-L-6-v2` cross-encoder over the fused top-20.
* Every stage is its own span, so latency is attributable per stage.

## Evaluation, experiments, diagnosis

See `EVALUATION.md` for metric definitions. An **eval run** executes each case of a frozen
dataset as a normal traced execution, then scores it deterministically. Results are unique per
`(run, case)`, which makes runs resumable. An **experiment** creates a baseline and a candidate run on
the same dataset, then compares them pair by pair (`experiments/compare.py`).

The **Failure Investigator** (`diagnosis/investigator.py`) is a second LangGraph agent:
`gather_evidence → apply_rules → compare_reference → (hypothesize → validate) → compose`.
Its evidence tools open `SET TRANSACTION READ ONLY` sessions, so it cannot modify history.
Deterministic rules cover objective failures. The LLM is called only when no high-confidence
rule explains the outcome, and its output is validated: span IDs must exist, the category must be
in the taxonomy, and confidence is capped at 0.8 (or 0.3 if a claim is unreferenced). The
synthetic-fault label is withheld from the investigator. The investigator's own run is traced.

## Data model (PostgreSQL)

`agents`, `agent_versions`, `executions`, `traces`, `spans`, `eval_datasets`, `eval_cases`,
`eval_runs`, `eval_results`, `experiments`, `diagnoses`, `jobs`. Key constraints:
unique idempotency keys; `UNIQUE(dataset name, version)`; `UNIQUE(run_id, case_id)`;
`UNIQUE(kind, ref_id)` on jobs. Indexes support the run explorer (agent/status/started_at).
JSONB holds configs, attributes and aggregates. The schema is managed by Alembic.

## Failure recovery

| Situation | Behaviour |
|---|---|
| Client retries POST | same execution / eval run / experiment / diagnosis via idempotency key |
| Browser refresh | all state is in PostgreSQL; pages re-poll |
| Worker/process dies | lease expires → recovery marks the job FAILED, execution `FAILED/interrupted`, trace finalised with open spans closed as `interrupted` |
| Interrupted eval run / experiment | marked FAILED; `POST …/resume` re-queues; already-scored cases are kept, infrastructure failures re-run |
| Provider down during a batch | circuit breaker stops the run after 3 consecutive provider failures (resumable) |
| Measurement invalidated (e.g. host contention) | `POST /experiments/{id}/repair` re-runs named cases; previous measurements are kept in `eval_runs.repairs` |
| LLM provider down | `/api/ready` reports it; runs fail fast with `provider_connection`; history, evaluations and diagnoses stay usable |
| DB down | worker backs off exponentially (max 30 s) |

This recovery path was exercised for real: during development the machine ran out of memory,
Docker (PostgreSQL) died mid-experiment, and on restart the 16 already-scored cases were kept
and the experiment was resumed through `POST /api/experiments/{id}/resume`.

## Scaling path (not implemented)

* Run workers as separate processes or hosts. The `SKIP LOCKED` queue and leases already support many workers.
* Batch span writes (or use COPY) and partition `spans` by time. Move the read model to ClickHouse at high volume.
* Serve models behind vLLM/TGI with real concurrency. Add a pricing table so cost can be estimated for hosted APIs.
* Add an OTLP exporter/receiver for interoperability, and auth/multi-tenancy (neither exists today).

## v2: Autopilot, replay, registry, SDK
See [AUTOPILOT_ARCHITECTURE.md](AUTOPILOT_ARCHITECTURE.md) for the replay engine (reconstruction, full and stage-scoped
replay with provenance), the Autopilot Optimizer LangGraph workflow, budgeted successive-halving search, partitions,
promotion policy, the configuration registry and the SDK. New tables:
* `agent_config_versions`, `agent_active_configs`, `config_audit_events`;
* `replays`, `replay_checkpoints`;
* `dataset_partitions`;
* `autopilot_jobs`, `autopilot_events`, `autopilot_hypotheses`, `autopilot_candidates`, `autopilot_case_results`.

Plus `executions.config_version_id`. New worker job kinds: `replay` (interactive lane) and `autopilot` (batch lane).
