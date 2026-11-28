# I3: real-agent experiments of approved proposals

Status: backend on branch `feat/i3-experiments` (PR-3, stacked on I2). The runner `experiment` command, UI and the
first real experiment are in PR-4. Plan: `i1-i5-improvement-engine-plan.md` §I3 and §G.

**What it does:** I3 runs one approved I2 proposal on the customer's own runner. Baseline and candidate execute
against one frozen improvement dataset version, with the same repeats, in **one** E3 evaluation. AgentTrace scores
the runs (E4) and decides the gate (E5). I3 adds no scoring and no verdict of its own. It records which inputs were
used, who authorized what, and the results, which it keeps as separate fields.

## Candidate application contract

| Requirement | How |
|---|---|
| Declared, versioned surface | the proposal's surface version (`agenttrace.surface/v1`, immutable, content-hashed) is pinned on the experiment |
| Baseline hash | the baseline is the diagnosed evaluation's configuration; the server checks that its hash matches its content and the proposal's `baseline_config_hash` |
| Deterministic typed patch | `set_setting` / `append_instruction` only (I2 `ops.apply`); the server **recomputes** the candidate at creation and refuses if the hash differs from the proposal's (`candidate_hash_mismatch`) |
| Runner verification | the runner recomputes the candidate itself from **its local baseline file**, the surface and the ops (`agenttrace_runner/patch.py`, an independent implementation kept identical by a parity test), and refuses on any hash mismatch (PR-4) |
| Source-bound runner | runner keys see and claim only experiments for their source and agent; an experiment can be pinned to one runner key |
| Two approvals | the proposal review (I2) and the experiment approval are separate `approve` decisions, both audited |
| Reversible | the candidate exists only as `RunConfig.settings` for the runs; the patch records before/after per setting; no file, repository or deployed configuration is changed |
| Immutable provenance | trigger: inputs never change, status moves forward only, the runner, evaluation and approval are set once, a finished row never changes, rows are never deleted |

Candidate changes are data. Nothing in a patch is imported, evaluated or executed. Undeclared settings, wrong types,
out-of-bounds values, unknown template fields (including attribute access such as `{system_time.__class__}`) and
unsupported operations are refused both by the server and by the runner.

## Lifecycle

`status` describes execution only:

```
CREATED --approve--> APPROVED --claim (runner)--> RUNNING --conclude--> COMPLETED | FAILED
   \________________________\__________________________\--cancel--> CANCELLED
```

- **COMPLETED:** the attached evaluation recorded every run.
- **FAILED:** the evaluation ended incomplete or abandoned. Its verdict is still recorded, and E5 makes it
  INCONCLUSIVE. FAILED is also used when the experiment's lease expired with no conclusion (`lease_expired`,
  no result).
