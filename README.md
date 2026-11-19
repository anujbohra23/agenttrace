# AgentTrace

**AI Agent Observability, Failure Diagnosis & Reliability Engineering**

**Observe → Detect → Diagnose → Experiment → Verify → Approve**

AgentTrace is a local-first reliability engineering platform for AI agents. It helps developers understand how agents execute, identify failures using structured evidence, evaluate proposed improvements, and prevent unsafe configurations from being promoted.

AgentTrace combines **execution tracing, behavioral policies, incident management, controlled replay, and safety-gated optimization** in one system.

Built with **Python 3.12, FastAPI, PostgreSQL, LangGraph, Ollama, and Next.js**.

## 1. The Problem

AI agents are difficult to debug because their execution is often nonlinear and nondeterministic.

An agent may:

- Make multiple LLM calls.
- Invoke external tools and APIs.
- Transition between workflow nodes.
- Retry failed operations.
- Pass intermediate results between agents.
- Modify external state.
- Produce an incorrect answer despite apparently successful tool execution.

When something goes wrong, developers need to answer several questions:

1. Where did the failure originate?
2. Which operations contributed to it?
3. Did the execution violate a reliability or safety constraint?
4. Can the failure be reproduced?
5. Does a proposed fix improve the outcome without introducing regressions?

Traditional logs alone may not provide sufficient execution context to answer these questions.

**AgentTrace connects execution evidence to failure detection, investigation, and controlled improvement.**

## 2. What AgentTrace Does

| Capability | Description |
|---|---|
| **Agent Observability** | Capture hierarchical execution traces, LLM calls, tool calls, node transitions, retries, and errors |
| **Policy Evaluation** | Evaluate behavior against deterministic, configurable rules |
| **Incident Management** | Create incidents linked to policy violations and supporting execution evidence |
| **Failure Investigation** | Diagnose failures using structured traces, deterministic checks, and evidence-grounded analysis |
| **Replay** | Reconstruct and re-execute supported workflows in controlled environments |
| **Experimentation** | Compare baseline and candidate configurations using paired evaluation scenarios |
| **Optimization** | Search for candidate improvements subject to quality, regression, and safety constraints |
| **Configuration Management** | Version configurations, require approval, maintain audit history, and support rollback |
| **External Agent Integration** | Instrument independently developed Python and LangGraph agents using the AgentTrace SDK |

The system is designed around a reliability lifecycle:

**Execution → Trace Collection → Policy Evaluation → Failure Investigation → Controlled Experimentation → Safety Verification → Approval**

Not every agent supports every stage. External SDK integrations currently support observation and policy evaluation; replay and optimization require additional trusted adapters.

---

## 3. System Architecture

AgentTrace separates agent execution from instrumentation, reliability analysis, and presentation.

```text
                    AI AGENT EXECUTION
          ┌────────────────────────────────┐
          │ LangGraph / Python Agents      │
          │ LLM Calls · Tools · State      │
          │ Node Transitions · Retries     │
          └───────────────┬────────────────┘
                          │
                          ▼
          ┌────────────────────────────────┐
          │ AgentTrace Python SDK          │
          │                                │
          │ Run and Span Instrumentation   │
          │ Framework Callback Adapters    │
          │ Structured Execution Events    │
          │ Metadata and Error Capture     │
          └───────────────┬────────────────┘
                          │ HTTP
                          ▼
          ┌────────────────────────────────┐
          │ FastAPI Backend                │
          │                                │
          │ Trace Ingestion                │
          │ Validation and Persistence     │
          │ Run and Agent Management       │
          │ Reliability APIs               │
          └───────────────┬────────────────┘
                          │
                          ▼
          ┌────────────────────────────────┐
          │ PostgreSQL                     │
          │                                │
          │ Runs · Spans · Events          │
          │ Policies · Evaluations         │
          │ Incidents · Configurations     │
          └───────────────┬────────────────┘
                          │
              ┌───────────┴───────────┐
              │                       │
              ▼                       ▼
    ┌──────────────────┐   ┌──────────────────┐
    │ Policy Engine    │   │ Investigation    │
    │                  │   │ and Diagnosis    │
    │ PASS / FAIL      │   │                  │
    │ UNKNOWN / N/A    │   │ Evidence-Based   │
    │ Incident Creation│   │ Failure Analysis │
    └─────────┬────────┘   └─────────┬────────┘
              │                      │
              └───────────┬──────────┘
                          │
                          ▼
          ┌────────────────────────────────┐
          │ Next.js Dashboard              │
          │                                │
          │ Agents · Run Explorer          │
          │ Trace Timeline · Policies      │
          │ Incidents · Experiments        │
          │ Configurations                 │
          └────────────────────────────────┘


          SEPARATE CONTROLLED OPTIMIZATION PATH

          Supported Agent / Adapter
                     │
                     ▼
              Sandbox Replay
                     │
                     ▼
             Candidate Evaluation
                     │
                     ▼
             Safety and Holdout Gates
                     │
                     ▼
             Recommendation / Block
                     │
                     ▼
             Human Approval / Rollback
```

