# Autopilot — evaluation methodology and observed results

All results below are from real runs of qwen2.5:7b-instruct on an Apple M4 / 16 GB, stored in PostgreSQL
(`autopilot_jobs`, `autopilot_case_results`, `replays`). Nothing here is simulated; the mocked-LLM tests
in `backend/tests/test_autopilot_flow.py` verify orchestration only.

## Datasets and partitions
* Optimization runs use the frozen `kestrel-qa` v1.0.0 dataset (46 cases).
* Partition `default-v1` (seed 2026, stratified by primary tag, 30% held-out): **30 optimization / 16
  held-out cases**, partition hash `5f53fb796eb7…`, frozen on first use. The dataset hash is checked on every
  use.
* The target case is excluded from the regression and held-out sets.
* Held-out questions are never sent to the optimizer's LLM (a test checks the prompt), and per-case held-out
  results are hidden in the API until the job ends. `holdout_uses` counts reuse; after the first use the UI warns
  that the set is a validation set, no longer an untouched test set. Current count: 1.

## Search strategy and budget
* Candidates come from deterministic, evidence-linked templates plus optional LLM proposals, validated against
  the declared search space and the recorded evidence.
* Target replay comes first. Under the `balanced` policy, candidates that do not fix the target are eliminated.
* **Successive halving** over nested, seeded subsets of optimization cases (rungs `[3, 6]` here). After each rung:
  * hard-eliminate candidates with regressions above the policy limit (0);
  * rank by fewest regressions → mean paired Δ → citation validity → median latency;
  * keep ⌈n/2⌉.
* **Held-out validation**: finalist vs baseline on 6 held-out cases.
* Synthesis-only candidates are **stage-replayed** from the baseline's checkpoint for the same case (one LLM call,
  identical evidence). Others run in full. Latency and tokens use the synthesis-stage basis when all
  candidates are synthesis-only.
* Paired statistics reuse the v1 machinery: bootstrap 95% CI and an exact sign test. Pairs where either side
  did not complete are inconclusive.

## Observed results (real model)

| Job | Target | Change types | Outcome | Executions | LLM calls | Tokens | Time |
|---|---|---|---|---|---|---|---|
| `1d9d7e41` | multi-09 (synthesis omission) | prompt | **REJECT**: no candidate fixed the target | 4 | 6 | 4,830 | 55 s |
| `def35b18` | multi-09 | prompt | **RECOMMEND** `enumerate_specifics` | 37 | 77 | 60,265 | 15.8 min |
| `1df077da` | multi-05 (retrieval miss) | retrieval, context | **REJECT**: no candidate fixed the target | 5 | 15 | 11,438 | 3.1 min |
| `27246c5c` | multi-05 | retrieval, context (revised candidates) | **REJECT** | 5 | 15 | 12,221 | 3.0 min |

### multi-09: synthesis repair
* Failure: "How are responsibilities divided between Island Grid Services and KIEC?" Retrieval was perfect
  (MRR@5 = 1.0), but the answer said "day-to-day operation" instead of switching, frequency regulation and outage
  response (R22 synthesis omission). The failure **reproduced** on the current code.
* **Job 1 (REJECT).** `complete_all_parts`, `+prefer_authoritative` and `+citation_format` all still produced
  "day-to-day operation". The model *did* answer every part, just vaguely, so a completeness instruction was the
  wrong lever. This job also exposed a real bug: the LLM-proposal schema had an untyped `value` field that Ollama
  rejects ("invalid JSON schema in format"). It was fixed (`value_json`) and a regression test now checks that
  every LLM output schema is fully typed.
