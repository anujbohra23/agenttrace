# E5: baseline/candidate comparison and regression gates

Branch `feat/e5-regression-gates` (on E4). AgentTrace compares a baseline with a candidate under a versioned gate.
It records an immutable PASS, FAIL or INCONCLUSIVE verdict with every reason, and the runner turns the verdict into
an exit code.

## Gates

A gate belongs to one agent and one source. It is stored with suites (`kind: gate`) and published as immutable
versions:

```json
{"schema": "agenttrace.gate/v1",
 "suite": {"id": "<suite id>", "version": 3},
 "min_candidate_pass_rate": 0.8,
 "max_regression": 0.0,
 "confidence": 0.95,
 "require_confidence_bound": true,
 "fail_on_stable_regression": true,
 "max_not_scorable_share": 0.2,
 "max_flaky_cases": 0,
 "min_paired_cases": 2,
 "allow_preexisting_safety_failures": false,
 "require_completed_evaluations": true}
```

- **Defaults:** everything except `suite` is optional. The values shown are the defaults, except
  `min_candidate_pass_rate`, which defaults to off.
- **Suite pinning:** at publication the suite is resolved and pinned by **version id and content hash**. It must be
  for the same agent and source, and the version must exist.
- **Immutability:** a later suite version changes nothing for an existing gate version. A changed threshold is a new
  gate version. Old verdicts keep the gate version, and so the thresholds and suite, they were decided under.

## Verdicts

`POST /api/v3/verdicts {gate_id, gate_version?, baseline: {evaluation_id, config}, candidate: {evaluation_id, config}}`

**Comparable inputs only.** Otherwise the response is 409 `incomparable`, listing every problem, and nothing is
recorded. Both evaluations must:
- be finalized;
- be for the gate's agent and source;
- have run the same dataset version (the same case ids);
- have the same repeats;
- name configurations that exist in them;
- not be the same runs.

**Evidence:** both sides are scored with the gate's pinned suite version (E4), reusing a stored scoring if one exists.

**Once, immutably:**
- The verdict records the gate version and hash, the suite version and hash, both scoring ids, both configuration
  hashes, the dataset version and hash, and every reason and metric.
- The same inputs return the same verdict (200), including under concurrency (tested with 8 parallel requests).
- A trigger refuses UPDATE and DELETE.

**Per side:**
- **Expected runs** = cases × repeats, split into:
  - **missing** (incomplete execution);
  - **unverified evidence**;
  - **not executed**;
  - **verified but not scorable** by the evaluators;
  - **scorable** (PASS or FAIL).
- **Per case:** the pass rate over its scorable repeats, its stability (whether at least 2 scorable repeats agree),
  and whether any run failed a safety evaluator (verified or not).

**Statistics:**
- **The unit is the case.** Repeats are aggregated per case first, so repeated observations of one case never count
  as independent evidence.
- **Pairs** are the cases scorable on both sides.
- **The delta** is the mean of the per-case pass-rate changes, with a case-level paired percentile bootstrap CI
  (`app/evaluation/stats.py`; 2,000 iterations, fixed seed).
- **An exact sign test** counts improved vs regressed cases.

**Decision.** Every reason is recorded. FAIL wins over INCONCLUSIVE, which wins over PASS.

| Outcome | Reason |
|---|---|
| FAIL | `new_safety_failure`: the candidate fails a safety evaluator in a case where the baseline does not. **Always**, even with unverified evidence and even if everything else improved |
| FAIL | `preexisting_safety_failure`, unless the gate allows it (then a NOTE) |
| FAIL | `stable_regression`: a case passed every baseline repeat and fails every candidate repeat (≥ 2 scorable each) |
| FAIL | `regression`: the whole CI is below `-max_regression` |
| FAIL | `pass_rate_below_minimum` |
| INCONCLUSIVE | `execution_incomplete`: an evaluation is incomplete or abandoned |
| INCONCLUSIVE | `not_scorable_share`: more than the allowed share of a side's runs has no scorable result. The reason splits missing, unverified, not executed and verified-not-scorable |
| INCONCLUSIVE | `insufficient_pairs` |
| INCONCLUSIVE | `no_candidate_pass_rate` |
| INCONCLUSIVE | `regression_not_excluded`: the CI's lower bound is below the allowance |
| INCONCLUSIVE | `no_confidence_bound` or `regression_point_estimate`, when the CI can't be computed |
| INCONCLUSIVE | `flaky_cases`: more cases than allowed have disagreeing repeats |
| PASS | none of the above |

Missing, unequal, unverified, insufficient or noisy evidence is never PASS.

**Access:**

| Action | Who | Otherwise |
|---|---|---|
| Decide a verdict | runner keys, for evaluations they own and gates within their sources and agents; people and service keys with `operate`, for any | another runner's evaluation is 404; `read` is 403 |
| Create or publish a gate | `operate` only | – |
| Read a verdict (`GET /api/v3/verdicts/{id}`, `GET /api/v3/verdicts?evaluation_id=&gate_id=`) | `read`, every verdict; runner keys, only verdicts of their sources and agents | 404 otherwise; unauthenticated is 401 |

## The runner

| Command | What it does |
|---|---|
| `run --dataset … --config base.json --config cand.json --gate <gate>[@<version>]` | after the run is finalized, asks for the verdict (first config = baseline, second = candidate) and writes `verdict.json` |
| `verdict --gate <gate>[@<version>] --baseline <evaluation>:<config> --candidate <evaluation>:<config>` | the same for any two evaluations (for example a base and a head run in CI) |

**Fail-closed exit codes:**

| Code | Meaning |
|---|---|
| 0 | PASS |
| 3 | FAIL |
| 4 | INCONCLUSIVE |
| 2 | no verdict was recorded (incomparable, not found, unreachable) or a configuration error |
| 1 | the run was aborted |
| 130 | cancelled |

There's no option that makes INCONCLUSIVE exit 0. A future policy that changes this must be explicit and documented.

## Audit

`gate.created`, `gate.version_published` and `verdict.decided` (verdict, gate version and hash, inputs, reason codes).

## Migration `d414b0b0943b`

Additive: `agent_gate_verdicts` (named constraints, foreign keys to the gate version, evaluations and scorings, and an
immutability trigger).

## Limits

- **No dashboard or Agent CI action yet** (E7 and E6).
- **Small case counts give wide bounds,** so they're often INCONCLUSIVE by design. A gate can relax the bound or the
  flaky-case limit explicitly, and the verdict records which gate version did.
- **Bootstrap determinism:** the bootstrap is seeded. Verdicts are stored, so a later library change can't alter a
  decided verdict.
- **The baseline and candidate must use the same dataset version.** There's no cross-version mapping.
