# Autopilot demo (5–7 minutes)

Setup is the same as `DEMO.md`: Docker capped at 2 GB, a fresh `ollama serve` with
`OLLAMA_MAX_LOADED_MODELS=1`, `scripts/run_backend.sh`, and the production UI (`npm run build && npm run start`).
Everything shown is persisted from real runs on qwen2.5:7b-instruct. Live steps are marked ⏱.

**Optional prep (≈16 min, the day before):** to approve a recommendation *live*, start a fresh Autopilot
job on the `multi-09` failure so it is waiting for review. Otherwise show the already-approved job's
history (Demo C below) and do the rollback and re-activation live.

## Opening (30 s)
"v1 tells you *what* happened and *why* a run failed. Autopilot closes the loop: it proposes a bounded
configuration change, tests it with real counterfactual runs, checks it doesn't break other questions
and held-out cases, and only *recommends*. A human approves, and every version can be rolled back."

## Demo A: autonomous synthesis repair on `multi-09` (≈3 min)
1. **Run explorer** → the failed `multi-09` run ("How are responsibilities divided between Island Grid
   Services and KIEC?"). Show that retrieval worked (MRR@5 = 1.0), but the answer says "day-to-day
   operation" and omits switching, frequency regulation and outage response.
2. **Replay & improve** panel → **Reconstruct**: a read-only rebuild of the run with no model calls. It honestly
   lists what this pre-v2 trace lacks (no checkpoint, so full replay only).
3. **Autopilot** → open the first `multi-09` job (REJECT). "The first attempt failed honestly: a generic
   'answer every part' instruction didn't help, because the model *did* answer both parts, just vaguely."
4. Open the second `multi-09` job (RECOMMEND), and walk through it:
   * **Failure analysis**: R22 synthesis omission, failure reproduced on current code.
   * **Hypotheses**: rule-derived `enumerate_specifics`; a model-proposed `prompt_variant = v2`; one model
     proposal rejected because the recorded evidence contradicts it.
   * **Candidates**: all three fixed the target in counterfactual replays. Synthesis-only candidates were
     **stage-replayed** from a checkpoint, so every candidate saw identical evidence.
   * **Regression search**: `prompt_variant = v2` broke `conflict-02` and was eliminated by the hard regression
     gate. Successive halving kept the cheaper single-instruction candidate.
   * **Held-out**: 6 unseen cases, no regressions.
   * **Recommendation**: gates all pass, *but* read the caveats aloud. The baseline already passed the regression and
     held-out cases, so this is evidence of **no regressions**, not of general improvement. The lower latency
     is a provider prefix-cache artefact, not a speed-up.
   * Click a candidate's **compare** link: original vs counterfactual answer, citations, provenance
     (reused: plan/search/inspect; executed: synthesize/verify).

## Demo B: retrieval optimization on `multi-05` (≈1.5 min)
1. Open the `multi-05` jobs. It's a real retrieval miss: under hybrid+rerank the relevant passages ranked 7–8 and
   never reached the model.
2. First job: REJECT. No single retrieval change fixed it. That exposed a gap: BM25 was never tried, and `top_k`
   alone can't change the model's context while `max_passages` caps it.
3. Second job: show the candidates (BM25, dense, hybrid, widen context), each with its downstream answer, and the
   outcome recorded there (see AUTOPILOT_EVALUATION.md for the measured result). Point out that the evaluation
   mode switches to full agent runs whenever any candidate changes more than ranking, so all arms are measured
   the same way.

## Demo C: human-controlled promotion (≈1.5 min) ⏱
1. **Configurations**: v1 baseline; v2 created by Autopilot (`enumerate_specifics`) with a link to its evidence
   job, and the audit log (registered → promoted → rolled back).
2. ⏱ Re-activate v2 (**Restore v2**, which is allowed because v2 was previously approved). Open the **Playground**:
   "Using the active configuration v2 (synthesis instructions: enumerate_specifics)". Run the `multi-09` question
   and show the trace's `config_version_id` and the specific duties in the answer.
3. ⏱ **Roll back to v1**. Past runs keep their configuration snapshots; only future runs change.
4. If a fresh job is waiting for review, approve it live instead: the stale-revision guard means two concurrent
   promotions cannot overwrite each other.

## SDK (30 s, optional)
`PYTHONPATH=sdk:examples .venv/bin/python -m support_agent.run` → Run explorer, *All agents* →
`support_agent` traces: nodes, a routing function, a failing tool, and the redacted email.

## Talking points
* Autopilot never writes free-form prompts: it combines **registered, hashed instruction blocks**.
* Every number links to a trace. Negative outcomes (REJECT, INCONCLUSIVE) are first-class.
* Stage-scoped replay is only allowed across a declared, hash-checked boundary.
* Held-out details stay hidden until the end, and repeated use of the held-out set is counted.
