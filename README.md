# AgentTrace

**Run agents. Understand their behaviour. Diagnose failures. Measure improvements.**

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
../.venv/bin/pytest -m "not ollama"   # 106 tests: unit + PostgreSQL integration + ML (scripted LLM where noted)
../.venv/bin/pytest -m ollama         # real model-backed tests (needs Ollama)
../.venv/bin/ruff check app tests ../examples && ../.venv/bin/mypy
cd ../frontend
npm test                              # Vitest unit/component tests
npm run typecheck && npm run lint
npx playwright test                   # browser tests against the running stack
```

| Category | What it proves | Count |
|---|---|---|
| Unit | tracer semantics, redaction, IR metrics vs hand calculation, BM25 formula, RRF, correctness, stats, tool guards, provider error classification, citation canonicalisation, diagnosis rules | 65 |
| DB integration (scripted LLM) | persistence idempotency, full agent graph and tools, all 8 faults, queue/lease recovery, eval runs, experiments, resume, circuit breaker, diagnosis rules and LLM-output validation, case repair, API contracts | 37 |
| ML | all four retrieval strategies with real models | 4 |
| Real provider (Ollama) | real agent run with token accounting; real provider timeout | 2 |
| Frontend unit | formatting, span tree, answer panel never shows invalid citations as verified | 7 |
| Browser (Playwright) | navigation, run explorer → trace → span, synthetic failure → diagnosis, experiment view | 5 |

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
scripts/            bootstrap · run_backend · run_frontend · seed_demo · smoke_test
```

## Documentation
* [Architecture](docs/ARCHITECTURE.md): components, tracing model, data model, recovery
* [API](docs/API.md)
* [Evaluation](docs/EVALUATION.md): methodology, metrics, measured results, uncertainty
* [Decisions](docs/DECISIONS.md): trade-offs and alternatives
* [Demo script](docs/DEMO.md) and [interview notes](docs/INTERVIEW.md)
* [Limitations](docs/LIMITATIONS.md)

Local-only software: there is no authentication. Do not expose it to a network.