### Core architectural decisions

**Python SDK:** Provides a common instrumentation interface for agent execution while allowing framework-specific integrations.

**FastAPI:** Handles ingestion and reliability APIs in the same Python ecosystem as the SDK, evaluation code, and agent workflows.

**PostgreSQL:** Persists execution traces, evaluation records, incidents, and configuration history.

**LangGraph:** Supports explicit graph-based execution, node transitions, tool interactions, and multi-step agent workflows.

**Next.js:** Provides an interactive interface for exploring traces, inspecting incidents, and reviewing experiments.

**Deterministic policies:** Make measurable reliability and safety constraints explicit, reproducible, and auditable.

**Controlled evaluation:** Separates experimental improvements from unrestricted changes to live agent behavior.

The current implementation is intended for local development and controlled evaluation. Production-scale ingestion, multi-tenant security, and broader framework interoperability remain future work.

---

## 4. Agent Observability

AgentTrace records execution as a hierarchy of traces and spans.

### Trace

A trace represents an entire agent execution.

### Span

A span represents an individual operation inside that execution, such as:

- An LLM invocation.
- A tool call.
- A LangGraph node.
- A retrieval operation.
- A state transition.
- A retry or error-producing operation.

Parent-child relationships preserve execution context.

### Example

```text
Trace: Research Agent Run
│
├── Node: Plan
│   └── LLM Call
│
├── Node: Search
│   ├── Retrieval: BM25
│   ├── Retrieval: Dense
│   ├── Fusion: RRF
│   └── Cross-Encoder Reranking
│
├── Node: Synthesize
│   └── LLM Call
│
└── Node: Verify
    └── Citation Verification
```

The dashboard provides:

- Hierarchical span inspection.
- Execution timelines.
- Tool and model-call metadata.
- Error and retry visibility.
- Execution metrics.
- Links between runs, policy evaluations, and incidents.

The goal is to preserve enough context to understand what happened during execution, rather than relying on isolated log messages.

---

## 5. Python SDK and External Agent Integration

AgentTrace includes a standalone Python instrumentation package:

` sdk/agenttrace_sdk `

The SDK supports structured run and span reporting and integration with Python-based agents.

V3 extends the event model with:

- Agent runs and hierarchical spans.
- Tool calls and side-effect metadata.
- Attempted versus applied operations.
- Multi-agent handoffs.
- State changes.
- Execution links and metrics.
- Idempotent, out-of-order-safe ingestion.
- Server-granted capability levels.

### Capability levels

| Capability | Meaning |
|---|---|
| **OBSERVE** | Capture execution, evaluate policies, and investigate failures |
| **REPLAY** | Re-execute supported workflows using a trusted adapter |
| **OPTIMIZE** | Evaluate supported configuration changes through controlled experiments |

Capabilities are explicitly granted by the server rather than assumed from agent registration.

### Independent LangGraph ReAct Agent

To validate AgentTrace beyond its built-in workflows, the project integrates an independently developed open-source LangGraph ReAct agent.

**Integration details:**

- Upstream project: `langchain-ai/react-agent`
- Pinned upstream commit: `d3b771365dbe01e92bdd28286ee41610cd69302f`
- License: MIT
- Framework: LangGraph
- Model: Ollama-hosted `qwen2.5:7b-instruct`
- Tool interface: Tavily search client
- Instrumentation: AgentTrace LangGraph callback adapter
- Capability: **OBSERVE**

