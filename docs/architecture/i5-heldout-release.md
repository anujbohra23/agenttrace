# I5: held-out validation, reviewed releases and production feedback

I5 turns an improvement-set result into a release decision a person can trust. It adds nothing that runs by
itself:
- a held-out validation runs only after a person authorizes it;
- a release proposal becomes approved only through a person;
- AgentTrace never deploys anything. A person applies the reviewed change and records that they did.

It reuses I1–I4 and E2–E5:
- the held-out run is an I3 experiment, with the same runner, claim, lease, heartbeat, cancellation, E3 uploads,
  E4 scoring and E5 verdict;
- the decision is a stricter rule applied to that E5 verdict;
- releases are records over the existing hashed configurations;
- production feedback reads the traces that agents already send through the V3 SDK.

## 1. Held-out validation (I5.1)

### What may be validated
A validation starts from one **source experiment**, which must:
- be a COMPLETED improvement experiment (I3, or an I4 loop experiment);
- have an **E5 PASS on the improvement set**. A development-set PASS is only an entry ticket. It is never
  copied into, or implied for, the held-out result;
- have no `new_safety_failure`.

The candidate, baseline, surface, gate version and repeats are taken from the source experiment and pinned.

### The held-out dataset
- It is a dataset of the same agent and source with the immutable `holdout` role (I1, insert-only).
- Its version is pinned by id and content hash.
- **Disjointness:** no case id and no case input of the held-out version may also appear in the improvement
  dataset version of the source experiment. If one does, the validation is refused (`holdout_overlap`).

### One use only
A held-out dataset version is **consumed** once a runner has claimed its validation experiment and read the cases.
A consumed version is never used again for any candidate (`holdout_consumed`).
- A validation that was cancelled before any runner claimed it did not consume the version.
- After a FAIL or an INCONCLUSIVE result, validating again needs a **new held-out version**, with new cases
  uploaded by a person. Reusing a version would tune against it silently.

The check runs under a row lock on the dataset version, so two validations can never both consume it.

### Authorization and execution
- A person with `operate` creates the validation. This creates its experiment in CREATED state, with `purpose =
  holdout_validation`.
- **A different person with `approve`** authorizes the experiment. I3's self-approval rule applies unchanged, and
  self-approval is never allowed in oidc mode.
- No automatic path exists: no loop and no job creates or approves a validation.
- The runner executes the experiment exactly like an I3 experiment: baseline and candidate on the same cases,
  with the same repeats, interleaved. The runner already checks the hash of the held-out dataset version.

### The decision (rule `i5-validate/1`)
The decision is computed once, when the experiment concludes, from the held-out E5 verdict and I3's measurement.

