# Limitations (honest record)

## Security / deployment
* **Three ways to run it, all on one machine:**
  * local development (loopback only; `local` or `token` auth);
  * a dedicated deployment for one design partner (OIDC sign-in, TLS, source-bound keys; `docs/deploy/dedicated.md`);
  * the invite-only pilot (the dedicated stack behind a tunnel, with source-scoped members; `docs/pilot/`).
* **Not multi-tenant SaaS.** One workspace per deployment. In the pilot, testers are separated by *source*
  (source-scoped members, deny-by-default routes), not by separate databases. An administrator sees every source.
* **Scoped members have a reduced workflow.** In this version they connect agents, manage their own keys, build
  datasets, suites and gates, score evaluations and read every improvement and release record of their sources.
  Proposals, experiments, loops, held-out validations and release proposals are created by an administrator for them
  (those routes are refused to scoped members until each is audited for per-source filtering;
  `docs/pilot/ARCHITECTURE.md` section 5).
* **Model features off by default in the pilot.** With no configured model, diagnosis, AI proposals and loops are
  refused (409 `model_features_disabled`); nothing is simulated in their place.
* **No high availability.** The pilot runs while its host machine is awake. Backups are taken by the operator and
  copied off the machine by hand.
* **Shared edge limits behind a tunnel.** Edge rate limits are per client address and local to the single edge
  process. Behind a tunnel every client shares one address, so they act as shared limits. Per-key ingestion quotas
  are enforced by the API.
* **Development defaults.** CORS allows localhost:3000 only, and the provider URL is restricted to local hosts.
* **Redaction is pattern-based** (API keys, bearer tokens, passwords, database URLs). It is not a DLP system, so
  pilot users are asked not to send sensitive data (`docs/pilot/PILOT_TERMS.md`).

## Tracing
* OpenTelemetry *concepts* only. No OTLP export or ingest, and not collector-compatible.
* Spans are written synchronously, one short transaction each (~30–60 per run). That's fine locally;
  at scale writes should be batched.
* Abandoned tool threads: a tool that times out is abandoned, not killed (Python threads can't be
  killed). Tools are local and read-only, so the risk is bounded.

## Agent and models
* The corpus is small (18 documents, 75 passages) and synthetic. Absolute scores do not transfer
  to real corpora; *relative* comparisons on the same frozen data are the point.
* Local 7B model (qwen2.5:7b-instruct): ~20–30 s per run. Model-reported "uncertainty" is not
  calibrated.
* Token counts come from Ollama (`prompt_eval_count`/`eval_count`); they can be missing, and are then
  stored as unknown. **No cost is estimated for local models.**

## Evaluation
* Correctness is deterministic phrase matching. It can mark a correct answer wrong if phrased
  unusually (for example, "two hours" without "47 days"), and it cannot judge reasoning quality.
* The grounding check is lexical (term overlap plus exact numbers). It detects fabricated or
  never-retrieved citations reliably, but it is **not semantic entailment**.
* Relevance judgements were written by the author of the corpus (one annotator, no
  inter-annotator agreement).
* With 24–46 cases, many differences are not statistically significant; the UI says so.
* **The repository's held-out sets are public** (since 2026-12-03), so they are no longer secret: anyone, including
  future models trained on public code, can see them. Results recorded on them before that date are unchanged and
  stay valid as records; new held-out claims need a new, private dataset version kept outside the repository. Public
  sets: `examples/real_agents/holdout/rag_holdout_v1.jsonl` (16 cases),
  `examples/react_benchmark/cases/react_grounding_holdout.jsonl` (12),
  `examples/react_benchmark/policy_v1/cases/react_policy_holdout.jsonl` (12), the holdout scenarios in
  `examples/refund_agent/scenarios.py` (9) and the Kestrel datasets in `evals/datasets/`, whose
  Autopilot holdout split is computed deterministically (`backend/app/autopilot/partitions.py`), so it is public too.

## Agent behaviour observed in evaluations
* **Missed abstention:** asked for 2025 figures that do not exist, the agent answers with 2024 figures.
  Lexical grounding marks the citation "verified" (the claim is in the source); the evaluator scores it as
  a missed abstention.
* **Synthesis omissions** on multi-part questions (conflict-03, multi-09): the evidence was in context but a
  required fact was left out.
* **Citation format:** the model sometimes copies the `[id]` display format. v1.1.0 canonicalises it (and
  flags it); the prompt does not yet state the required format.

## Diagnosis
* The contradiction check works per *category* against recorded metrics. A model hypothesis that is wrong
  but filed under a consistent category is only down-weighted (0.3 if it cites no real span), not rejected.
  Example: for multi-09 the model speculated that low context utilisation meant poor integration.
* Rules cover the documented taxonomy. Novel failures fall to the LLM path, whose hypotheses are
  validated for references but not for truth. They are labelled "model-inferred" and capped at
  0.8 confidence.
* Recommendations are never auto-validated; the UI states this on every diagnosis.

## Reliability
* In development the worker can run in the API process; deployments run it as its own container (M1 PR 2). If a
  worker stops, its in-flight jobs are recovered as `interrupted` after the lease (60 s) expires. Executions are not retried automatically, because LLM
  calls are not idempotent. Eval runs and experiments can be resumed.
* Cancellation exists for V3 optimizations and Autopilot jobs (`POST /api/v3/optimizations/{id}/cancel`), improvement loops and experiments; V1 executions cannot be cancelled.
* **Resource limits (observed):** on a 16 GB Mac, running Ollama (7B, ~5.3 GB), Docker Desktop
  (defaults to half of RAM), the backend's torch models, the Next.js dev server and Playwright
  together exhausted memory and froze the machine. Mitigations: run heavy tasks one at a time, cap
  Docker Desktop memory (2 GB is plenty for PostgreSQL), use `OLLAMA_MAX_LOADED_MODELS=1`, and use
  the production frontend build for browser tests.
* After that memory exhaustion, the long-running Ollama process crashed repeatedly
  (`GGML_ASSERT … rsets`) until it was restarted. The circuit breaker (DECISIONS D12) exists because of this.

## Not implemented
* A pricing table for hosted models, OTLP, an LLM-as-judge (deliberately), and horizontal scaling. (Authentication,
  cancellation and CI have since been added; see `docs/deploy/dedicated.md` and `.github/workflows/`.)

## v2: Autopilot
* Only the research agent is optimizable (declared search space and replay contract). SDK-instrumented agents are
  observable only.
* The search space is a small set of discrete parameters plus registered instruction blocks. Query planning,
  arbitrary prompts and model choice outside the declared list are not searched (see multi-05).
* Real optimization evidence is small: a 30/16 partition, rungs of 3 and 6 cases, a 6-case held-out check, one run per case.
  Ceiling effects mean regression checks often show non-inferiority only. With tiny rungs, ties are broken by noisy
  latency.
* Stage-replay latency benefits from provider prompt-prefix caching; do not read it as speed-up.
* Held-out reuse is counted and warned about, but not prevented.
* Checkpoints exist only for runs on agent ≥ 1.2.0; older traces support full replay only. A full replay of a pre-v2
  playground trace needs an explicit `acknowledge_unverified_corpus`, because its corpus version was not recorded.
* Approvals and rollbacks are local actions by a self-declared actor; there is no authentication or real change
  management. There is no override flow for promoting non-RECOMMEND jobs.
* Autopilot jobs run on the single batch lane; a long job delays evaluation runs and experiments.
* A tool thread that times out keeps running until it finishes; its late spans are now dropped (counted
  in `late_span_count`) instead of being written into the finished trace.
