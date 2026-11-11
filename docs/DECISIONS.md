# Architectural decisions

Each entry: decision · alternatives considered · why · cost of the choice.

### D1. Own tracer instead of an observability SDK
* **Alternatives:** OpenTelemetry SDK + collector, LangSmith/Langfuse, LangChain callbacks.
* **Why:** I needed exact control over span semantics: persisting on start, immutable completion,
  unknown vs zero tokens, a taxonomy category on every error, redaction. I also wanted traces
  queryable in the same Postgres as evaluations, with no external service in a live demo.
  It's about 250 lines, and it borrows OTel's id widths and parent/child model.
* **Cost:** no OTLP interoperability, which is documented as a limitation. An OTLP exporter can sit behind `TraceSink`.

### D2. Direct HTTPX calls to Ollama instead of LangChain chat models
* **Why:** explicit timeouts, typed error classification (timeout / connect / 429 / 5xx),
  provider-reported token counts, and JSON-schema constrained output. LangGraph orchestrates;
  it does not need to own the model client.
* **Cost:** one provider today. `LLMProvider` is a Protocol, so adding a hosted API is a single class.

### D3. Relaxed JSON schema sent to the provider, strict validation locally
* **Finding:** Ollama's JSON-schema→grammar conversion crashed the llama.cpp runner (SIGSEGV)
  on `maxLength: 3000` (`char{0,3000}`). This was found in the first real end-to-end run.
* **Decision:** strip `maxLength/minLength/pattern/maxItems/minItems/format` from the schema
  sent to the provider. Pydantic still enforces them in a `validation` span, with one bounded retry
  that feeds back the validation error.

### D4. PostgreSQL job queue with an in-process worker
* **Alternatives:** Celery/RQ + Redis, FastAPI BackgroundTasks, asyncio tasks.
* **Why:** no extra infrastructure. Job state is durable and transactional with the domain rows.
  `FOR UPDATE SKIP LOCKED` gives exclusive claims, and leases plus a heartbeat give crash recovery.
  BackgroundTasks would lose work on restart.
* **Cost:** a single-process worker in the local deployment, with two lanes (interactive / batch) so
  a 40-minute evaluation never blocks a playground run. Scale-out = run more worker processes.

### D5. Sync SQLAlchemy and sync endpoints
* **Why:** agent work is long, CPU/IO-mixed and runs in worker threads anyway. Sync code is simpler
  to reason about and test. FastAPI runs sync endpoints in a threadpool.
* **Cost:** fewer concurrent API requests than async; irrelevant at local scale.

### D6. Hand-written BM25, library models for dense and reranking
* **Why:** BM25 is ~40 lines and directly testable against the formula (unit tests check exact
  scores). Embeddings and cross-encoders are where libraries add real value. MiniLM models
  (~90 MB each) were chosen for a 16 GB laptop.

### D7. Two evaluation modes
* **retrieval** (`retrieval_probe` agent, no LLM): seconds per dataset, deterministic, ideal for
  IR experiments and live demos.
* **agent** (full research agent): measures end-to-end task success, grounding and latency, but
  takes ~20–30 s per case on a local 7B model.
* Both create real traced executions, so every metric links to a trace.

### D8. Deterministic evaluation first; no LLM judge
* **Why:** reproducibility and honesty. Correctness uses acceptance phrase groups over a
  normalised answer. Grounding uses existence, retrieved-in-run and lexical support. An LLM judge
  would add uncalibrated noise and cost.
* **Cost:** false negatives for unusual phrasings (see LIMITATIONS). Disagreements are visible
  per case (missing acceptance groups are stored).

### D9. Paired comparison with bootstrap CI and sign test
* **Why:** small datasets (24–46 cases) make raw mean deltas misleading. Pairing removes
  per-question difficulty. The CI decides the verdict; "no significant difference" is
  reported as such. Pairs where either side failed to execute are *inconclusive* and excluded.

### D10. Rules before LLM in diagnosis
* **Why:** a recorded timeout or HTTP 429 is a fact, and an LLM adds cost and the chance of a wrong
  explanation. The LLM is reserved for ambiguous outcomes (wrong answer, no recorded error),
  and its output is validated against the trace: span IDs must exist, the category must be in the
  taxonomy, and confidence is capped at 0.8.
* **Read-only enforcement:** evidence tools use `SET TRANSACTION READ ONLY`, a database-level
  guarantee rather than a convention.
* **No label leakage:** the synthetic-fault label and fault config are withheld from the
  investigator (a regression test asserts this).

### D11. Synthetic faults perturb real mechanisms
* Instead of writing fake error records, each fault triggers a real code path:
  * a real sleep past a real tool timeout;
  * a payload that fails real output validation;
  * a real 0.05 s HTTP timeout;
  * an HTTP 429 from a local stub transport, handled by the real provider code;
  * a real budget that is too small;
  * a stale index;
  * a fabricated citation caught by the real verifier.
* Traces carry `synthetic_fault` and the UI labels them.