* **Job 2 (RECOMMEND).** It added an evidence-driven `enumerate_specifics` block ("name each listed item instead
  of summarising").
  * **Target:** all three candidates fixed `multi-09` in counterfactual replays (C1 `enumerate_specifics`,
    C2 LLM-proposed `prompt_variant=v2`, C3 `complete_all_parts + enumerate_specifics`).
  * **Rung 1 (3 cases):** all candidates had 100% success, 0 regressions and 100% citation validity. **C3 was
    eliminated by the latency tie-breaker alone.**
  * **Rung 2 (6 cases):** C2 regressed `conflict-02` (100% → 83%) and was eliminated by the hard regression gate.
    That is a real regression caught by the search. C1 had 0 regressions.
  * **Held-out (6 cases):** baseline 6/6, C1 6/6, no regressions.
  * **Policy `balanced`:** all gates passed, so RECOMMEND. Under `strict` the same evidence would be INCONCLUSIVE (the CI of the
    mean paired delta is [0, 0]).
* **What the evidence does and does not show**
  * It shows the target fixed, no regressions on 6 optimization + 6 held-out cases, and a regression caught
    in an alternative.
  * It does **not** show general improvement: the baseline already passed every regression and held-out case
    (a ceiling effect), so these checks establish non-inferiority only.
  * The −28.6% synthesis-stage latency is **not a speed-up**. Candidate stage replays run right after the baseline
    on identical evidence, so Ollama reuses the cached prompt prefix. The recommendation shows both caveats.
* **Promotion (Demo C, real):** approved in the UI → v2 active. A fresh real run with no config overrides used v2
  (`config_version_id` = v2), named the specific duties and was scored **correct** on `multi-09`. Rolled back to
  v1 in the UI; the audit log shows registered → promoted → rolled_back, and the v2 run keeps its snapshot.

### multi-05: retrieval miss
* Failure: "How did wind and solar generation on the island compare in 2024?" Under hybrid+rerank, the agent's
  merged candidates had recall@10 = 0 and the answer was incorrect. Retrieval-only analysis of the *original question*
  ranks both relevant passages at 7–8, but the planner's queries ("2024 wind generation Kestrel Island") pull
  annual-report passages instead.
* **Job 3 (REJECT).** `top_k=10` and `candidate_k=50` (both LLM-proposed), hybrid and dense: none fixed it. This exposed
  two flaws, both fixed with tests:
  * BM25 was never proposed.
  * `top_k` alone cannot change the model's context while `max_passages` caps it.

  It also exposed a consistency bug: a probe-mode job could have measured non-ranking candidates with full runs
  against a probe-mode baseline. Now the mode is chosen after the candidates are known, and every arm is measured
  the same way.
* **Job 4 (REJECT).**

  | Candidate | recall@10 | NDCG@5 | Outcome |
  |---|---|---|---|
  | Baseline | 0 | 0 | incorrect |
  | Widen context (`top_k` 10, `max_passages` 10) | 0.5 | 0.39 | wind passage reached the model; still **incorrect** (missing 21.4 and 6.3; misattributed 71%) |
  | BM25 | 0.5 | 0.26 | false abstention |
  | Hybrid | 0 | 0 | false abstention |
  | Dense | 0 | 0 | incorrect |

  **Conclusion:** the remaining cause is query planning, which is outside the declared search space. The honest
  outcome is REJECT, with partial retrieval improvement recorded.

## Limitations
* Small synthetic benchmark; the stated caveats apply to every result. Each case was executed once, so LLM
  variance is unmeasured (temperature 0 and a fixed seed reduce, but do not remove, variation).
* With tiny rungs, candidates are often tied on quality, and the noisy latency tie-breaker then decides
  eliminations (C3 above). Larger rungs or repeated runs would be needed to separate close candidates.
* Optimization-set statistics are selection-biased. Held-out results are an estimate, and the partition has
  now been used once.
* Prompt changes can overfit benchmark phrasing. The instruction blocks are generic (no benchmark content),
  but they were added after observing failures in this benchmark.
* Stage-scoped replays reuse evidence by design. They measure synthesis changes, not end-to-end effects.
* Query planning, model choice beyond the declared list, and arbitrary prompt text are not in the search space.