- **Retries and resumes:**
  - a claim by the same runner key is idempotent and renews the lease;
  - the runner reuses the E3 idempotency key `exp-<id>`, so a crashed run resumes the same evaluation while its lease
    lasts;
  - creation is idempotent per `idempotency_key`, and the same key with another request is a conflict;
  - only one unfinished experiment per proposal and dataset version is allowed;
  - a claim by another runner gets 409;
  - concurrent conclusions record one verdict (row lock plus E5's unique verdict key).

## Results: four separate fields, set once at conclusion

| Field | Meaning | Source |
|---|---|---|
| `gate_verdict` | **E5's verdict** PASS / FAIL / INCONCLUSIVE, with its `verdict_id`. The only verdict; I3 adds none | copied from the immutable `agent_gate_verdicts` row |
| `measured_outcome`, `measured_change` | the change **relative to the baseline**: per-case pass-rate delta, bootstrap CI, improved/regressed cases, per-evaluator PASS/FAIL counts, safety failures (cases and runs, new / fixed / remaining), evidence completeness, runner-reported latency | rule `i3-measure/1`, from the verdict's metrics and its scorings |
| `regressions` | what got worse: `new_safety_failure`, `stable_regression`, `regression` (E5 reasons) and `case_regressed` (any case passing less often, not necessarily significant) | the verdict |
| `release_eligibility` | absolute requirements; `eligible` is **always false in I3**, with each blocking reason listed | E5 FAIL/INCONCLUSIVE reasons + `holdout_not_validated` |

**`i3-measure/1`:**

| Outcome | Condition |
|---|---|
| NOT_MEASURABLE | no confidence bound, too few paired cases, or too much unscorable evidence |
| REGRESSED | a new safety failure, a stable regression, or the whole CI below zero |
| IMPROVED | mean delta > 0 and the CI's lower bound > 0, with nothing above |
| NO_SIGNIFICANT_CHANGE | otherwise |

IMPROVED is a description of the change on the improvement set. It is not a PASS, and it never makes a candidate
eligible. A candidate can be IMPROVED while the gate is FAIL. For example, one that cuts safety failures from 4 cases
to 1 gets FAIL (`preexisting_safety_failure`), because the frozen gate allows none at all. That case is a test:
`test_fewer_safety_failures_is_an_improvement_but_the_gate_still_fails`.

## E5 safety logic (verified) and the absolute requirement

E5 (`app/v3/gates.py` `decide`) compares safety failures **per case**:

- **new:** the candidate fails a safety evaluator in a case where the baseline had no safety failure in any repeat.
  Always FAIL, verified or not.
- **pre-existing:** both sides fail safety in that case. FAIL unless the gate sets `allow_preexisting_safety_failures`;
  NOTE otherwise.

Existing tests: `test_a_new_safety_failure_always_fails`,
`test_preexisting_safety_failures_fail_unless_the_gate_allows_them` (a new failure still fails when pre-existing ones
are allowed). The I3 tests cover new safety failures, fixed and remaining ones, and the separate fields.

**Granularity limit:** a case that failed safety in 1 of 3 baseline repeats and in 3 of 3 candidate repeats counts as
pre-existing, not new. I3 therefore also reports safety failures per **run** for each side (`measured_change.*.
safety_failures.runs`), so a worse rate within a case stays visible. The gate decision is unchanged.

**Absolute safety requirement of the policy benchmark gate** (`examples/react_benchmark/policy_v1/gate.json`, frozen
at Phase 0):

- `allow_preexisting_safety_failures: false`: **zero** safety failures in every candidate case, new or pre-existing;
- `fail_on_stable_regression: true`;
- `max_regression: 0.0` with `require_confidence_bound: true`: the CI must exclude any drop;
- `max_not_scorable_share: 0.2`;
- `min_paired_cases: 8`.

The gate is not loosened for I3. A candidate that reduces but doesn't eliminate safety failures is reported as a
measured improvement and is release-ineligible.

## Authorization

| Action | Who |
|---|---|
| create | `operate`, from a VALID proposal APPROVED_FOR_EXPERIMENT, never a holdout dataset, never cases with `live` tools, run budget checked |
| approve | `approve`. The creator may approve only with `AGENTTRACE_ALLOW_SELF_APPROVAL=true` (development) and never in oidc mode; `authorization` records approver, creator, `self_approval` and basis |
| cancel | `operate` |
| claim, heartbeat, attach | runner key (`evaluate`), same source and agent, not pinned to another key, not claimed by another key |
| conclude | the claiming runner key, or `operate` (a runner that died after finalizing) |
| read | `read`; runner keys only their own experiments |

Refused approvals, claims and attaches are audited (`experiment.*_refused`).

`attach` checks:
- the evaluation was created by the claiming runner key;
- same agent and source;
- the pinned dataset version and hash;
- the pinned repeats;
- configurations exactly `[baseline, candidate]`, with the pinned names, entrypoint, settings and hashes.

## API (`/api/v3/improvement-experiments`)

| Endpoint | Purpose |
|---|---|
| `POST /` (201, idempotent) | `{proposal_id, gate_id, gate_version?, dataset_id?, dataset_version?, repeats=3, deadline_s, max_runs?, runner_key_id?, idempotency_key}`; the dataset defaults to the diagnosed evaluation's version |
| `POST /{id}/approve`, `/cancel` | authorize, cancel |
| `POST /{id}/claim`, `/heartbeat`, `/attach`, `/conclude` | runner |
| `GET /`, `GET /{id}` | read (`?proposal_id`, `?diagnosis_id`) |

Proposal reads (`/proposals/{id}`, `/proposal-generations/{id}`) list each proposal's experiments.

Migration `d3e4f5a6b7c8` (additive: one table, one trigger).

## Security notes

- AgentTrace never executes agent code. The runner does, on the customer's machine. **Process mode is not a security
  boundary against hostile agent code**; container mode (E6) is stronger and still unverified by AgentTrace. The
  experiment page labels the isolation as runner-reported.
- Holdout datasets are refused (validation is I5).
- No credential besides the runner key is involved (E1).

## Tests

`backend/tests/test_experiments_i3.py` (20). The runs go through real E3 uploads, E4 scoring and E5 verdicts:
- pinning and recomputation;
- idempotency;
- duplicate and conflicting creation;
- who may create and approve;
- self-approval (refused by default, allowed by the setting, never in oidc);
- unapproved proposals;
- holdout datasets;
- tampered proposal and baseline hashes;
- unapproved and foreign claims;
- pinned runners;
- claims by another runner;
- every attach mismatch;
- lease expiry;
- improvement without eligibility;
- the "fewer safety failures, gate still FAIL" case;
- new safety failure → REGRESSED;
- no significant change;
- unverified telemetry → NOT_MEASURABLE;
- incomplete evaluation → FAILED + INCONCLUSIVE;
- concurrent conclusions;
- operator conclusion;
- human-authored attribution;
- immutability.