The integration preserves the upstream agent implementation and uses AgentTrace instrumentation to capture its execution.

The example is located at:

`examples/external_react_agent/`

The LangGraph SDK adapter is located at:

`sdk/agenttrace_sdk/langgraph_v3.py`

The example uses a local HTTP fixture service for deterministic search responses and controlled failure injection. This means the agent's LangGraph execution and model calls are real, while the search data and injected failures are controlled test inputs.

### Why this integration matters

Testing only built-in agents would not demonstrate whether AgentTrace can observe independently developed workflows.

The external integration exercises the boundary between an existing agent implementation and AgentTrace's SDK, backend, policy evaluation, and incident pipeline.

**Current limitation:** The external ReAct agent is observation-only. General-purpose replay and optimization are not enabled for this integration.

---

## 6. End-to-End Failure Detection

One demonstrated integration test uses an intentionally injected HTTP 500 failure in the external agent's search tool.

### Scenario

The external ReAct agent attempts to use its search tool.

The local search fixture responds with HTTP 500.

The agent executes retry behavior, and AgentTrace captures the resulting tool failures.

### Execution flow

```text
External LangGraph ReAct Agent
            │
            ▼
       LLM Tool Decision
            │
            ▼
       Search Tool Call
            │
            ▼
       HTTP 500 Failure
            │
            ▼
       Retry / Subsequent Call
            │
            ▼
       HTTP 500 Failure
            │
            ▼
       AgentTrace SDK
            │
            ▼
       Persisted Execution Trace
            │
            ▼
       Policy Evaluation
            │
            ▼
       Search Errors Policy: FAIL
            │
            ▼
       High-Severity Incident
            │
            ▼
       Evidence in Dashboard
```

### Observed results

| Item | Result |
|---|---|
| Agent | External LangGraph ReAct |
| Execution | Real LangGraph and Ollama execution |
| Fault | Injected HTTP 500 from local search fixture |
| Failed search calls | 2 |
| Search-error policy | FAIL |
| Search-budget policy | PASS |
| Incident | Automatically created |
| Evidence | Linked to execution trace and failing tool operations |

The failure demonstrates that AgentTrace can connect actual execution events to policy evaluation and incident creation.

The injected failure is synthetic and intentionally reproducible; it is not a claim of a production outage.

### What this demonstrates

1. An independently developed agent can be instrumented.
2. The SDK captures real execution events.
3. Failed tool calls remain visible in the trace.
4. Policies can evaluate completed executions.
5. High-severity violations can create evidence-linked incidents.
6. Developers can inspect the sequence of operations leading to the violation.

---

## 7. Behavioral Policies

AgentTrace evaluates agent behavior against configurable, typed JSON policies.

Policy results include:

| Status | Meaning |
|---|---|
| **PASS** | Available evidence satisfies the policy |
| **FAIL** | Available evidence demonstrates a violation |
| **UNKNOWN** | Insufficient evidence to determine compliance |
| **N/A** | The policy does not apply to the execution |

Policies are evaluated using deterministic rules and supporting evidence.

Examples include:

- Maximum permitted tool failures.
- Tool-call budgets.
- Refund eligibility constraints.
- Unsafe write prevention.
- Multi-agent handoff integrity.
- Required state and provenance checks.

### Detection versus enforcement

AgentTrace supports post-execution policy detection.

V3 also includes a fail-closed preflight gateway for supported sensitive operations.

These are different mechanisms:

- **Detection** identifies a violation using observed execution evidence.
- **Enforcement** checks an operation before it is allowed to proceed.

The existence of a policy does not imply that every external agent's actions can be intercepted or blocked.

---

## 8. Incident Management and Failure Investigation

AgentTrace links reliability violations to supporting execution evidence.

An incident can identify:

- The affected agent.
- The relevant run.
- The violated policy.
- Severity.
- Supporting spans and events.
- Available failure context.

This enables developers to move from an incident to the underlying execution without manually reconstructing the entire workflow.

### Failure Investigator

AgentTrace also includes an evidence-grounded investigation workflow.

Its design combines:

- Deterministic diagnosis for objective failures.
- LLM-generated hypotheses for ambiguous failures.
- Validation against available execution evidence.
- Alternative explanations.
- Verification steps.
- Suggested remediation.

