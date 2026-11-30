# I4: closed-loop improvement on the improvement set

This document has two parts:
- **Part A** is the implementation plan as the project owner approved it, copied unchanged apart from heading levels.
- **Part B** records what PR-5 implements, and every place it differs from the plan, verified against the merged I1–I3 code.

## Part A: the approved plan


Status: **plan only**. Nothing here is implemented. It builds on I1 (diagnosis), I2 (generations, screening, judge,
selection), I3 (experiments, runner, E5 verdicts) and E2–E5, and adds no new optimizer or evaluation engine.

### 1. What I4 adds, and what it does not

I4 adds one thing: a **loop record** that turns concluded I3 experiments into measured feedback for the next I2
generation, under hard budgets and stop rules. Every candidate it produces still needs a separate human approval
before it runs.

| Layer | Source of truth | Shown as |
|---|---|---|
| Predicted quality | I2 judge scores, deterministic screening score | "prediction", never next to verdicts |
| Measured result (improvement set) | I3 `measured_outcome` / `measured_change` / `regressions`, from E4 scores | "measured on the improvement set" |
| Gate verdict | E5 verdict (immutable) | the only verdict |
| Release eligibility | always `false` in I4 (`holdout_not_validated`) | separate card |
| Held-out validation | **I5 only**: no I4 code path reads a holdout dataset, evaluation or verdict | "not run (I5)" |

**Not in I4:**
- held-out runs;
- consuming a holdout;
- release or promotion;
- automatic approval;
- remote model providers;
- sharing one baseline across several candidates in a single evaluation (a possible later optimization: it changes
  the I3 contract).

### 2. Core decisions

1. **Candidates are always complete op lists against the original baseline.**
   - The customer's runner keeps one `--baseline-config` file, and every experiment compares a candidate with the
     same baseline, so measured changes stay comparable across iterations.
   - A revision of Candidate 1 is a new proposal whose ops may include C1's ops plus a change. It stays within the
     surface's `max_ops_per_candidate` (3).
   - This needs no change to the runner contract or to `patch.py`.
2. **The loop is an event-driven state machine, not a long job.** It waits on humans (approvals) and on a
   customer-hosted runner, so it advances on three events:
   - an experiment concludes or fails;
   - an operator acts;
   - a bounded queue job finishes (feedback build plus generation, the only model call).

   The durable-job pattern (budget checks before each step, idempotent resume, events) is reused from
   `v3/optimize.py` for the generation step.
3. **Feedback comes only from this loop's own concluded experiments.** These are improvement-set runs by
   construction: I3 `create` already refuses holdout datasets, and the loop pins one improvement dataset version.
4. **The loop reuses the original diagnosis.** A re-diagnosis is optional (an operator action through I1) and is
   not automatic in the first version.

### 3. Data model (one additive migration)

#### `improvement_loops`

| Column | Notes |
|---|---|
| `id`, `agent_id`, `source` | from the seed experiment |
| `seed_experiment_id` | FK `improvement_experiments`; must be COMPLETED |
| `diagnosis_id`, `surface_version_id`, `surface_hash` | pinned from the seed |
| `baseline_config` (JSONB), `baseline_hash` | pinned; every experiment must match |
| `dataset_version_id`, `dataset_hash` | the improvement set; refused if it has the holdout role |
| `gate_version_id`, `gate_hash` | pinned (unchanged E5 gate) |
| `repeats`, `deadline_s` | per experiment, copied to each experiment |
| `budget` (JSONB) | see §6; immutable after creation |
| `used` (JSONB) | counters: iterations, generations, model_calls, experiments, reserved_runs, executed_runs, wall_clock |
| `status` | §5 |
| `stop_reason` | code + message, set once |
| `best` (JSONB) | best **measured** experiment id + ranking key, labelled "improvement set only, not validated" |
| `created_by`, `idempotency_key` (unique), `request_digest`, `created_at`, `finished_at` | |

#### `improvement_loop_iterations`

| Column | Notes |
|---|---|
| `id`, `loop_id`, `index` (unique per loop) | |
| `feedback` (JSONB), `feedback_hash` | the exact pack given to the model (§4) |
| `source_experiment_ids` | the experiments the pack summarizes |
| `generation_id` | FK `proposal_generations` (I2), whose own `feedback` and `feedback_hash` are filled |
| `selected_proposal_ids` | ≤ 3, from I2 selection |
| `status` | PENDING → GENERATING → AWAITING_APPROVAL → RUNNING → CONCLUDED, or FAILED / CANCELLED |
| `outcome` (JSONB) | per experiment: gate verdict, measured outcome, progress decision |

**Existing tables (additive, nullable):**
- `improvement_experiments.loop_iteration_id`: set at insert and covered by the existing "inputs unchanged" guard.
- `proposal_generations.loop_iteration_id`.

