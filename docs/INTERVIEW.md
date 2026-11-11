# Interview preparation: explaining AgentTrace

**1. Why it exists.** Agents fail in opaque ways: wrong retrieval, a bad tool call, a timeout, an
unsupported answer. Logs don't tell you *why*, and "it feels better" isn't evidence. AgentTrace
links four things: observability (what happened), evaluation (how well), diagnosis (why it
failed) and experimentation (did a change help). All of it is backed by persisted traces.

**2. Architecture in one breath.** A FastAPI service validates requests and enqueues durable jobs in
Postgres. An in-process worker claims them with SKIP LOCKED and runs LangGraph agents, which are
instrumented by a tracer that persists every span. Evaluation, experiments and diagnosis are all
built on those traces, and the Next.js UI reads the same API. (See ARCHITECTURE.md diagram.)

**3. LangGraph usage.** Two graphs:
* The research agent: plan → search → inspect ⇄ followup → synthesize → verify, with a conditional
  edge for follow-up searches.
* The Failure Investigator: evidence → rules → reference → (hypothesize → validate) → compose,
  with a conditional edge that skips the LLM.

The run context travels in `config["configurable"]`, so a compiled graph is shared across concurrent runs.

**4. How instrumentation works.** Wrappers, not scattered logging:
* `traced_node` for graph nodes;
* `call_structured` for LLM calls (span, budget, schema validation and retry);
* `ToolRegistry.call` for tools (span, budget, args/output validation, timeout, loop guard);
* the retrieval engine for per-stage spans.

A ContextVar tracks the current span.

**5. Span relationships.** One root `agent` span → `node` spans → `llm`/`tool`/`validation`
spans → `retrieval`/`rerank` stage spans inside the search tool. Tool code runs in a thread pool
with `copy_context()` so parenting survives the thread hop. Errors propagate up the chain; the
earliest *leaf* error is the origin.

**6. Retrieval and reranking.**
* BM25 is lexical (exact terms, IDF-weighted, length-normalised).
* Dense uses MiniLM embeddings and cosine similarity, so it catches paraphrases.
* RRF fuses ranks rather than scores, which avoids calibrating incompatible score scales.
* A cross-encoder rescoring the fused top-20 reads query and passage *jointly*. It is the most
  accurate stage and the slowest (~90 ms here vs ~1 ms for BM25).

**7. Metric definitions.** See EVALUATION.md. Recall@K counts relevant items found; Precision@K
divides by K; MRR uses the reciprocal rank of the first relevant hit; NDCG uses graded gain 2^g−1
with log2 discount, normalised by the ideal ordering. Each is checked against hand calculations
in the tests.

**8. Fair experiments.**
* The same frozen, content-hashed dataset for both arms, and the same relevance judgements.
* Only the named config differs (identical configs are rejected).
* Comparison is per case and paired; failed executions make a pair *inconclusive*, never a tie.
* A bootstrap 95% CI and an exact sign test decide the verdict.

**9. Deterministic vs LLM diagnosis.**
* Rules fire on recorded facts (error categories, HTTP status, budget, invalid citation, recall@10 = 0)
  with ~0.95 confidence and no model call.
* The LLM is used only when no strong rule applies (e.g. a wrong answer with good retrieval). Its
  span references are validated, confidence is capped at 0.8, and the output is labelled "model-inferred".
* The investigator cannot write (READ ONLY transactions) and never sees fault labels.

**10. Failure recovery.**
* Idempotency keys handle retries; DB-held state handles refreshes.
* Leases plus a heartbeat detect dead workers. The execution is marked `interrupted` and the partial trace is kept.
* Eval runs and experiments resume, keeping scored cases and re-running infrastructure failures.
* A circuit breaker stops batch runs when the provider is down.

All of this happened for real during development (DOCS: LIMITATIONS, DECISIONS D12).

**11. Persistence.** PostgreSQL with Alembic migrations and SQLAlchemy 2. Spans are written on start
and on end in short transactions with idempotent upserts; aggregates are recomputed in SQL.
JSONB holds config, attributes and aggregates. Unique constraints enforce idempotency and dataset freezing.

**12. Latency and cost.** Latency comes from monotonic `perf_counter` durations per span.
p50/p95 use linear interpolation; retrieval and LLM time are separated by span kind. Tokens are
provider-reported; missing counts mean *unknown*, never 0. Cost is `NULL` because there is no
pricing metadata for local models, so a fake number is never shown.

**13. Scaling.** Separate worker processes (the queue already supports it), batched span writes,
time-partitioned spans or a columnar store, a model server with real concurrency, an OTLP
exporter, and auth/multi-tenancy.

**14. Limitations.** See LIMITATIONS.md: local-only with no auth, a small synthetic corpus,
lexical rather than semantic grounding, phrase-matching correctness, a single annotator, and small-n
statistics.

**15. Trade-offs worth defending.** Own tracer vs SDK (D1). Postgres queue vs Celery (D4).
Deterministic evaluation vs an LLM judge (D8). Rules-first diagnosis (D10). Relaxing provider schemas
after a real runner crash (D3). Two evaluation modes, trading speed against end-to-end fidelity (D7).

## v2: Autopilot talking points
**What it is.** A bounded LangGraph optimizer that turns a recorded failure into tested, policy-gated configuration
proposals, with a human approving promotion and rollback always available. It is *Observe → Diagnose → Improve →
Verify → Approve*, not prompt rewriting.

**Why it's credible.**
* It honours deterministic evidence: it won't propose retrieval fixes when R22 shows the evidence was already in
  context, and LLM proposals that contradict the records are rejected.
* Every number links to a real trace.
* Negative outcomes are first-class: two REJECTs on real runs, each of which exposed a real gap that was then fixed
  with tests.

**Replay design.** Reconstruction is read-only. A full replay is a new execution. A stage replay restores a
checkpoint and re-runs only synthesis, behind an upstream-config hash. It never reuses a model response after a
prompt change, and never reuses retrieval after a retrieval change.

**Search.** Successive halving over nested seeded rungs, hard regression gates, a lexicographic ranking rule, then a
held-out check. Budgets cover executions, LLM calls, tokens and wall clock, with concurrency fixed at 1 locally.

**Statistics honesty.**
* Optimization-set CIs are selection-biased.
* Held-out results are only an estimate, and the partition's reuse is counted.
* The multi-09 RECOMMEND shows *no regressions*, not general improvement (ceiling effect).
* The latency drop is a prompt-cache artefact.

**Governance.** Immutable versions, an optimistic-concurrency active pointer, an audit log, and approval only when the
job's baseline equals the active config.

**What I'd do next.**
* Repeated runs per case for variance estimates, and larger rungs.
* Query-planning parameters in the search space.
* Authenticated approvals.
* Replay contracts for external agents.
