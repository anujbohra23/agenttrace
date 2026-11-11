# Limitations (honest record)

## Security / deployment
* **Local-only. No authentication or authorisation**; anyone who can reach :8000 can start runs.
  There is no multi-tenancy.
* CORS allows localhost:3000 only, and the provider URL is restricted to localhost hosts.
* Redaction is pattern-based (API keys, bearer tokens, passwords, DB URLs). It is not a DLP system.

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
* The worker runs in the API process. If the API stops, in-flight jobs are recovered as
  `interrupted` after the lease (60 s) expires. Executions are not retried automatically, because LLM
  calls are not idempotent. Eval runs and experiments can be resumed.
* No cancellation endpoint yet.
* **Resource limits (observed):** on a 16 GB Mac, running Ollama (7B, ~5.3 GB), Docker Desktop
  (defaults to half of RAM), the backend's torch models, the Next.js dev server and Playwright
  together exhausted memory and froze the machine. Mitigations: run heavy tasks one at a time, cap
  Docker Desktop memory (2 GB is plenty for PostgreSQL), use `OLLAMA_MAX_LOADED_MODELS=1`, and use
  the production frontend build for browser tests.
* After that memory exhaustion, the long-running Ollama process crashed repeatedly
  (`GGML_ASSERT … rsets`) until it was restarted. The circuit breaker (DECISIONS D12) exists because of this.

## Not implemented
* Cancellation, a pricing table for hosted models, OTLP, an LLM-as-judge (deliberately), auth,
  horizontal scaling, and a CI pipeline.