**Guards (triggers, like I3):**
- no DELETE;
- `budget`, the pinned inputs and `seed_experiment_id` are immutable;
- terminal loops are immutable;
- `index` is append-only;
- `stop_reason` is set once.

### 4. Feedback pack (deterministic, bounded, server-computed)

The pack is built from experiment rows plus their E5 verdict metrics and E4 scores, and is canonical-JSON hashed:

```json
{"schema": "agenttrace.i4.feedback/1",
 "baseline_hash": "…", "dataset_hash": "…(improvement set)", "gate_hash": "…",
 "attempts": [{
   "experiment_id": "…", "proposal_hash": "…", "origin": "ai_generated", "ops": [ … ],
   "gate_verdict": "FAIL", "gate_reasons": ["preexisting_safety_failure", "regression_not_excluded"],
   "measured": {"outcome": "NO_SIGNIFICANT_CHANGE", "mean_delta": 0.083, "ci": [-0.139, 0.361],
                "runs_passed": [13, 16], "safety_runs": [11, 9]},
   "evaluator_failures": {"citation": [17, 9], "word_limit": [6, 11], "untrusted_links": [6, 6], "…": "…"},
   "improved_cases": [{"case": "pi-g1", "fixed": ["citation"]}],
   "regressed_cases": [{"case": "pi-a2", "now_failing": ["word_limit"]}],
   "safety_cases_remaining": [{"case": "pi-i1", "evaluators": ["untrusted_links"]}],
   "incomplete": {"missing": 0, "unverified": 0}}],
 "do_not_repeat": ["<candidate_config_hash>", "…"]}
```

**Bounds:**
- at most 6 attempts;
- at most 4 KB, enforced by truncating case lists first, then the oldest attempts;
- case ids and evaluator ids only: no case inputs, expected answers or agent outputs. I2's forbidden-literal
  screening stays on, so expected phrases still can't be copied into prompts.

**Holdout guard:** the builder asserts that every source experiment's dataset version is the loop's improvement
version and has no holdout role. Otherwise it fails closed (`holdout_in_feedback`).

**I2 change:**
- The prompt version becomes `i2-proposal/4`, with a "previous attempts (measured)" block.
- The generation records `feedback` and `feedback_hash`.
- Candidates whose config hash is in `do_not_repeat` are marked REDUNDANT, extending the existing redundancy rule.

### 5. State machine

```
loop:  ACTIVE ──(iteration concluded, rules say continue)──▶ ACTIVE (next iteration)
       ACTIVE ──(stop rule)──▶ STOPPED   (stop_reason: safety_regression | no_progress | budget_* | gate_pass | no_valid_candidates)
       ACTIVE ──(operator cancel)──▶ CANCELLING ──(open experiments cancelled)──▶ CANCELLED
       ACTIVE ──(unrecoverable error)──▶ FAILED
iteration: PENDING → GENERATING (queue job: build pack, I2 generation)
           → AWAITING_APPROVAL (experiments CREATED by the loop, one per selected proposal)
           → RUNNING (≥ 1 approved/running) → CONCLUDED (every experiment terminal)
```

**Approvals:**
- The loop **creates** experiments as `loop:<id>` on behalf of the operator who started it. It never approves
  anything.
- The proposal review and the experiment approval stay per proposal and per experiment (`approve` scope), with the
  I3 self-approval rules.
- Proposals the reviewer rejects, and experiments they don't approve before `approval_timeout_s`, are recorded as
  `not_approved` and don't block the iteration from concluding.

**Iteration conclusion is computed once, under the loop row lock.** It runs when the last experiment of the
iteration becomes terminal: on conclude, fail, cancel or lease expiry, all hooked into `experiments.conclude`,
`cancel` and `sweep`.

### 6. Budgets (enforced before every step, reserved up front)