### D12. Infrastructure failures are not measurements
* **Finding:** during development, a crashed Ollama runner made an evaluation burn 30 cases in
  seconds with `provider_error`.
* **Decision:** a circuit breaker stops an eval run after 3 consecutive provider/infrastructure
  failures. Resume deletes only infrastructure-failure results and re-runs those cases. Genuine
  agent failures are kept.

### D13. Frontend: client components polling a proxied API
* **Why:** everything shown is live, persisted data, and polling with backoff is robust and simple.
  The Next.js rewrite proxies `/api`, so there's no CORS and no hard-coded ports in the browser.
  A small hand-written component set (shadcn-style) keeps one coherent design system.

### D14. Audited measurement repairs instead of re-running whole experiments
* **Situation:** 14 baseline cases were measured while the host was thrashing (latency 50–167 s), and
  one candidate case hit an Ollama disconnect.
* **Decision:** `POST /experiments/{id}/repair` re-runs named cases with a required reason
  (`resource_contention` or `infrastructure_failure`; the latter is rejected for cases that completed).
  The previous execution, outcome and latency are recorded in `eval_runs.repairs`, the old traces are kept,
  and the comparison exposes the repair log.
* **Why:** it gives a fair measurement without a 45-minute full re-run, and without silently overwriting history.

### D15. Citation-ID canonicalisation without weakening grounding
* **Evidence:** 2 of 98 organic citations were rejected as "non-existent"; both were real, retrieved
  passage IDs wrapped in brackets copied from the prompt's `[passage_id]` display format.
* **Decision (agent v1.1.0):** strip exactly one enclosing bracket pair and surrounding whitespace, record the
  raw ID and set `format_issue`; existence, retrieved-in-run and lexical support still apply. Fabricated
  IDs, a second bracket pair or other variations still fail. The agent version was bumped and historical
  results were not re-scored.

### D16. Guarding the investigator against unsupported conclusions
* **R22 synthesis omission** (deterministic): if every directly relevant passage was in the
  synthesizer's context yet the answer misses required facts, the failure is in synthesis, not retrieval.
* **R13b malformed citation ID**: distinguishes a format error from a fabricated source.
* **Model-output checks:** span IDs mentioned anywhere in the model's text are validated (real ones are linked,
  unknown ones rejected), and hypotheses whose category contradicts recorded metrics (for example
  "incorrect ranking" with MRR@5 ≥ 0.5) are marked `contradicted_by`, given confidence ≤ 0.1 and ranked last.

## v2: Autopilot

### D17. Instruction blocks, not free-form prompt generation
Candidates combine **registered, hashed synthesis-instruction blocks** (`SYNTHESIS_INSTRUCTIONS`). The
alternative, letting an LLM rewrite the prompt, is unbounded, hard to review, hard to version and prone to
leaking benchmark phrasing. Cost: the optimizer can only find fixes the library can express. That's why
`enumerate_specifics` was added after the first multi-09 job failed: an evidence-driven extension of the library,
not an automatic rewrite.

### D18. Stage-scoped replay behind a hash-checked boundary
Replaying only synthesis from a checkpoint is ~3× cheaper and gives every candidate *identical* evidence, which
improves attribution. It is only valid if nothing upstream changed, so the checkpoint stores a hash of the
config fields that shape the pre-synthesis state, and replays changing them are refused. Checkpoints are
captured going forward; old traces honestly support full replay only.

### D19. Successive halving with hard regression gates
The budget is spent where it matters: cheap rungs eliminate clear losers, and hard gates make any regression
disqualifying (default 0). Alternatives such as full factorial evaluation or Bayesian optimisation are either too
expensive for local inference or overkill for 3–4 discrete candidates. Known weakness: tiny rungs produce ties
that a noisy tie-breaker resolves.

### D20. Separate partitions and hidden held-out details
Optimization cases guide selection; held-out cases only validate the finalist. Held-out questions never
reach the optimizer's LLM, per-case held-out results stay hidden until the job ends, and reuse is counted.

### D21. Explicit policy gates and four decisions
`RECOMMEND / REJECT / INCONCLUSIVE / NEEDS_MORE_EVIDENCE`, with each gate reported. No weighted score hides a
regression. An inconclusive result can never become a recommendation, and promotion of non-RECOMMEND jobs is
refused (there is no override flow).

### D22. Immutable versions + optimistic concurrency
Versions are insert-only. The active pointer is updated under a row lock with `expected_revision`, so concurrent
promotions fail loudly (409) instead of silently overwriting each other. Approval requires the job's
baseline to equal the active configuration, because a recommendation measured against another configuration does not
transfer.

### D23. SDK over HTTP ingestion, not an in-process dependency
External agents use the small `agenttrace-sdk` (httpx only) against the idempotent ingest API. Client-side
redaction, bounded batching, retries and an explicit delivery report mean the agent never breaks and delivery
is never silently assumed. Observability works for any agent; optimization needs a declared replay contract.