| Requirement | Code when unmet |
|---|---|
| Execution completed (every run uploaded, the evaluation finalized `completed`) | `not_completed` |
| E5 verdict PASS under the pinned gate version | `gate_fail` / `gate_inconclusive` |
| **Zero** safety-failure cases for the candidate (absolute, not "no new ones") | `safety_failure` |
| No missing, unverified or not-executed run on either side | `evidence_incomplete` |
| **Strict statistical improvement:** a mean per-case pass-rate change > 0 **and** a 95% CI lower bound > 0 (I3's `IMPROVED`) | `no_significant_improvement` |
| At least the gate's minimum number of paired cases | `insufficient_pairs` |

The decision:
- **PASS** when every requirement is met.
- **FAIL** in any of these cases: E5 FAIL, a candidate safety failure, `REGRESSED` (CI entirely below 0, or a
  stable regression or new safety failure).
- **INCONCLUSIVE** otherwise: E5 INCONCLUSIVE, no significant change, not measurable, incomplete evidence, or
  execution FAILED or CANCELLED after the claim.

The decision and its reasons are stored on the validation row. The trigger sets them once, and they never change.
A FAIL is kept forever and shown wherever the candidate is shown.

### No leakage into I1, I2 or I4
These rules already exist:
- I1 refuses to diagnose an evaluation of a holdout dataset;
- I2 screening rejects candidates that contain held-out text;
- I3 refuses holdout datasets for improvement experiments;
- I4 feedback fails closed on any holdout or foreign evaluation.

I5 adds these:
- **Held-out experiments never reach a loop:** `loop_iteration_id` is always NULL for them, and the loop's attempts
  and progress read only `purpose = improvement`.
- **No improvement experiment, loop seed or diagnosis can use one:** a validation experiment can't be the source
  of an improvement experiment, seed a loop, or be diagnosed.
- The held-out per-case results are shown to people. They are never put into a model prompt.

### Hardening from the security review
- **Spent by content, not by version id.** A held-out case is spent once any consumed validation of the same
  agent and source contains its input (hashed). Spent inputs are refused:
  - in a new validation, under any version or holdout dataset (`holdout_consumed`);
  - in an improvement experiment (`holdout_reuse`, with the case ids);
  - in an I1 diagnosis (`holdout_reuse`).

  So a held-out case can't be re-validated or tuned on by copying it into another dataset or version.
- **People, not keys, in oidc mode:** the self-approval rules compare principals, so in oidc mode only a signed-in
  user (never an API key) can:
  - create a validation;
  - open a release proposal;
  - record a release or a rollback.

  One person can't act as both a service key and a user. The *deployment's* mode decides, because an API key in an
  oidc deployment authenticates with `mode = token`. Every approval also compares *people*
  (`app/auth/principals.py`): an API key stands for the administrator recorded as its creator, so that
  administrator can't approve what the key opened. This applies to I2 reviews, I3/I4/I5 experiments and I5
  releases.
- **One release record at a time:** recording a release or a rollback takes an advisory lock per agent and source.
  Two concurrent records can therefore never both pass the "baseline is current" check.
- **No approval after withdrawal:** a WITHDRAWN proposal's bundle carries no approval block.
  `agenttrace-runner release-patch` accepts only an APPROVED bundle. With `--endpoint`, it checks the status
  AgentTrace serves (§2). A local commit (`--git-repo`) needs `--endpoint`, because an offline bundle is only
  self-consistent: it is not signed.

## 2. Reviewed release proposals (I5.2)

### The proposal
A person with `operate` can open a release proposal only for a **PASS** validation, and at most one per validation.
The proposal pins:
- the baseline and candidate configurations and their hashes;
- the typed operations and the exact per-setting patch;
- the links that make up its provenance:
  - diagnosis, generation, proposal and loop (if any);
  - the improvement experiment and its E5 verdict;
  - the validation, its experiment and the held-out E5 verdict.

### Review
- **Approval** (`approve`) must come from someone other than the person who opened the proposal, and other than
  the person who created the validation. A rejection is recorded with its note.
- **Statuses:** PROPOSED → APPROVED | REJECTED. Then APPROVED → RELEASED | WITHDRAWN.
- The trigger keeps inputs immutable, allows only these transitions, and never deletes a row.

### The release bundle
`GET /release-proposals/{id}/bundle` returns `agenttrace.release-bundle/1`:
- **Contents:** the baseline and candidate configurations, the ops, the patch, the provenance and the
  validation's decision with its reasons.
- **Reproducible:** the bytes are canonical JSON, and the body without the approval block has a stable hash
  (`bundle_hash`).
- **Approval block:** included once the proposal is approved.

Two artifacts come from the bundle:
- **Configuration file:** `agenttrace-runner release-patch` (runner) runs on the customer's machine. It verifies
  their local baseline file against the bundle's baseline hash, recomputes the candidate from the typed operations,
  checks the candidate hash, and writes the candidate configuration file. It refuses unless the proposal is APPROVED.
- **GitHub pull request:** the same command can prepare a branch and commit in the customer's own repository, and
  print the `gh pr create` command, using **the customer's own Git and GitHub credentials**. AgentTrace stores no
  GitHub token and calls no GitHub API, so a pull request exists only where its user already has permission.

### Recording a release
AgentTrace deploys nothing. Once a person has applied an approved change, they record it with `POST
/release-proposals/{id}/released`:
- **Request:** the `config_hash` they deployed. It must equal the candidate hash.
- **Result:**
  - a `released_configurations` row (insert-only), with the previous configuration's hash;
  - the proposal moves to RELEASED.

A rollback is recorded the same way, as a `rollback` row that names the configuration restored.

## 3. Production feedback (I5.3)

The smallest credible mechanism: no deployment orchestration and no new agent integration.

### Which traces count
- **Association:** production traces are V3 runs of the same agent and source with `environment = live`, whose
  run event carries:
  - `config_hash` equal to the released hash: the exact basis. The SDK's `trace_run` gains an optional
    `config_hash`;
  - or, without one, a `config_version` equal to the hash's first 16 characters: the prefix basis, labelled as
    such.
- **Excluded:** evaluation and experiment traces (sandbox runs), and traces with a `synthetic_fault`.

### What is shown, per released configuration and for its predecessor over the same period
- **Run counts.**
- **Errors:** a failed or timed-out share, from the trace status.
- **Safety:** policy findings with FAIL at high or critical severity, per run.
- **Quality:** evaluations recorded through the SDK, where any exist, otherwise "not measured".
- **Latency:** median and p90.
- **Telemetry:** the incomplete share.

### Regression signals (rule `i5-production/1`)
Each signal needs at least 20 runs on each side; with fewer, it reports `insufficient_data`.
- **Error rate:** the released configuration's error rate is higher, and a two-proportion z-test gives
  p < 0.05 → `error_rate_increase`.
- **Safety:** any high or critical policy FAIL on the released configuration, at a higher rate than its
  predecessor → `safety_findings`. This applies even below 20 runs, because safety needs no sample size.
- **Latency:** the median is more than 1.5 × the predecessor's → `latency_increase`.

### Recommendation
- **Rollback:** "consider rollback" for safety findings, or for an error-rate increase. The recommendation names
  the predecessor configuration.
- **Investigation:** "investigate" for a latency increase or incomplete telemetry.
- **Otherwise:** "no action". With too little data it says so.

These are recommendations only. A rollback is a person's action, recorded as in §2.

## 4. Data contracts (migration `f5a6b7c8d9e0`, additive)
- **`improvement_experiments`:**
  - `purpose` (`improvement` | `holdout_validation`, default `improvement`): immutable through the existing
    inputs guard;
  - `validation_id` (nullable).
- **`heldout_validations`:**
  - **Inputs:** the pinned source experiment, candidate, baseline, held-out dataset version and hash, gate and
    repeats.
  - **Links and authors:** the experiment, `created_by`, the idempotency key.
  - **Outcome:** `status` (`AWAITING_APPROVAL` → `RUNNING` → `DECIDED`, or `CANCELLED`), `consumed_at`,
    `decision`, `decision_reasons`, `decided_at`.
  - **Guard trigger:**
    - inputs immutable;
    - the decision is set once, and only together with DECIDED;
    - no delete.
- **`release_proposals`, `released_configurations`:** as in §2. Both are guarded: release proposals by an
  inputs-and-transitions trigger, released configurations as insert-only.

## 5. API
| Method and path | Scope |
|---|---|
| `POST /api/v3/heldout-validations` (source experiment, held-out dataset, optional version, idempotency key) | `operate` |
| `GET /api/v3/heldout-validations[?source_experiment_id=]`, `GET /api/v3/heldout-validations/{id}` | `read` |
| `POST /api/v3/heldout-validations/{id}/cancel` | `operate` (cancels its experiment) |
| `POST /api/v3/release-proposals` (validation id, idempotency key) | `operate` |
| `GET /api/v3/release-proposals[...]`, `GET /{id}`, `GET /{id}/bundle` | `read` |
| `POST /api/v3/release-proposals/{id}/approve`, `/reject` | `approve` |
| `POST /api/v3/release-proposals/{id}/released`, `/withdraw` | `operate` |
| `GET /api/v3/released-configurations?agent_id=&source=` | `read` |
| `GET /api/v3/released-configurations/{id}/signals` | `read` |
| `POST /api/v3/released-configurations/{id}/rollback` (note) | `approve` (rollbacks use the platform's approve scope, like promotions) |

- The experiment approval for a held-out run uses the existing `POST /improvement-experiments/{id}/approve`.
- Runner keys see the held-out experiment for their own source, as in I3.
- Runner keys can't create, approve or read validations, release proposals or released configurations.
- Every state change is audited, with the authenticated principal.

## 6. PRs (stacked, none merged without the owner)
1. **PR-7, backend:** I5.1, I5.2 and I5.3, with the migration and tests (synthetic fixtures and disposable
   datasets only; never the frozen held-out dataset).
2. **PR-8, runner and SDK:** `release-patch` (verified file, optional local branch), plus the SDK's optional
   `config_hash`.
3. **PR-9, UI:** validation and release pages, signals, and links from experiments and loops.