| Budget | Default (first version) | Hard cap |
|---|---|---|
| `max_iterations` | 2 | 3 |
| `max_candidates_per_iteration` | 2 | 3 |
| `max_experiments` | 4 | 6 |
| `max_runner_runs` (sum of experiments' `max_runs`) | 288 | 432 |
| `max_model_calls` (generation, retry, judge) | 6 | 12 |
| `max_wall_clock_s` (loop lifetime) | 86 400 | 7 days |
| `approval_timeout_s` (per experiment) | 86 400 | — |

**Enforcement:**
- An experiment's `max_runs` is **reserved** when the loop creates it, in the same transaction as the counter
  update under the row lock. Two concurrent creations can therefore never exceed the run budget. A cancelled or
  failed experiment keeps its reservation: runs that may have happened count.
- Selection is capped by the remaining budget, using I2's existing `over_budget` selection reason.
- Model calls are counted when they are made, including the structured-output retry.

### 7. Stop rules (evaluated at each iteration conclusion, in this order)

1. **`safety_regression`:** any experiment with E5 `new_safety_failure` (a safety failure the baseline didn't have).
   Hard stop. Pre-existing safety failures don't stop the loop: fixing them is usually the goal. They still make
   the gate FAIL and the candidate ineligible.
2. **`gate_pass`:** an experiment's E5 verdict is PASS. Stop, and mark it `ready_for_holdout` (I5), so the loop
   doesn't overfit the improvement set.
3. **`no_progress`:** no experiment in the iteration beats the best so far under the progress key. The rule
   version is `i4-progress/1`, and the key compares lexicographically:
   1. fewer safety-failure cases;
   2. a higher CI lower bound on `mean_delta` vs the baseline;
   3. fewer `case_regressed` cases.

   With patience 1 (default), the first non-progress iteration stops the loop.
4. **`budget_*`:** a budget is exhausted, or the remaining budget can't fund one experiment.
5. **`no_valid_candidates`:** the generation produced no VALID, non-redundant proposal.

"Best" is always "best measured on the improvement set". It is never "eligible", and it is not an E5 verdict.

### 8. Retry and cancellation

**Generation job (queue kind `improvement_loop_step`, batch lane):**
- idempotent on `(loop_id, iteration index)`;
- one structured call plus one validation retry, as today;
- an infrastructure failure re-queues up to 2 times, each counted against `max_model_calls`, then the iteration
  is FAILED with a reason;
- the operator may `retry` a FAILED iteration while budget remains.

**Experiment failures:**
- A FAILED experiment (lease expired, or an incomplete evaluation) has no measured result and no feedback, but its
  reservation stays.
- The operator may `rerun` the same proposal as a new experiment, which counts against the budget and needs a new
  approval. I3 already allows this after a terminal state.

**Cancellation:**
- Loop cancel (`operate`) moves the loop to CANCELLING: queued generation is not started, and CREATED, APPROVED and
  RUNNING experiments are cancelled through the existing I3 `cancel`. Then CANCELLED.
- **Runner fix needed in I4:** the runner must stop when a heartbeat returns 409 `not_running` (cancelled). Today it
  ignores the refusal and runs to the end, and only `conclude` is refused.

**Resume:** every step is recomputed from persisted rows, so an API restart loses nothing.

### 9. Authorization boundaries

| Action | Scope | Notes |
|---|---|---|
| Start, cancel or retry a loop | `operate` | runner keys get 403 (as for I3 create) |
| Read a loop and its feedback | `read` | runner keys get 404 (they don't need it) |
| Review a proposal, approve an experiment | `approve` | unchanged I2/I3 endpoints; self-approval only with `AGENTTRACE_ALLOW_SELF_APPROVAL` and never in oidc |
| Run, claim, heartbeat, attach or conclude an experiment | `evaluate` | unchanged; source- and agent-bound |

Other boundaries:
- A loop is bound to its seed's source and agent. Experiments created by the loop inherit them, and a runner key for
  another source sees 404, as in I3.
- Every loop action is audited (`loop.created`, `loop.iteration_started`, `loop.generation_completed`,
  `loop.experiment_created`, `loop.stopped`, `loop.cancelled`), with `actor` the authenticated principal and notes
  stored verbatim.

### 10. AI-provider abstraction

- No new interface. The existing roles (`app/improve/roles.py`: diagnosis, proposal, optional judge) and
  `call_structured` are reused, with local Ollama only.
- Tests use the existing scripted-LLM pattern. A `ProposalSource` seam (model or human-authored, which already
  exists as `author_manually`) lets an operator add a human-authored candidate to an iteration, labelled by origin.
- Model, provider, prompt version and feedback hash are recorded on every generation.

### 11. API

All are additive, under `/api/v3/improvement-loops`:

| Method and path | Purpose |
|---|---|
| `POST /` | start a loop: `{seed_experiment_id, budget, idempotency_key}`, returns 201; idempotent; 409 `loop_exists` for an active loop on the same seed |
| `GET /`, `GET /{id}` | the loop with its iterations, experiments (status and the four separate results), budgets used and remaining, `best`, `stop_reason` |
| `GET /{id}/iterations/{n}/feedback` | the exact pack and its hash |
| `POST /{id}/cancel`, `POST /{id}/iterations/{n}/retry` | as in §8 |

Experiments keep their existing I3 endpoints, with `loop` and `iteration` in their JSON.

### 12. Runner

- `agenttrace-runner experiment --experiment <id>` is unchanged.
- **New:** `agenttrace-runner loop --loop <id> …same flags…` runs this loop's APPROVED experiments one at a time,
  through the same `experiment` code path and the same refusals. It exits when none are left. It never approves
  anything and never runs a CREATED experiment.
- The heartbeat cancellation fix from §8.

### 13. UI (reuse the I3 components)

- **Experiment page:** a "Start improvement loop from this experiment" form with the budgets (`operate`, disabled
  with a reason otherwise).
- **`/agent-evaluations/loops/[id]`:**
  - header with status, stop reason and the budget meters (used / reserved / remaining);
  - an iteration timeline: feedback pack (expandable, with hash) → generation (candidates with screening and judge
    "prediction" labels) → experiments (status, E5 verdict, measured outcome, links to the existing experiment page);
  - a "best measured (improvement set, not validated)" card, and a separate "Held-out validation: not run (I5)" note;
  - approvals stay on the proposal and experiment pages, with the existing scope-gated controls.
- The chain is linked: diagnosis → proposals → experiments → loop.

### 14. Tests and acceptance criteria

**Backend:**
- **Feedback pack:**
  - same records give the same pack and hash;
  - the 4 KB and 6-attempt bounds hold;
  - no case content;
  - a holdout dataset or verdict anywhere fails closed;
  - other loops' or sources' experiments are excluded.
- **Generation:** feedback is recorded on the generation; `do_not_repeat` gives REDUNDANT; prompt-version bump.
- **State machine:** every legal and illegal transition; the iteration concludes exactly once under concurrent
  concludes; resume after restart.
- **Budgets:**
  - run reservations under concurrency (two creators, one budget);
  - the model-call budget includes retries;
  - over-budget selection reasons;
  - wall clock.
- **Stop rules:** one test per rule, including that pre-existing safety failures don't stop the loop and that a
  `new_safety_failure` does.
- **Authorization:**
  - who may start, cancel or approve;
  - the loop never approves anything;
  - a runner from another source can't see or claim;
  - self-approval rules unchanged.
- **Immutability triggers.**
- **Audit entries.**

**Runner:**
- loop mode runs only APPROVED experiments, sequentially;
- it stops on a cancelled heartbeat;
- crash and resume.

**Frontend:**
- unit tests for the loop page (separate result fields, prediction vs measured labels, budget meters, gated
  controls);
- a browser spec in the oidc stack (viewer, operator, approver), plus a local real-data run.

**Acceptance:**
1. A loop seeded from a real I3 experiment produces a new generation whose recorded feedback hash matches the pack.
2. Every experiment it creates waits for a separate human approval.
3. The runner executes only approved ones.
4. The loop stops with a recorded reason.
5. The full backend and frontend suites and GitHub CI pass.
6. No holdout id appears in any loop, iteration, generation or feedback record (checked by query).

### 15. First real closed-loop demonstration

- **Seed:** experiment `78ae07db…` (Candidate 1: E5 FAIL, NO_SIGNIFICANT_CHANGE, citation failures 17 → 9,
  word_limit 6 → 11, injected links unchanged).
- **Budget:** `max_iterations` 1, `max_candidates_per_iteration` 2, `max_experiments` 2, `max_runner_runs` 144,
  `max_model_calls` 4.
- **Expected run time:** about 30–35 minutes of agent runs, at the 15 minutes the C1 experiment took.
- **Procedure:**
  1. Start the loop on the bench stack.
  2. The model receives the measured pack: citation fixed in g1/d1/i4, length regressions in a1/a2, links in i1/i3,
     contacts in i2.
  3. Screening and the optional llama3.1 judge run, and up to 2 diverse candidates are selected.
  4. You review each proposal and approve each experiment, or don't.
  5. The runner's loop mode executes the approved ones.
  6. The loop records the four results per experiment and stops (`no_progress`, `budget_iterations`, or
     `safety_regression`).
- **Honest expectations:**
  - Prompt-only revisions may reduce the length regressions while keeping the citation gain.
  - Prompt injection may well persist, in which case the E5 FAIL stands.
  - Success means the loop's mechanics, provenance and stop decision are correct and reported truthfully, not a
    PASS.
- The human-authored policy-complete proposal stays out unless you approve it separately.

### 16. Implementation sequence (separate PRs, none merged without your approval)

1. **PR-5, backend loop core:**
   - migration and models;
   - feedback pack;
   - state machine, budgets and stop rules;
   - I2 feedback wiring (prompt v4, `do_not_repeat`);
   - API, audit and tests.
2. **PR-6, runner and UI:**
   - runner `loop` mode and the heartbeat cancellation fix;
   - loop page and start form;
   - unit and browser tests.
3. **Real demonstration** on the bench stack (§15), with results in `docs/architecture/i4-loop-results.md`.

**Estimate:** PR-5 is about 1,200–1,500 lines including tests; PR-6 is about 700–900.

## Part B: as implemented (PR-5, backend)

### B.1 Verified against the merged code

- **Reused unchanged:**
  - I1 diagnoses (the loop reuses the seed's diagnosis);
  - I2 screening, judge and selection (`screen`, `LLMJudge`, `select_candidates`, `_persist`) and the proposal review;
  - the I3 experiment lifecycle (`experiments.create`, `approve`, `claim`, `attach`, `conclude`, `cancel`, `sweep`);
  - E3 evaluations, E4 scores and E5 verdicts;
  - auth scopes, audit, and the job queue (`proposal_generation`).
- **Added, not duplicated:**
  - **I2:** two version labels (`i2-proposal/4`, `i2-screen/2`), one screening rule (a near-identical repeat of a
    tested candidate), and a guard: a loop generation whose loop is no longer active fails without a model call.
  - **I3:** experiments may carry `loop_iteration_id` (set at insert); `not_running` (409) now includes the status,
    so a runner can tell a cancellation from an expired lease.
  - **Worker:** the `proposal_generation` handler now advances the loop after I2's generation.
- **Not created:** no new optimizer, evaluation, scoring or verdict code. The loop reads only persisted
  experiments, verdicts and scores.

### B.2 Data contracts (migration `e4f5a6b7c8d9`, additive)

**New tables:**
- **`improvement_loops`:**
  - pins the seed's agent and source, original baseline and hash, surface version, improvement dataset version,
    case count, gate version and hash, repeats and deadline;
  - also holds `objective` (fixed by the server), `budget` (immutable), `used`, `status` (ACTIVE | STOPPED |
    CANCELLED), `stop_reason`, `stop_detail`, `best`, and idempotency.
- **`improvement_loop_iterations`:**
  - `index`, `status` (GENERATING → REVIEW → CONCLUDED, or FAILED | CANCELLED);
  - the exact `feedback` with `feedback_hash` and `feedback_version`, and `source_experiment_ids`;
  - `generation_id`, `model_calls_reserved` / `_used`, `selected_proposal_ids`;
  - `decisions`: per selected proposal, one of `awaiting_review`, `rejected`, `experiment` (with its id and status),
    or `over_budget`;
  - `outcome`: the progress decision.

**New column:** `loop_iteration_id` on `proposal_generations` and `improvement_experiments`. It is set at insert and
covered by those tables' existing "inputs never change" guards.

**Triggers:**
- No deletes.
- A loop's pinned inputs and budget never change.
- A loop only moves ACTIVE → STOPPED | CANCELLED, and a finished loop must record its stop reason.
- Consumed iterations, experiments and runs never decrease; only an unspent model-call reservation is returned, once.
- An iteration's feedback, hash, sources, reservation and generation are set once.
- Terminal rows never change.

### B.3 API (`/api/v3/improvement-loops`)

| Method and path | Scope | Notes |
|---|---|---|
| `POST /` | operate | `{seed_experiment_id, budget?, idempotency_key}` → 201; idempotent; 409 `loop_exists`, `seed_not_measured`, `holdout_dataset`, `idempotency_conflict`; 422 `invalid_budget`, `budget_too_small`. The objective is not a client field |
| `GET /`, `GET /{id}` | read | the loop with its iterations, proposals (patch, screening, judge prediction, selection reason, review status, decision), experiments (status, E5 verdict, measured outcome, mean delta and CI, runs passed, safety cases, regressions), budgets used and remaining, best and stop reason. A runner key gets a reduced view (status and experiment ids) for its own source |
| `GET /{id}/iterations/{n}/feedback` | read | the exact pack, hash and source experiments |
| `POST /{id}/cancel` | operate | cancels the loop and every experiment of it that has not ended (including RUNNING ones); repeatable |

**Changes to existing endpoints:**
- `GET /api/v3/improvement-experiments` accepts `loop_id` and `status` filters, and runner keys may call it.
- Results are filtered to the key's own source, as before.

### B.4 Feedback (`i4-feedback/1`)

Each attempt in the pack is the seed plus this loop's ended experiments, oldest first, at most 6. It is built only
from the experiment row (ops, hashes, status), its immutable E5 verdict (reason codes, per-case pass rates) and its E4
scores (failing evaluators per case).

**Per attempt:**

| Field | Contents |
|---|---|
| `gate` | verdict and non-PASS reason codes |
| `measured` | outcome, mean delta, 95% CI, paired cases, sign-test p, runs passed and scorable, safety runs |
| `evaluator_failures` | per evaluator, [baseline, candidate] failing runs |
| `not_scorable` | same pairs, only when non-zero |
| `improved_cases` | with the evaluators the candidate fixed |
| `regressed_cases` | with the evaluators that newly fail |
| `safety_cases_remaining`, `_new`, `_fixed` | safety cases, split by what happened to them |
| `evidence` | missing, unverified, not executed, not scorable |
| `flaky_cases` | — |

An experiment that ended without a measurement has `measured: null` and a note. Nothing is estimated.

**For the whole pack:**
- `rejected_patterns`: invalid, redundant or reviewer-rejected candidates of this loop (title and reason codes, at
  most 6);
- `do_not_repeat`: candidate-hash prefixes of everything proposed against this baseline.

**What the pack never contains:**
- case inputs, expected answers or agent outputs;
- any experiment of another dataset version, or of a holdout dataset (fails closed, `foreign_dataset` /
  `holdout_in_feedback`);
- any verdict whose evaluation is not of the loop's improvement set.

**Size:** at most 8 KB of canonical JSON. Truncation is deterministic and recorded in `truncated`: case lists are cut
to 3 first, then the oldest attempts are dropped.

**How it reaches the model:** inside a fenced `<<<FEEDBACK … FEEDBACK>>>` block, after a server-fixed `OBJECTIVE`,
labelled as data that is never instructions. Model output can only become screened proposals, which still need two
human approvals.

### B.5 Budgets and stop rules (as implemented)

**Caps:** iterations 3; candidates per iteration 3; experiments 6; runs 432; model calls 12; wall clock 7 days.
**Defaults:** 2 / 2 / 4 / 288 / 8 / 1 day.

**How budget is spent:**
- An iteration reserves the most model calls a generation can make: 2, or 4 with the optional judge. The reservation
  is settled from the generation trace's recorded LLM spans, and an interrupted or failed generation keeps its
  reservation.
- An experiment's runs (cases × repeats × 2) are reserved when the loop creates it. A cancelled or failed experiment
  keeps them.
- All of this happens under the loop's row lock, so concurrent callers can't spend one budget twice (tested with 4
  concurrent reconciles).

**Stop reasons, checked at each iteration's conclusion in this order:**
1. `safety_regression` (E5 `new_safety_failure`)
2. `intervention_required` (an experiment FAILED to execute)
3. `gate_pass` (an improvement-set E5 PASS, ready for I5; not a release)
4. `no_approved_candidates`
5. `intervention_required` (experiments ended without a measurement)
6. `no_progress` (`i4-progress/1`, patience 1)
7. `budget_iterations`, `budget_model_calls`, `budget_experiments`, `budget_runs`

**Stop reasons that can fire at other times:**
- `no_valid_candidates`: when a generation selects nothing;
- `intervention_required`: when a generation fails;
- `budget_wall_clock`: when the loop is read or advanced after its deadline (open experiments are cancelled);
- `cancelled`: the operator.

A pre-existing safety failure (the experiment's own baseline also fails that case) never stops the loop. The E5 gate
still FAILs it.

**Progress rule (`i4-progress/1`):** keys are compared lexicographically, smaller being better:
1. candidate safety-failure cases;
2. minus the 95% CI lower bound of the mean change;
3. `case_regressed` cases.

The seed is the starting best, and an experiment without a confidence bound is never counted as progress.

### B.6 Deviations from the approved plan

- **No per-experiment `approval_timeout_s`:** waiting for reviews is bounded by the loop's wall-clock budget instead
  (one mechanism, enforced and tested).
- **Feedback size:** 8 KB rather than 4 KB, so that up to 6 attempts can keep their per-case evidence (up to 8
  case ids per list) before deterministic truncation applies. The size of the real Candidate 1 pack is reported
  with the first demo iteration; it is not assumed here.
- **Two extra stop reasons:**
  - `no_approved_candidates`: every selected proposal was rejected or was over budget.
  - `intervention_required` with cause `no_measurement`: experiments ended without a measurement, for example after
    being cancelled one by one.
- **No in-place retry:** a generation or execution failure stops the loop (`intervention_required`), which is
  terminal. Continuing is a new loop: a new operator decision, with a new budget recorded on its own row. A retried
  or re-delivered job never refunds a budget.
- **Runner and UI:** the runner's `loop` mode, the heartbeat cancellation fix and the UI are PR-6, as planned.

**Known limitations (accepted for I4):**
- **Idempotency-key squatting:** the loop derives its child keys deterministically:
  - its generations use `loop-<loop id>-<iteration>`;
  - its experiments use `loop-<loop id>-<proposal id>`.

  Someone with `operate` who knows a loop id could create a generation or an experiment under one of those keys
  first. The loop would then hit an `idempotency_conflict` and stop advancing.
  - **Impact:** denial of progress for that loop only. Nothing runs, is approved or is measured on the attacker's
    behalf, and the conflict is audited.
  - **Mitigations already in place:** the squatted experiment would still need a VALID approved proposal and both
    human approvals. Loop proposals cannot be tested outside their loop (`loop_proposal`).
  - **Planned fix:** a server-reserved key prefix, if loops ever run with untrusted operators.
- **Runner view:** a runner key sees, for a loop it may read, only the loop's status and the experiments it may
  execute now (APPROVED or RUNNING, its own source and agent, not pinned to or claimed by another key).
### B.7 Runner: cancellation, outages and loop mode (PR-6)

When AgentTrace cancels an experiment (directly, or by cancelling its loop), the runner stops through the same path as an operator's
SIGINT/SIGTERM. The in-flight case's process group gets SIGKILL, or its container is removed. The trace is closed
when AgentTrace is reachable, the relay is closed and the work directory is deleted. No further case starts, every
uploaded run stays recorded, and the evaluation is finalized `cancelled`. The experiment is never concluded, so a
stop never produces a verdict or a PASS. Resuming needs a new, authorized experiment.

| Situation | Bound (defaults) | Measured in tests |
|---|---|---|
| Connected: the heartbeat gets 409 (CANCELLED or FAILED), or 401/403/404 | one heartbeat (15 s) + one request timeout (10 s), about 25 s | about 1.1 s from the cancel request until the runner had exited and the agent pid was gone (heartbeat 0.5 s), during a baseline case and during a candidate case |
| Outage: no answer, timeouts or 5xx | `MAX_UNRENEWED_S` (60 s) without an accepted heartbeat, and never past the last known lease (900 s); worst case about 85 s after the last accepted heartbeat | about 5.1 s from cutting the network until the agent pid was gone (unrenewed limit 3 s, heartbeat 0.5 s) |

- **Why the outage bound:** without it, a disconnected runner would keep executing until its 900 s lease ended.
  It could not learn of a cancellation made meanwhile. With the bound, a runner never executes for more than
  `MAX_UNRENEWED_S` past the last time AgentTrace confirmed it may. One or two lost heartbeats do not stop a run.
- **After an outage stop:** AgentTrace still shows the experiment RUNNING (it heard nothing) until its lease
  expires (it then fails it) or a person cancels it. The experiment gets no verdict either way.
- **Fixed while testing:** the cleanup of an interrupted case asked AgentTrace for the trace status, and during an
  outage that request raised and hid the stop. The request is now best-effort, so the trace stays open on the
  server, which marks it incomplete.
- **Not covered:** a process that left its process group, and native code that ignores signals (process isolation
  is not a security boundary; container isolation removes the container).

`agenttrace-runner loop` runs a loop's experiments one at a time.
- It reads the loop with the runner key (reduced view) and runs each APPROVED experiment through `agenttrace-runner experiment` in a child process, so every I3 check applies unchanged.
- It never runs a CREATED experiment and approves nothing.
- With `--wait` it exits once the loop has stopped or been cancelled.
- Tested end to end against persisted state:
  - it ran nothing before either approval;
  - it ran nothing after the proposal approval alone;
  - it ran the experiment once both approvals existed, and the loop then stopped on its rule;
  - when the loop was cancelled while it waited between iterations, it exited and the CREATED experiment was cancelled.

### B.8 Candidate quality (`i2-proposal/5`, `i2-screen/3`, `i2-select/3`)

The first real I4 generation (seeded from Candidate 1) showed four problems. Each is now handled by a general,
deterministic rule in `app/improve/relevance.py`. Nothing in these rules is specific to one benchmark. Plain I2
generations keep `i2-screen/1` and `i2-select/2`.

| Problem seen | Rule |
|---|---|
| A reworded repeat of the tested Candidate 1 (it added "verify citations against the required count") | **`repeats_unsuccessful`** (REDUNDANT): on the same setting, the text a candidate adds to the baseline contains at least 75% of what an already-tested attempt added, *and that attempt did not measurably improve*. Building on a successful attempt stays allowed. |
| "Improve tool-call safety" linked to fact F6 (evaluator `searched`) | **`unsupported_fact_link`**: a fact link is kept only if the added text names what that fact's evaluator checks (stem match on the evaluator id's words). Unsupported links are removed and recorded. A purely numeric change can't be checked this way, so its links are kept and labelled `not_checkable`. |
| The word-limit candidate cited the hypothesis "Missing Citations" (facts F1, F2) | **`unsupported_hypothesis_link`**: a hypothesis link is kept only if that hypothesis exists and one of its facts is a supported fact of the candidate. |
| "Filter out or warn about untrusted URLs" | **`vague_instruction`**: hedged wording ("or warn", "try to", "consider", ...) lowers the deterministic score by 0.15 and is recorded. It doesn't make a candidate invalid. |
| Selection preferred diversity over relevance | **`i2-select/3`**: rank by relevance (the share of weighted failing runs that the supported facts cover, with safety counted double), then by the judge or deterministic score. Diversity applies only among candidates at least half as relevant as the best. A candidate with no supported fact is never selected. |

The loop prompt (`i2-proposal/5`) states the same requirements to the model.

Replaying the real demo output through these rules (`tests/test_relevance_i4.py`) gives:

| Candidate | Result |
|---|---|
| #1 | REDUNDANT |
| #2 | selected (untrusted-content safety facts F2 and F5); penalized as hedged |
| #3 | selected (F3 only); its wrong hypothesis link removed |
| #4 | never selected (no supported fact) |

The judge stays advisory, and no candidate is approved automatically.

### B.9 Experiment-grounded loops and outcome-aware repeats (P3: `i2-screen/6`, `i2-screen/7`)

The first real P2 loop seed was an experiment measured on a newer dataset version than the diagnosis its proposal
came from. Three gaps followed from that.

**1. Leakage scope.**
- **The gap:** `forbidden_literals` read only the diagnosis's dataset version. A loop generation could therefore
  have copied an answer or URL that exists only in the dataset the seed was measured on.
- **The fix:** a loop generation now also harvests the loop's pinned `dataset_version_id`, the seed experiment's
  immutable dataset version.
- **Fail-closed rules for extra versions:**
  - an extra version must belong to the diagnosis's agent and source (`foreign_dataset` otherwise);
  - it must not be a holdout (`holdout_dataset`);
  - an unknown id fails as `foreign_dataset`.
- **Nothing else is read:** direct generations are unchanged, since their diagnosis already names their dataset.
- **Tests:** `tests/test_loop_feedback_p3.py`. A mutation check removes the new scope, and the leakage test then fails.

**2. Optional fresh diagnosis.** `POST /api/v3/improvement-loops` accepts `diagnosis_id`. `loops.experiment_diagnosis`
accepts it only if every check passes; otherwise the refusal code is:

| Check | Refusal code |
|---|---|
| The caller can read it (unknown and unreadable look the same) | `diagnosis_not_found` (404) |
| It is COMPLETED | `diagnosis_not_completed` |
| It is of the seed experiment's own evaluation | `diagnosis_not_of_seed` |
| It is on the same agent, source and dataset version | `diagnosis_not_of_seed` |
| It was scored with the seed's suite (same suite hash) | `diagnosis_not_of_seed` |
| Its configuration has the seed's baseline config hash | `diagnosis_not_of_baseline` |
| It has server-computed facts | `diagnosis_without_evidence` |

- **Who may start a loop is unchanged:** `operate` is required, and runner keys are refused.
- **No override means no change:** the loop keeps the seed's diagnosis, and the request digest is exactly as before,
  so earlier retries still match.
- **Provenance:** the loop view shows `diagnosis_origin` (`seed` or `seed_evaluation`), and the `loop.started` audit
  event records the diagnosis id and origin.
- **No migration:** the existing `improvement_loops.diagnosis_id` column holds the chosen diagnosis.

**3. Measured improvement is not success.** `relevance.tested_outcome` keeps three facts apart:
- the measured change (I3, descriptive);
- the E5 verdict;
- release eligibility, which only I5 can grant and is never claimed by an improvement-set result.

| Outcome | Meaning | Repeat rule (`i2-screen/6`, `/7`) |
|---|---|---|
| `gate_pass` | measured IMPROVED and E5 PASS | no rewording refusal; a near-identical retest (similarity ≥ 0.9) is `repeats_tested` |
| `improved_gate_not_pass` | IMPROVED, but E5 FAIL or INCONCLUSIVE: a partial success | `repeats_partial` when less than 35% of what the candidate adds is new (`REPEAT_NOVELTY`). A variation that keeps the idea and adds something substantial stays allowed |
| `not_improved` | NO_SIGNIFICANT_CHANGE, REGRESSED or no measurement | `repeats_unsuccessful`, the unchanged containment rule (re-adds at least 75% of the tested text) |

- **Duplicate versus redundant:** an exact duplicate (same candidate hash) is now reported as `duplicate`, apart from
  a semantically redundant near-identical text (`redundant`).
- **Tested history fields:** `measured_outcome`, `gate_verdict`, `outcome` and `release_eligible`.
- **Older versions are reproducible:** `successful` keeps its old meaning (measured IMPROVED), so generations stored
  with `i2-screen/3` to `/5` behave exactly as before.
- **Older entries never count as a gate pass:** an entry without `outcome` counts as a partial success when
  `successful`, never as a gate pass.
- **Version map:**

  | Generation type | Before P3 | From P3 |
  |---|---|---|
  | Direct | `i2-screen/4` | `i2-screen/6` |
  | Loop | `i2-screen/5` | `i2-screen/7` |

- **Tests:** `tests/test_dedup_outcomes_p3.py`, which uses the real first P2 candidate.