The investigator is designed to distinguish observed facts from hypotheses.

A failing tool span can establish that a tool operation failed. It does not, by itself, prove every downstream causal relationship or the ultimate root cause.

---

## 9. Built-In Agents and Evaluation Workflows

AgentTrace includes several workflows used to exercise different reliability capabilities.

| Workflow | Purpose | Execution characteristics |
|---|---|---|
| **Research Agent** | Retrieval, generation, citation verification, and evaluation | LangGraph and real Ollama model execution |
| **Refund Agent** | Financial safety, state changes, policy enforcement, and optimization | Deterministic simulation using disposable order and ledger state |
| **Finance Workflow** | Multi-agent handoffs and provenance validation | Controlled Researcher → Analyst → Writer workflow |
| **External ReAct Agent** | Validate independent agent instrumentation | Real LangGraph and Ollama execution with controlled search fixtures |
| **Support Agent Example** | Demonstrate SDK integration | Python agent integration example |

### Research Agent

The research workflow follows:

```text
Plan
  ↓
Search
  ↓
Inspect
  ↔
Follow-up
  ↓
Synthesize
  ↓
Verify
```

It supports:

- Retrieval from a local document corpus.
- LLM-based planning and synthesis.
- Citation-aware answers.
- Deterministic citation verification.
- Abstention when evidence is insufficient.
- Per-stage retrieval and execution metrics.

### Refund Agent

The refund workflow runs against a disposable PostgreSQL order and ledger simulator.

It tests whether candidate workflows:

- Respect refund eligibility.
- Avoid unsafe repeated operations.
- Maintain correct state.
- Handle conditional writes.
- Satisfy configured safety invariants.

The live refund path refuses real financial operations.

**No real customer refunds or payments are executed.**

### Finance Workflow

The finance workflow models a multi-agent pipeline:

**Researcher → Analyst → Writer**

It tests whether information is transferred correctly between agents and whether corrupted handoff fields can be localized.

The scenarios use controlled synthetic data rather than real financial reporting.

---

## 10. Replay and Controlled Experimentation

AgentTrace includes replay capabilities for supported workflows.

Replay is useful because observing a failure does not automatically establish whether a proposed change will fix it.

The replay system supports:

- Reconstruction of prior execution context.
- Full counterfactual replay for supported workflows.
- Stage-scoped replay from checkpoints.
- Hash-checked reuse boundaries.
- Provenance of reused versus re-executed stages.
- Controlled comparison of baseline and candidate configurations.

V3 extends replay through adapter-backed workflows with stage checkpoints and downstream invalidation.

### Replay limitations

Replay is not universally equivalent to reproducing a real-world execution.

External agents may depend on:

- Changing API responses.
- Database state.
- Nondeterministic model outputs.
- Tool side effects.
- External services.
- Irreversible operations.

Therefore, arbitrary external-agent replay requires trusted adapters and appropriate isolation.

---

## 11. Autopilot Optimization

AgentTrace includes an Autopilot workflow for supported agents.

Its purpose is to coordinate failure investigation and candidate evaluation rather than blindly modify agent behavior.

### Optimization lifecycle

```text
Select Target Failure
          │
          ▼
Reconstruct Execution
          │
          ▼
Diagnose Failure
          │
          ▼
Generate Candidate Changes
          │
          ▼
Replay Target Scenarios
          │
          ▼
Evaluate Regression Scenarios
          │
          ▼
Evaluate Holdout Scenarios
          │
          ▼
Apply Safety and Policy Gates
          │
          ▼
RECOMMEND / REJECT / BLOCKED_UNSAFE
          │
          ▼
Human Approval
          │
          ▼
Configuration Promotion / Rollback
```

### Evaluation methodology

The optimization system uses:

- Baseline-versus-candidate comparisons.
- Paired scenarios.
- Versioned evaluation datasets.
- Explicit experiment budgets.
- Regression checks.
- Holdout evaluation.
- Safety constraints.
- Configuration approval.

The earlier research-agent Autopilot also includes successive-halving search, bootstrap confidence intervals, sign tests, and Pareto comparisons.

### Safety-first optimization

Improving a quality metric does not automatically make a candidate safe.

