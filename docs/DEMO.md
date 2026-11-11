# Interview demo (5–7 minutes)

## Before the interview (≈15 min, do once, one step at a time)
```bash
# 0. Free memory: close other heavy apps. Docker Desktop → Settings → Resources → Memory = 2 GB.
open -a Docker                                          # wait until `docker info` works
OLLAMA_MAX_LOADED_MODELS=1 OLLAMA_NUM_PARALLEL=1 ollama serve &   # fresh Ollama process
cd ~/Developer/AgentTrace
docker compose up -d --wait postgres
./scripts/run_backend.sh &                              # API + worker on :8000
curl -s localhost:8000/api/ready | python3 -m json.tool # all checks ok, can_run_agents=true
.venv/bin/python scripts/smoke_test.py                  # ≈2 min, real end-to-end checks
cd frontend && npm run build && npm run start &         # production UI on :3000 (much lighter than dev)
```
Warm the model so the first live run is not a cold start: run one playground question.
**Do not** start a full-agent experiment shortly before or during the demo; it occupies the
LLM for ~30 minutes. Retrieval experiments are fine (seconds, no LLM).

Prepared data (already in the DB, all from real runs): successful traces, synthetic-fault
traces with diagnoses, retrieval experiments on both datasets, and the full-agent experiment.

## Opening (30 s), Overview page
"AgentTrace closes the loop for agent engineering: run an agent, see exactly what it did,
score it on a frozen dataset, find out why it failed, and prove whether a change helped.
Every number here is computed from traces in Postgres. Nothing is mocked."

## Demo 1: successful execution (≈2 min), Playground
1. Question: *"Why did the Gullhaven battery fail to restart the grid during the January 2025 blackout?"*,
   strategy **Hybrid + rerank**, Run.
2. While it runs: the node checklist is driven by spans written to the DB *as they happen*
   (plan → search → inspect → synthesize → verify).
3. The answer appears with **Citations verified**. Explain that the verifier is deterministic: the passage
   exists, it was retrieved in this run, and the claim has lexical support with matching numbers.
4. **Open trace**:
   * The span tree: agent → LangGraph node → LLM / tool → retrieval stages (BM25, dense, RRF, cross-encoder).
   * Click `llm.synthesize_answer` to show real token counts. Cost is shown as "not estimated (local model)".
   * Point at "Where the time went": the LLM dominates and retrieval is about 100 ms.
5. **Evaluate run**: it matches dataset case `multi-03` and shows the correctness label and NDCG.

## Demo 2: failure diagnosis (≈2 min)
1. Playground: same question, **Failure injection → Tool timeout**, Run. It fails in ~10 s with a
   red "Tool timeout" banner. The trace is labelled *Synthetic*.
2. **Diagnose failure**. The result appears in about a second:
   * Method **Deterministic**, rule R05, and **no LLM call**: "a recorded timeout is a fact, so no model is needed."
   * *Observed in the trace* vs *Root-cause hypothesis*: facts and interpretation are visually separate.
   * Evidence timeline: earliest error `tool.search_documents` → node → agent (propagation chain).
     Click a span chip to jump to the exact span in the trace.
   * The reference comparison with a successful run shows the node path stopped after `search`.
   * "Not validated" note: recommendations are never claimed as verified.
3. Optional: Diagnoses list → open
   * the **multi-09** diagnosis: a deterministic synthesis-omission finding, plus model-inferred hypotheses,
     one of them marked *contradicted by recorded evidence*;
   * the **stale index / retrieval miss** diagnosis, driven by evaluation metrics (recall@10 = 0).

## Demo 3: ML experiment (≈2 min), Experiments
1. Open **BM25 vs hybrid + rerank** on `kestrel-qa` (lexically matched questions):
   NDCG@5 0.835 → 0.877, but the **95% CI includes 0**, so the verdict is *No significant difference*.
   "On questions that reuse document vocabulary, BM25 is already strong."
2. Open the same comparison on **kestrel-qa-paraphrase** (same facts, reworded):
   BM25 collapses (NDCG@5 0.392) and hybrid+rerank recovers (0.686): Δ +0.294, 95% CI [+0.171, +0.433],
   15 improved / 1 regressed, so the verdict is **candidate better**. Show a case pair and click through to both traces.
3. Latency trade-off row: retrieval goes from ~1 ms to ~90 ms (the cross-encoder). Whether that's
   worth it depends on the query distribution, which is exactly what the experiment answers.
4. (If asked about end-to-end) open **Agent end-to-end: BM25 vs hybrid + rerank**: 46 paired cases,
   91.3% vs 87.0% task success, CI includes 0, so no significant difference. Open a regressed case and its
   diagnosis (R22: the evidence was in context and synthesis omitted it), and point out the repair log
   (14 cases re-measured after a host freeze, with provenance kept).
5. Optionally start a new retrieval experiment live from a preset: it finishes in seconds.

## Prepared questions to ask the agent
| Question | What it shows |
|---|---|
| Why did the Gullhaven battery fail to restart the grid during the January 2025 blackout? | multi-doc causal answer, verified citation |
| What is the energy capacity of the Gullhaven battery? (prompt v2) | contradiction: press release 30 MWh vs spec 24 MWh |
| What renewable share did Kestrel Island achieve in 2025? | **known failure, good to show**: the agent answers with the 2024 figure instead of abstaining; citations are "verified" (the claim *is* in the source) but the evaluator scores a *missed abstention*, which is why grounding and correctness are separate metrics |
| How big is the battery? | ambiguity (Halden Harbor distractor) |

## If something goes wrong live
* Ollama slow or crashed: the run fails with `provider_timeout` / `provider_error`. That's a perfect
  live diagnosis demo, and history stays available. Restart `ollama serve`.
* The UI can't reach the API: the sidebar shows "API unreachable". Restart `scripts/run_backend.sh`.

## v2 demos
The Autopilot demos (A: synthesis repair on multi-09, B: retrieval optimization on multi-05, C: human-controlled
promotion and rollback) are scripted in [AUTOPILOT_DEMO.md](AUTOPILOT_DEMO.md). Note that the active configuration
was promoted to v2 and rolled back to v1 during validation, so the Configurations page shows that history.
