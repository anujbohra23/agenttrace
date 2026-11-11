# Evaluation methodology and results

## Datasets (frozen, versioned)

| Dataset | Version | Cases | Purpose |
|---|---|---|---|
| `kestrel-qa` | 1.0.0 | 46 (41 with relevance judgements) | factual (19), multi-document (11), distractor (8), temporal (5), contradiction (4), ambiguous (2), unanswerable (5) |
| `kestrel-qa-paraphrase` | 1.0.0 | 24 (22 judged) | the same facts reworded to avoid document vocabulary ("storage unit" for "battery") |

* The corpus (`examples/research_agent/corpus`) is 18 original synthetic documents (75 passages) about a
  fictional island energy cooperative. It deliberately contains contradictions (press release
  30 MWh vs spec 24 MWh; preliminary 65% vs audited 62%), temporal updates (tariffs, reserve
  policy), lexical distractors (kestrel birds, Gullhaven ferry, Halden Harbor's 30 MWh battery)
  and gaps (unanswerable questions).
* Each case has: question, `answerable`, expected answer (human reference, never shown to the
  agent), `acceptance.must_include` phrase groups, graded passage relevance (2 = directly answers,
  1 = supporting), difficulty, tags and expected tools.
* **Freezing:** a dataset file is validated (every relevance id must exist in the corpus), hashed
  (SHA-256) and stored. Re-syncing different content under the same `(name, version)` is
  rejected, so experiments always compare runs on identical cases.
* **No leakage:** only `question` reaches the agent; a test checks that expected answers do not
  appear in questions.

## Metrics

### Retrieval (`evaluation/ir_metrics.py`), per case, over the ranked passage list
* Recall@K = |relevant ∩ top-K| / |relevant|
* Precision@K = |relevant ∩ top-K| / K (divided by K, so short lists are penalised)
* MRR@K = 1/rank of the first relevant passage within the top K, else 0
* NDCG@K = DCG@K / IDCG@K with gain 2^grade − 1 and discount log2(rank + 1)
* Hit@5 = a grade-2 passage appears in the top 5 (the "pass" criterion in retrieval mode)
* Doc-level Recall@5 projects passages to documents
* All are undefined (`None`) when a case has no judgements; such cases are excluded from means.

Duplicates in a ranking are ignored after their first occurrence. In agent mode the ranking is the
agent's merged candidate list across its queries.

### Task correctness (`evaluation/correctness.py`), deterministic
The answer is normalised: lower-cased, number words mapped to digits, `%`→percent, `€`→eur,
thousands separators removed. Then:

| Label | Rule |
|---|---|
| correct | every `must_include` group matched (OR within a group), no `must_not_include` hit |
| partial | some groups matched |
| incorrect | none matched, or a forbidden phrase present |
| false_abstention | the agent abstained on an answerable question |
| correct_abstention / missed_abstention | unanswerable question: abstained (flag or explicit phrase) or not |
| not_evaluable | the execution did not complete |

**Task success** = execution completed, the label is correct or correct_abstention, **and** grounding is not
`invalid_citations`. An answer citing non-existent or never-retrieved passages is never credited.

### Grounding
For each citation: the passage exists, it was retrieved in this run, and its lexical support passes
(≥ 50% of the claim's content terms appear in the passage and every number in the claim appears
in it). Run verdict: `verified | partially_supported | unsupported | invalid_citations | abstained`.
This is a deterministic plausibility check, **not semantic entailment**. No LLM judge is used.

### Tools, reliability, performance
* Tools: tool calls by name, failures, invalid arguments, repeated identical calls, budget exhaustion.
* Reliability: completion, timeout, provider-failure and invalid-output rates.
* Performance: end-to-end latency (mean, p50, p95 with linear interpolation); retrieval latency =
  sum of retrieval/rerank stage spans; LLM latency = sum of LLM spans; tokens as reported by the
  provider (unknown stays unknown); cost is not estimated (no pricing metadata for local models).

### Experiments (`experiments/compare.py`)
* Pairs are matched by `case_key`. If either side did not complete, the pair is **inconclusive** and
  excluded from all deltas.
* Retrieval mode: a case is improved/regressed when NDCG@5 moves by more than ±0.05, otherwise unchanged.
  Cases without judgements are `not_applicable`.
* Agent mode: improved/regressed when task success flips.
* Uncertainty: percentile bootstrap (2,000 resamples, fixed seed) of the mean per-case delta gives a 95% CI,
  plus an exact two-sided sign test on improved vs regressed. The verdict is "candidate/baseline better"
  only when the CI excludes 0; otherwise "no significant difference".

## Results (measured on this machine; Apple M4, 16 GB)

Raw per-run exports are in `evals/results/*.json` (written by the runner at the end of each run).

### Retrieval only: four strategies, two datasets

| Dataset | Strategy | Hit@5 | Recall@5 | Recall@10 | MRR@10 | NDCG@5 | NDCG@10 | Retrieval p50 | p95 |
|---|---|---|---|---|---|---|---|---|---|
| kestrel-qa (n=41) | BM25 | 0.927 | 0.859 | 0.939 | 0.875 | 0.835 | 0.856 | 2.1 ms | 4.2 ms |
| | Dense (MiniLM) | 0.878 | 0.825 | 0.904 | 0.807 | 0.750 | 0.783 | 6.6 ms | 12.3 ms |
| | Hybrid (RRF) | 0.951 | 0.876 | 0.959 | 0.904 | 0.839 | 0.867 | 8.3 ms | 8.9 ms |
| | Hybrid + rerank | 0.951 | 0.883 | 0.959 | **0.936** | **0.877** | **0.904** | 90.2 ms | 104.1 ms |
| paraphrase (n=22) | BM25 | 0.545 | 0.495 | 0.636 | 0.456 | 0.392 | 0.446 | 1.2 ms | 1.4 ms |
| | Dense (MiniLM) | 0.682 | 0.633 | 0.819 | 0.471 | 0.458 | 0.530 | 6.9 ms | 8.1 ms |
| | Hybrid (RRF) | 0.682 | 0.636 | 0.792 | 0.587 | 0.510 | 0.563 | 9.2 ms | 12.3 ms |
| | Hybrid + rerank | **0.864** | **0.815** | **0.921** | **0.747** | **0.686** | **0.736** | 86.4 ms | 106.3 ms |

Paired retrieval experiments, BM25 → hybrid + rerank:

| Dataset | ΔNDCG@5 | 95% CI | improved / regressed / unchanged | sign test p | Verdict |
|---|---|---|---|---|---|
| kestrel-qa | +0.042 | [−0.005, +0.097] | 9 / 2 / 30 | 0.065 | no significant difference |
| kestrel-qa-paraphrase | **+0.294** | **[+0.171, +0.433]** | 15 / 1 / 6 | 0.0005 | **candidate better** |

**Interpretation (what the data supports):**
* When questions share vocabulary with the documents, BM25 is already strong and beats dense-only
  retrieval. The benefit of fusion plus reranking is small and not significant at n = 41.
* Under vocabulary mismatch, BM25 loses more than half its NDCG@5. Dense alone helps a little.
  Fusion plus a cross-encoder recovers most of the quality.
* The cost is about 40–70× retrieval latency (still ~0.1 s, small next to ~20 s of LLM time per agent run).
* Caveats: one small synthetic corpus, a single annotator, and small n. Paraphrases were written by
  the corpus author and may be easier or harder than real user queries.

### Full agent, end to end (`kestrel-qa`, all 46 cases, BM25 agent vs hybrid + rerank agent)

Configuration: research agent v1.0.0, qwen2.5:7b-instruct (temperature 0, seed 7), prompt v1,
up to 1 follow-up search; only `retrieval_strategy` differs between arms.

| Metric (46 paired cases) | BM25 agent | Hybrid + rerank agent | Δ |
|---|---|---|---|
| Task success | 91.3% (42/46) | 87.0% (40/46) | −4.3 pp, 95% CI [−13.0, +4.3] pp |
| improved / regressed / unchanged | | | 1 / 3 / 42 (sign test p = 0.625) |
| NDCG@5 of the agent's merged candidates | 0.680 | 0.733 | +0.053 |
| MRR@10 | 0.682 | 0.755 | +0.073 |
| Recall@10 | 0.930 | 0.896 | −0.035 |
| Citation validity | 97.6% | 99.2% | |
| Latency mean / p50 / p95 | 26.8 / 26.0 / 37.1 s | 29.0 / 27.0 / 42.5 s | +2.2 / +0.9 / +5.4 s |
| Retrieval time per case (mean) | 8 ms | 392 ms | +384 ms |
| Tokens in / out per case (provider-reported, all known) | 1,728 / 272 | 1,765 / 272 | |
| Tool calls per case | 5.83 | 5.78 | |

**Verdict: no significant difference.** On lexically matched questions the better reranked
retrieval does not translate into end-to-end task success. 42 of 46 cases have the same outcome.
The extra ~0.4 s of retrieval is small next to ~26 s of LLM time, so the latency difference is
dominated by LLM variance (the p95 gap comes from a few longer generations).

**Changed cases and their diagnoses** (Failure Investigator, reviewed against the traces):

| Case | Change | Root cause (evidence) |
|---|---|---|
| conflict-03 | regressed (correct → partial) | Deterministic R22: both relevant passages were in the synthesizer's context (MRR@5 = 1.0); the answer omitted "75 percent". Synthesis, not retrieval. |
| multi-09 | regressed (correct → partial) | Deterministic R22: `kiec-overview#4` in context, MRR@5 = 1.0; the answer omitted IGS's switching/frequency/outage duties. |
| multi-04 | regressed (correct, but `invalid_citation`) | Deterministic R13b: the model cited `[bess-spec#5]`, a real, retrieved passage wrapped in brackets copied from the prompt's display format. |
| conflict-04 | improved | Baseline had the same bracketed-citation error (`[annual-report-2024#4]`). |

The regressions are synthesis variance and a citation-format error. None are retrieval failures.
With n = 46 and three flips, the data cannot attribute them to the strategy change.

**Citation investigation.** Across all 98 citations in organic (non-synthetic) runs at that point,
exactly 2 were "non-existent", and both were bracket-wrapped copies of real, retrieved passage IDs.
No fabricated passage IDs were observed. Agent v1.1.0 therefore canonicalises one enclosing bracket
pair before verification and flags it (`format_issue`). Existence, retrieved-in-run and lexical-support
checks are unchanged, and fabricated or otherwise malformed IDs still fail (`tests/test_citation_verification.py`).
**The experiment above was run on v1.0.0 and has not been re-scored**; under v1.1.0, multi-04
and conflict-04 would not count as citation failures.

**Other failures observed** (unchanged between arms): `unans-01` ("renewable share in 2025") is a
**missed abstention** in both arms. The agent answers with the 2024 figure (71%), and the lexical grounding
check reports "verified" because that claim *is* supported by the cited passage. This illustrates
why grounding (is the claim backed by a source?) and correctness (does it answer the question?)
are measured separately.

#### Measurement repairs (provenance)

This experiment was interrupted by a host memory-exhaustion freeze and resumed. Two kinds of
targeted repair were made through `POST /api/experiments/{id}/repair`. Each one is recorded in
`eval_runs.repairs` with the previous execution, outcome and latency, and the previous executions and
traces remain in the database.

| Repair | Cases | Reason | Effect |
|---|---|---|---|
| Baseline re-run | 14 (ambig-01/02, conflict-01…06, distract-01…06) | `resource_contention`: measured 22:15–22:35 UTC while the host was thrashing; latencies 20–167 s | All 14 reproduced **identical correctness labels**; latencies are now 21–34 s. The original baseline p95 was 145.8 s, an artefact. |
| Candidate re-run | 1 (fact-10) | `infrastructure_failure`: Ollama dropped the connection (`RemoteProtocolError`), originally misclassified as `unknown` | Now correct; the classifier bug is fixed with regression tests. |

Before repair the comparison had 45 pairs (1 inconclusive) and showed task success 91.1% vs 86.7%,
with a latency comparison that was invalid. The table above is the repaired measurement.

## Uncertainty and limitations of these results
* Small n (22–46). Many differences are within noise, and the CIs say so.
* One synthetic corpus, a single annotator for relevance and acceptance criteria, and paraphrases written by the
  same author.
* The full-agent experiment ran once (temperature 0, fixed seed). Re-runs reproduced labels for 14/14
  repaired cases, but this is not a variance study.
* Correctness is phrase matching (it can produce false negatives); grounding is lexical, not entailment.

## v2: Autopilot results
Optimization methodology and the real-model Autopilot runs (multi-09 synthesis repair: REJECT then RECOMMEND;
multi-05 retrieval miss: REJECT twice) are documented in [AUTOPILOT_EVALUATION.md](AUTOPILOT_EVALUATION.md).