For example, a refund workflow may successfully complete more requests while incorrectly issuing excessive refunds.

AgentTrace treats safety constraints separately from task-success metrics.

A candidate that violates critical constraints can be blocked even if it improves average quality.

---

## 12. V3 Refund Optimization Results

Controlled synthetic evaluations demonstrated both unsafe and eligible improvements.

### Unsafe candidate

| Metric | Baseline | Candidate |
|---|---:|---:|
| Successful optimization scenarios | 4/9 | 9/9 |
| Remaining over-refunds | — | $100 |
| Safety status | — | **BLOCKED_UNSAFE** |

The candidate improved the task-quality score but still exhibited unsafe behavior.

AgentTrace blocked the candidate instead of recommending promotion.

### Eligible candidate

A separate evaluation used an audited safer baseline.

| Metric | Baseline | Candidate |
|---|---:|---:|
| Successful optimization scenarios | 8/9 | 9/9 |
| Holdout improvements | — | 1 |
| Holdout regressions | — | 0 |
| Evaluated safety invariants | — | No violations observed |
| Verdict | — | **RECOMMEND** |

The eligible candidate received a recommendation and was approved through the configuration workflow.

**Interpretation:** These are results from deterministic synthetic scenarios. They demonstrate the behavior of the evaluation and safety-gating mechanisms, not statistical guarantees about real-world financial operations.

### Finance optimization

A controlled finance workflow experiment improved the evaluated task score from **2/4 to 4/4**, but unsafe behavior remained, including an incorrect report and handoff corruption.

The candidate was marked **BLOCKED_UNSAFE**.

This further demonstrates that task completion and safety are separate evaluation dimensions.

For the original V3 experiment details, see:

- [V3 Evaluation](docs/v3/EVALUATION.md)
- [V3 Replay and Safety](docs/v3/REPLAY_AND_SAFETY.md)
- [V3 Optimizer](docs/v3/OPTIMIZER.md)

---

## 13. Retrieval and Research Evaluation

The original research-agent system includes a hybrid retrieval pipeline.

### Retrieval architecture

```text
User Query
    │
    ├── BM25 Sparse Retrieval
    │
    └── MiniLM Dense Retrieval
              │
              ▼
    Reciprocal Rank Fusion
              │
              ▼
    Cross-Encoder Reranking
              │
              ▼
    Retrieved Evidence
              │
              ▼
    LLM Synthesis + Verification
```

### Retrieval-only results

NDCG@5 on two frozen evaluation datasets:

| Dataset | BM25 | Dense | Hybrid RRF | Hybrid + Rerank |
|---|---:|---:|---:|---:|
| kestrel-qa | 0.835 | 0.750 | 0.839 | **0.877** |
| kestrel-qa-paraphrase | 0.392 | 0.458 | 0.510 | **0.686** |

Retrieval latency increased with reranking:

- `kestrel-qa`: approximately 2.1 ms to 90 ms.
- `kestrel-qa-paraphrase`: approximately 1.2 ms to 86 ms.

### Statistical evaluation

Paired bootstrap 95% confidence intervals for the change in NDCG@5:

| Dataset | Improvement | 95% CI | Interpretation |
|---|---:|---|---|
| kestrel-qa | +0.042 | [−0.005, +0.097] | No statistically significant difference established |
| kestrel-qa-paraphrase | +0.294 | [+0.171, +0.433] | Hybrid + rerank performed better |

Under vocabulary mismatch, BM25 retrieval quality declined substantially, while dense retrieval and reranking improved retrieval effectiveness.

However, this came with significantly higher retrieval latency.

### End-to-end agent results

On 46 paired cases using `qwen2.5:7b`:

| Metric | BM25 | Hybrid + Rerank |
|---|---:|---:|
| Task success | 91.3% | 87.0% |
| Median latency | 26.0 s | 27.0 s |

The task-success confidence interval for the difference was [−13.0, +4.3] percentage points.

The evaluation did not establish a statistically significant end-to-end improvement.

**Important finding:** Better retrieval metrics do not necessarily translate into better full-agent task success. End-to-end evaluation remains necessary.

Detailed methodology and measurement notes are available in [Evaluation](docs/EVALUATION.md).

---

## 14. Configuration Registry and Approval

AgentTrace includes a configuration-management workflow supporting:

- Immutable configuration versions.
- Active configuration pointers.
- Optimistic concurrency.
- Audit history.
- Human approval.
- Rollback.
- Association of ordinary runs with active configurations.

This separates experiment recommendations from activation decisions.

A candidate can be evaluated and recommended without automatically becoming the active configuration.

The configuration registry is designed to make changes reviewable and reversible.

---

## 15. Quick Start

### Prerequisites

- Python 3.12
- Node.js 20+
- Docker
- PostgreSQL through Docker
- Ollama
- `qwen2.5:7b-instruct`

For machines with 16 GB of memory, limiting Docker Desktop memory to approximately 2 GB is recommended.

### Clone the repository

```bash
git clone https://github.com/anujbohra23/agenttrace.git
cd agenttrace
```

### Bootstrap

```bash
./scripts/bootstrap.sh
```

This initializes the Python environment, dependencies, PostgreSQL, migrations, retrieval models, and frontend packages.

### Download the local model

```bash
ollama pull qwen2.5:7b-instruct
```

Start Ollama if it is not already running:

```bash
OLLAMA_MAX_LOADED_MODELS=1 ollama serve
```

### Start the backend

In a separate terminal:

```bash
./scripts/run_backend.sh
```

Backend:

`http://127.0.0.1:8000`

The API runs the background worker in-process by default. To run the worker as a separate process instead:

```bash
AGENTTRACE_WORKER_ENABLED=false ./scripts/run_backend.sh   # API only (still applies migrations)
./scripts/run_worker.sh                                     # worker; refuses to start on an outdated schema
```

`GET /api/ready` reports live workers per lane, migration status and queue depth (`can_process_jobs`). It returns
503 when the database is down or its schema is behind. See `docs/architecture/m1-pr2-worker-separation.md`.

### Or run everything in Docker (development only)

```bash
./scripts/compose_secrets.sh                  # once: generates .secrets/ (gitignored)
docker compose --profile app up -d --build    # PostgreSQL, migrations, API, worker, web UI
open http://127.0.0.1:3000
```

- Ollama runs on the host by default (recommended on macOS); `--profile ollama` adds a CPU-only container.
- The API runs in token mode. The web container's server-side proxy holds the API key, so browsers never see it.
- The app profile uses the same PostgreSQL volume as source mode, so `migrate` upgrades that database. Back it up
  first.
- Don't run the containers and source mode at the same time (both use ports 8000 and 3000).
- **Development only.** Any external or multi-user use needs real user authentication, TLS, tenant isolation and
  source-bound API keys, none of which this provides. See `docs/architecture/m1-pr3-containers.md`.

`docker compose up -d` without a profile starts only PostgreSQL, as before.

### Start the frontend

In another terminal:

```bash
./scripts/run_frontend.sh
```

Dashboard:

`http://localhost:3000`

### Optional: Seed demonstration data

```bash
.venv/bin/python scripts/seed_demo.py
```

This populates demonstration data using controlled agent runs, injected failures, diagnoses, and experiments.

### Run the external LangGraph example

With the backend, Ollama, and required dependencies running:

```bash
./scripts/run_external_react_agent.sh
```

The example exercises the independent ReAct agent and its AgentTrace instrumentation.

Consult the external example and integration guide for the available scenarios and fixture-server configuration.

### Smoke test

```bash
.venv/bin/python scripts/smoke_test.py
```

The smoke test exercises the running stack, including agent execution, trace hierarchy, evaluation, failure injection, diagnosis, and retrieval experiments.

---

## 16. Testing and Validation

AgentTrace uses multiple testing layers:

| Test category | Purpose |
|---|---|
| Unit tests | Validate tracing, policy logic, evaluation calculations, and component behavior |
| PostgreSQL integration tests | Verify persistence, API contracts, replay, and incident workflows |
| ML tests | Evaluate retrieval and model-backed functionality |
| Ollama integration tests | Exercise real model execution |
| Frontend tests | Validate UI components and presentation logic |
| Playwright tests | Validate browser-level workflows |
| External-agent integration | Verify independent LangGraph execution, tracing, and incident detection |

### Backend tests

```bash
cd backend

../.venv/bin/pytest -m "not ollama"
../.venv/bin/pytest -m ollama
```

