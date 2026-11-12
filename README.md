# AgentTrace

**Run agents. Understand their behaviour. Diagnose failures. Measure improvements.**
**v2 Autopilot: Observe → Diagnose → Improve → Verify → Approve.**

AgentTrace is a local AI-engineering platform that executes LangGraph agents, records every
model call, tool call and retrieval stage as a persisted trace, scores runs against frozen
datasets, diagnoses failures with an evidence-grounded investigator agent, and compares
configurations in paired, statistically honest experiments.

Everything the UI shows comes from real executions stored in PostgreSQL. There are no mocked
traces and no fabricated metrics. Synthetic failures are deterministic injections into real
mechanisms, and they are labelled as such.

| | |
|---|---|
| **Observability** | Hierarchical spans (agent → LangGraph node → LLM / tool → retrieval stage), waterfall timeline, span inspector, live progress, idempotent ingestion API |
| **Research agent** | LangGraph: plan → search → inspect ⇄ follow-up → synthesize → verify; local LLM via Ollama; cited answers with deterministic citation verification; abstention |
| **Retrieval (ML)** | BM25 (from scratch), MiniLM dense, Reciprocal Rank Fusion, cross-encoder reranking; per-stage latency |
| **Evaluation** | Versioned, content-hashed datasets (46 + 24 cases); Recall/Precision/MRR/NDCG@K, correctness, grounding, tool, reliability and latency metrics; every case links to its trace |
| **Experiments** | Baseline vs candidate on the same frozen data; per-case improved/regressed/unchanged/inconclusive; bootstrap 95% CI and sign test |
| **Diagnosis** | Failure Investigator (LangGraph, read-only DB access): deterministic rules for objective failures, validated LLM hypotheses for ambiguous ones, with evidence spans, alternatives, verification steps and remediation |

## v2: Autopilot

| | |
|---|---|
| **Replay engine** | Read-only reconstruction of past runs; full counterfactual replay; stage-scoped synthesis replay from checkpoints behind a hash-checked boundary; provenance of what was reused and what was executed |
| **Autopilot Optimizer** | LangGraph workflow: reconstruct → diagnose (deterministic rules + reproduction) → evidence-grounded hypotheses → schema-validated candidates → target replays → successive-halving regression search → held-out validation → policy gates → recommendation |
| **Search & statistics** | Declared search space; budgets for executions, LLM calls, tokens and wall clock (concurrency 1); paired bootstrap CI and sign test; Pareto view; held-out details hidden until the end, with reuse counted |
| **Configuration registry** | Immutable versions, optimistic-concurrency active pointer, audit log, human approval, rollback; ordinary runs use the active version |
| **SDK** | `sdk/agenttrace_sdk`: instrument any Python or LangGraph agent over HTTP (redaction, retries, delivery report); example `examples/support_agent` |

Real-model outcomes (docs/AUTOPILOT_EVALUATION.md):
* **multi-09, first job: REJECT.** Generic completeness instructions failed.
* **multi-09, second job: RECOMMEND `enumerate_specifics`.** It fixed the target, an LLM-proposed alternative that regressed `conflict-02` was eliminated, and there were 0 regressions on 6+6 cases. That is non-inferiority, not general improvement. The recommendation was approved in the UI: a real run on v2 answered correctly, and the configuration was rolled back.
* **multi-05 retrieval miss: REJECT, twice.** Widening the context surfaced half of the evidence, but the root cause (query planning) is outside the search space.

Docs: [AUTOPILOT_ARCHITECTURE](docs/AUTOPILOT_ARCHITECTURE.md) · [AUTOPILOT_EVALUATION](docs/AUTOPILOT_EVALUATION.md) · [AUTOPILOT_DEMO](docs/AUTOPILOT_DEMO.md) · [SDK](docs/SDK.md)

## v3: Agent reliability engineering

| | |
|---|---|
| **Connect any agent** | SDK v3 events (runs, spans, tool calls with effect and attempted vs applied, handoffs with units and sources, state changes, links, metrics); idempotent, out-of-order-safe ingestion; server-granted capability levels OBSERVE / REPLAY / OPTIMIZE |
| **Policies** | Typed JSON rules (no code), deterministic PASS / FAIL / UNKNOWN / N/A with witnesses; posthoc detection plus a fail-closed preflight gateway for sensitive writes |
| **Simulated side effects** | Refund agent on a disposable PostgreSQL order/ledger simulator; the live refund path always refuses; outcomes graded from the ledger |
| **Multi-agent provenance** | Researcher → Analyst → Writer; lineage checks localize the earliest corrupted handoff field; incidents record their evidence basis |
| **Generic replay & optimizer** | Stage checkpoints with downstream invalidation; one optimizer core for any adapter-backed agent, with paired holdout comparison, safety gates and approval-only promotion |

Deterministic, synthetic results (docs/v3/EVALUATION.md): the refund optimizer went from 4 to 9 of 9 on the
optimization split and improved 3 of 9 holdout cases with 0 regressions. Over-refunds fell from $370 to
$100, and the remaining $100 is flagged. The finance workflow went from 2 to 4 of 4 with a non-inferior
holdout, flagged "no holdout improvement". Injected handoff corruption was localized to the right agent and
field in 8 of 8 cases.

Docs: [ARCHITECTURE](docs/v3/ARCHITECTURE.md) · [INTEGRATION_GUIDE](docs/v3/INTEGRATION_GUIDE.md) · [POLICIES](docs/v3/POLICIES.md) · [REPLAY_AND_SAFETY](docs/v3/REPLAY_AND_SAFETY.md) · [OPTIMIZER](docs/v3/OPTIMIZER.md) · [EVALUATION](docs/v3/EVALUATION.md) · [DEMO](docs/v3/DEMO.md) · [FAILURE_MATRIX](docs/v3/FAILURE_MATRIX.md) · [LIMITATIONS](docs/v3/LIMITATIONS.md)