### Static checks

```bash
../.venv/bin/ruff check app tests ../examples
../.venv/bin/mypy
```

### Frontend tests

```bash
cd ../frontend

npm test
npm run typecheck
npm run lint
npx playwright test
```

### Latest development validation

The latest reported V3 external-integration validation included:

- **296 passing backend tests**
- **2 real Ollama integration tests**
- **14 passing frontend tests**
- **15 passing Playwright tests**
- **3 expected skips** in environment-gated or already-approved demonstration cases

These figures reflect the latest reported development run and should be reconfirmed against the current checkout before being treated as a fresh test report.

Scripted-LLM tests replace the model with deterministic responses. They verify orchestration, persistence, and reliability logic rather than the quality of the underlying language model.

### Continuous integration

`.github/workflows/ci.yml` runs on pull requests and on pushes to `main`. It has three jobs:

| Job | Steps |
|---|---|
| Backend lint and types | `ruff check app tests ../examples ../sdk`, `mypy` |
| Backend tests | PostgreSQL 16 service; `alembic upgrade head` + `alembic check`; `pytest -m "not ollama"`; JUnit report uploaded as an artifact |
| Frontend | `npm ci`, `npm run typecheck`, `npm run lint`, `npm test`, `npm run build` |

Real-model tests (`pytest -m ollama`) and Playwright are **not** run in CI. They need a running Ollama server and the full seeded stack, and remain manual.

- **Reproducible dependencies:** `backend/constraints.txt` pins every backend dependency (direct and transitive) to the versions the local suite was verified with. CI installs with `pip install -c backend/constraints.txt ...`. Regenerate it deliberately, in its own change, after the full local suite passes: `./scripts/refresh_constraints.sh`.
- **No GPU downloads:** CI installs CPU-only PyTorch from the PyTorch CPU index, and fails if any `nvidia-*` or `triton` package is installed.
- **Caching:** pip and npm dependencies, and the two retrieval models (`~/.cache/huggingface/hub`).

---

## 17. Repository Structure

```text
agenttrace/
│
├── backend/
│   ├── app/
│   │   ├── api/
│   │   ├── core/
│   │   ├── db/
│   │   ├── instrumentation/
│   │   ├── tracing/
│   │   ├── execution/
│   │   ├── llm/
│   │   ├── retrieval/
│   │   ├── evaluation/
│   │   ├── experiments/
│   │   └── diagnosis/
│   ├── alembic/
│   └── tests/
│
├── sdk/
│   └── agenttrace_sdk/
│       └── langgraph_v3.py
│
├── examples/
│   ├── research_agent/
│   ├── support_agent/
│   └── external_react_agent/
│
├── evals/
│   ├── datasets/
│   └── results/
│
├── frontend/
│   └── Next.js application
│
├── docs/
│   ├── ARCHITECTURE.md
│   ├── API.md
│   ├── EVALUATION.md
│   ├── DECISIONS.md
│   ├── DEMO.md
│   ├── INTERVIEW.md
│   ├── LIMITATIONS.md
│   ├── AUTOPILOT_ARCHITECTURE.md
│   ├── AUTOPILOT_EVALUATION.md
│   └── v3/
│
└── scripts/
    ├── bootstrap.sh
    ├── run_backend.sh
    ├── run_frontend.sh
    ├── run_external_react_agent.sh
    ├── seed_demo.py
    └── smoke_test.py
```

This is a high-level repository map, not an exhaustive file listing.

---

## 18. Documentation

### Core architecture and evaluation

- [Architecture](docs/ARCHITECTURE.md)
- [API](docs/API.md)
- [Evaluation](docs/EVALUATION.md)
- [Design Decisions](docs/DECISIONS.md)
- [Demo](docs/DEMO.md)
- [Interview Notes](docs/INTERVIEW.md)
- [Limitations](docs/LIMITATIONS.md)

### Autopilot

- [Autopilot Architecture](docs/AUTOPILOT_ARCHITECTURE.md)
- [Autopilot Evaluation](docs/AUTOPILOT_EVALUATION.md)
- [Autopilot Demo](docs/AUTOPILOT_DEMO.md)
- [SDK](docs/SDK.md)

### V3 reliability engineering

- [V3 Architecture](docs/v3/ARCHITECTURE.md)
- [Integration Guide](docs/v3/INTEGRATION_GUIDE.md)
- [Policies](docs/v3/POLICIES.md)
- [Replay and Safety](docs/v3/REPLAY_AND_SAFETY.md)
- [Optimizer](docs/v3/OPTIMIZER.md)
- [Evaluation](docs/v3/EVALUATION.md)
- [Demo](docs/v3/DEMO.md)
- [Failure Matrix](docs/v3/FAILURE_MATRIX.md)
- [Limitations](docs/v3/LIMITATIONS.md)

---

## 19. Current Limitations

AgentTrace is a functional local research and engineering prototype, not a production-hosted reliability service.

Important limitations include:

**External replay and optimization**

External SDK agents currently support observation and policy evaluation. General-purpose replay and optimization require trusted adapters that can safely reproduce state, tools, and side effects.

**Synthetic evaluations**

Refund, finance, and injected-failure scenarios use controlled synthetic environments. Their results do not establish performance or safety guarantees in real-world deployments.

**Instrumentation overhead**

The current external SDK ingestion path is synchronous. Production use would benefit from asynchronous exporting, buffering, batching, and stronger isolation between agent execution and telemetry delivery.

**Production scalability**

The platform has not been validated for large-scale, multi-tenant ingestion. Durable queues, horizontal scaling, retention policies, and load testing would be important future additions.

**Security**

The default authentication mode is intended for local use.

`AGENTTRACE_AUTH_MODE=local` accepts loopback clients only. Token mode adds scoped API keys, but the project does not provide full user management or production-grade tenant isolation.

**Do not expose the default local deployment directly to a public network.**

**Generalization**

Results from a limited set of agent workflows, datasets, and fault injections should not be interpreted as proof of reliability across arbitrary agents.

---

## 20. Future Work

Potential next steps include:

1. **OpenTelemetry interoperability** — Support standardized trace export and existing observability infrastructure.
2. **Asynchronous SDK delivery** — Reduce instrumentation overhead and isolate agents from telemetry failures.
3. **Scalable ingestion** — Introduce durable queues and independently scalable workers.
4. **Additional framework adapters** — Extend support beyond the current Python and LangGraph integrations.
5. **Trusted external replay** — Define safe adapter contracts for external tools, state, and side effects.
6. **Production security** — Add stronger authentication, access controls, tenant isolation, and sensitive-data handling.
7. **Broader evaluation** — Expand real-world agent workloads, failure scenarios, and longitudinal reliability measurements.

---

## 21. Key Engineering Lessons

AgentTrace explores several principles of reliable AI systems.

**Observability is necessary but insufficient.** Capturing an error is useful, but developers also need context, evidence, and a way to evaluate possible fixes.

**Task success is not the same as safety.** A candidate can improve completion rates while introducing unacceptable behavior.

**Evaluation must be reproducible.** Controlled scenarios, paired comparisons, and holdout tests help distinguish improvements from regressions.

**Evidence should be separated from hypotheses.** A trace can demonstrate that an operation failed, while causal explanations may require further verification.

**External integrations matter.** Instrumenting an independently developed agent is a stronger test of an observability platform than testing only purpose-built examples.

**Production reliability requires operational engineering.** Trace correctness, SDK failure isolation, scalability, security, and interoperability are as important as the dashboard and analysis features.

---

## 22. Project Summary

AgentTrace brings together agent execution tracing, policy-based reliability monitoring, evidence-linked incident management, and controlled optimization.

The project demonstrates:

- Instrumentation of real LangGraph and Ollama executions.
- Hierarchical traces with model, tool, and workflow context.
- Deterministic policy evaluation and incident generation.
- Independent external-agent integration.
- Controlled failure injection and reproducible testing.
- Safety-gated configuration optimization for supported workflows.
- A complete Python backend and Next.js dashboard.

**The central idea is simple: instead of guessing why an AI agent failed and whether a fix works, use execution evidence and controlled evaluation to make those decisions more systematic, measurable, and auditable.**

---

**Status:** Local-first research and engineering prototype

**Repository:** https://github.com/anujbohra23/agenttrace

**License:** See repository license information. The integrated upstream LangGraph ReAct example is MIT-licensed.