## Measured results (from this repository's runs; see docs/EVALUATION.md)

Retrieval-only, NDCG@5, all four strategies on two frozen datasets:

| Dataset | BM25 | Dense | Hybrid (RRF) | Hybrid + rerank | retrieval p50 (BM25 → +rerank) |
|---|---|---|---|---|---|
| kestrel-qa (41 judged) | 0.835 | 0.750 | 0.839 | **0.877** | 2.1 ms → 90 ms |
| kestrel-qa-paraphrase (22 judged) | 0.392 | 0.458 | 0.510 | **0.686** | 1.2 ms → 86 ms |

Paired experiments (bootstrap 95% CI of the per-case ΔNDCG@5): kestrel-qa +0.042 [−0.005, +0.097],
no significant difference; paraphrase +0.294 [+0.171, +0.433], hybrid + rerank better. Under vocabulary
mismatch BM25 collapses and reranking recovers most of the quality, at ~30–40× retrieval latency.

Full agent (qwen2.5:7b, 46 paired cases on kestrel-qa): task success 91.3% (BM25) vs 87.0%
(hybrid + rerank), CI [−13.0, +4.3] pp, so no significant difference end to end. Latency p50 is
26.0 s vs 27.0 s and is dominated by the LLM. Measurement repairs and their provenance are documented in
docs/EVALUATION.md.

## Quick start

Requirements: Python 3.12, Node 20+, Docker (PostgreSQL), Ollama with `qwen2.5:7b-instruct`.
Recommended on 16 GB machines: limit Docker Desktop memory to 2 GB.

```bash
./scripts/bootstrap.sh                 # venv, deps, Postgres, migrations, retrieval models, npm install
ollama pull qwen2.5:7b-instruct
OLLAMA_MAX_LOADED_MODELS=1 ollama serve &   # if Ollama is not already running
./scripts/run_backend.sh               # API + background worker on http://127.0.0.1:8000
./scripts/run_frontend.sh              # UI on http://localhost:3000
.venv/bin/python scripts/seed_demo.py  # optional: real demo data (agent runs, faults, diagnoses, experiments)
```

`scripts/smoke_test.py` verifies the running stack end to end (real agent run, trace hierarchy,
evaluation, synthetic failure, deterministic diagnosis, retrieval experiment).

## Tests

```bash
cd backend
../.venv/bin/pytest -m "not ollama"   # 150 tests: unit + PostgreSQL integration + ML + SDK (scripted LLM where noted)
../.venv/bin/pytest -m ollama         # real model-backed tests (needs Ollama)
../.venv/bin/ruff check app tests ../examples && ../.venv/bin/mypy
cd ../frontend
npm test                              # Vitest unit/component tests
npm run typecheck && npm run lint
npx playwright test                   # browser tests against the running stack
```

| Category | What it proves | Count |
|---|---|---|
| Unit | tracer semantics, redaction, IR metrics vs hand calculation, BM25 formula, RRF, correctness, stats, tool guards, provider errors, citation canonicalisation, diagnosis rules, search space, partitions, halving/Pareto, policy, LLM-schema typing, SDK | 87 |
| DB integration (scripted LLM) | persistence idempotency, full agent graph and tools, all 8 faults, queue/lease recovery, eval runs, experiments, resume, circuit breaker, diagnosis rules and LLM-output validation, case repair, API contracts, replay engine, registry, full Autopilot journeys, SDK ingestion | 57 |
| ML | retrieval strategies with real models; retrieval-family Autopilot jobs | 6 |
| Real provider (Ollama) | real agent run with token accounting; real provider timeout; real stage-scoped replay | 3 |
| Frontend unit | formatting, span tree, answer panel, Autopilot components | 11 |
| Browser (Playwright) | v1 workflows + Autopilot overview, workspace, replay comparison, configurations; opt-in approve/rollback on real data | 9 (+2 opt-in) |

"Scripted LLM" tests replace only the model with a deterministic stub. They verify orchestration,
tracing, persistence and evaluation logic, not model quality.

## Repository layout

```
backend/app/        api · core · db · instrumentation · tracing · execution · llm · retrieval ·
                    evaluation · experiments · diagnosis      backend/tests · backend/alembic
examples/research_agent/   corpus (18 docs) · graph · tools · faults · prompts · config
evals/datasets/     kestrel-qa-v1.json · kestrel-qa-paraphrase-v1.json      evals/results/ (run exports)
frontend/           Next.js App Router UI · components · tests (Vitest, Playwright)
docs/               ARCHITECTURE · API · EVALUATION · DECISIONS · DEMO · INTERVIEW · LIMITATIONS
                    AUTOPILOT_ARCHITECTURE · AUTOPILOT_EVALUATION · AUTOPILOT_DEMO · SDK
sdk/                agenttrace_sdk (standalone instrumentation package)
scripts/            bootstrap · run_backend · run_frontend · seed_demo · smoke_test
```

## Documentation
* [Architecture](docs/ARCHITECTURE.md): components, tracing model, data model, recovery
* [API](docs/API.md)
* [Evaluation](docs/EVALUATION.md): methodology, metrics, measured results, uncertainty
* [Decisions](docs/DECISIONS.md): trade-offs and alternatives
* [Demo script](docs/DEMO.md) and [interview notes](docs/INTERVIEW.md)
* [Limitations](docs/LIMITATIONS.md)

Local-only software. The default auth mode (`AGENTTRACE_AUTH_MODE=local`) accepts loopback clients only; `token` mode adds scoped API keys but there is no user management. Do not expose it to a network.
