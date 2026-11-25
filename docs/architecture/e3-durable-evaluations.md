# E3: durable evaluations

Branch `feat/e3-durable-evaluations`, stacked on `feat/e2-versioned-datasets` (E2). It records what an authenticated
runner executed against a server dataset version. It doesn't judge it: no score, pass rate or verdict is computed on
the server (E4 and E5).

## Records

**`agent_evaluations`**: one evaluation, created and owned by one runner key.

- **Server-verified:**
  - `runner_key_id` (the authenticated key);
  - the dataset version (id, number, content hash, which must match what the runner holds);
  - the configurations, with their hashes recomputed from their content;
  - `expected_runs` (configurations × cases × repeats).
- **Runner-reported, labelled as such:** `runner` (versions, platform, isolation) and `git` (repository, sha, ref,
  base sha, pull request, CI run id).
- **Identity:** `(runner_key_id, idempotency_key)` is unique.
  - A retried creation with the same request returns the same evaluation (200, `created: false`). This is how a
    restarted runner resumes.
  - The same key with different content is a 409 `idempotency_conflict`.
- **Lifecycle:** `running` → `completed` | `incomplete` | `abandoned`. See below.

**`agent_eval_runs`**: one row per (configuration, case, repeat).

- **`reported`:** the runner's `RunResult` exactly as uploaded. These are runner and agent claims, including the
  runner's own local pass or fail.
- **Server verification:** `verification`, `verification_reasons`, and the trace and telemetry status it was
  checked against.
- **Uniqueness:** one row per slot, and one run per trace across all evaluations.
- **What the server changes in a record:** only one thing. PostgreSQL JSON can't store U+0000, and agent output can
  contain it (CI found this on Linux, where a probe agent returns a process command line). Each U+0000 is replaced
  with U+FFFD and the count is written under the reserved key `reported._server`, which a runner may not send itself
  (422). The record is never lost, and identical retries stay idempotent.

**Triggers (append-only):**
- an evaluation's identity columns never change, and a closed evaluation never changes at all;
- an accepted run's record never changes (only the server's verification columns may be refreshed, while the
  evaluation is running);
- neither table allows DELETE.

## API (`/api/v3/evaluations`)

| Call | Who | Notes |
|---|---|---|
| `POST /` | runner key (`evaluate`) | 201 new; 200 resume; 404 dataset not readable by this key; 409 hash or idempotency conflict |
| `PUT /{id}/runs/{config}/{case}/{repeat}` | the owning runner key | 201 accepted; 200 identical; 409 conflict, foreign trace, trace reused, or evaluation closed; 422 invalid slot or record |
| `POST /{id}/heartbeat` | the owning runner key | extends the 10-minute lease |
| `POST /{id}/finalize` | the owning runner key | idempotent; the server decides completed or incomplete |
| `GET /`, `GET /{id}`, `GET /{id}/runs` | `read` (people, service keys): all. Runner keys: their own only | for the future dashboard |

People, SDK keys and service keys can't write: writes need `evaluate`, which only runner keys hold. Another runner
key's evaluation is a 404, exactly like a missing one, and an attempt to write to it is audited.

## What is verified, and how

1. **The trace belongs to this runner key.** An executed run must name a trace whose `owner_key_id` is the
   uploading key (set at ingest by S1.2 when the relay created it). Its source must be one of the key's sources, and
   its agent must be the evaluation's agent.
   - A missing trace, another key's trace in the same source, and another agent's trace all get the same 409
     `foreign_trace`, which is audited.
   - A trace already used by any run is refused (`trace_already_recorded`).
   - A `refused` run must not name a trace.
2. **The evidence is complete (AD-16).** `verified_complete` requires all of:
   - the runner reports `completed`;
   - the trace is terminal;
   - its `telemetry_status` is `complete`;
   - the runner flagged no evidence problem (`delivery_failed`, `relay_violation`, `relay_delivery_incomplete`,
     `evidence_mismatch`).

   Anything else is `evidence_incomplete`, with reasons. A refused run is `not_executed`.
3. **Re-verification at finalization.** A trace may still have been open when its run was uploaded, or its telemetry
   may have changed through late events or a gap report. Finalization re-checks every run's trace. Only the server's
   verification columns change.
4. **Finalization: execution and evidence are separate.**
   - **`status` is execution accounting only.** `completed` means the runner reported `completed` and every
     expected (configuration, case, repeat) has a record. Failed, refused and trace-less runs count as
     records. Otherwise the evaluation is `incomplete`, with the reasons: runner cancelled or aborted, or N of M runs
     not recorded.
   - **`summary.evidence` is the evidence:**
     - `scorable_runs` (verified: the only runs a later evaluator, E4, may score);
     - `unverified_runs`, `not_executed_runs`, `missing_runs`;
     - a status of `all_verified`, `partially_verified` or `none_verified`.

     `summary.per_config` gives the same counts per configuration. A completed evaluation can therefore hold
     unverified runs, and they are never counted as successes.
   - The counts are frozen in `summary`.
   - **A run with no trace** (its telemetry never arrived, for example after HTTP 429 from ingest) is recorded with
     reasons `runner reported failed` and `no trace`. It is never refused or discarded, and never verified.
5. **Abandonment.** A running evaluation with no upload or heartbeat for 10 minutes becomes `abandoned` (the runner
   crashed or lost the network). This is applied lazily, in its own transaction, before any evaluation request.
   No background job is needed. An abandoned evaluation accepts nothing more, and its idempotency key can't reopen it.

## The runner

`--dataset <id>[@<version>]` (in place of `--cases`) does the following:

1. Fetches the version through the key's dataset access, and **checks its content hash locally**.
2. Requires every configuration to run the dataset's agent.
3. Creates or resumes the evaluation (`--idempotency-key`, printed so it can be reused), with the Git context from
   flags or the GitHub Actions `GITHUB_*` variables.
4. Skips runs the server already accepted (resume).
5. Uploads each `RunResult` as soon as it exists:
   - bounded retries on transport errors, 429 and 5xx;
   - a lost response is resolved by the identical retry returning 200;
   - 401 and 409 are not retried.
6. Sends a heartbeat every 60 s while it runs.
7. Always finalizes: `completed`, `cancelled` (SIGINT or SIGTERM), or `aborted` (the key was refused, or an unexpected
   error).

**The local advisory comparison** (runner only, never sent to the server) runs only when both configurations'
local results cover the same cases. After a resume, or an abort mid-run, they don't: the runner then writes no
`comparison.json`, prints no advisory decision, and records why in `manifest.json`.

A result that can't be uploaded stays in `--out` and is listed in `manifest.json` (`server_evaluation`). The server
then counts that run as missing, so the evaluation is `incomplete`. Only the supervisor talks to these endpoints.
Agent processes still see only the loopback relay with a per-case token (E1). `--cases` (a local file) is unchanged
and records no server evaluation.

## Audit

`evaluation.created`, `evaluation.finalized` and `evaluation.abandoned` (actor `system`).
`evaluation.upload_refused` covers:
- `foreign_evaluation`
- `foreign_trace`
- `trace_reused`
- `run_conflict`
- `idempotency_conflict`

Refusals are written in their own transaction. Details hold ids, counts and slot names: never keys, payloads or
outputs.

## Migration `a60f686160d0`

Additive: two tables, named constraints, two trigger functions. Upgrade, downgrade and re-upgrade on a disposable copy
of the dev database kept the data hash identical, and `alembic check` was clean. The dev database was not migrated.

## Validation

| Check | Result |
|---|---|
| Backend `pytest -m "not ollama"` (includes the runner suites) | **712 passed**, 6 deselected |
| New: `test_evaluations_e3.py` · `test_runner_e3.py` | 19 · 17 passed |
| ruff · mypy · `alembic check` | clean · clean (134 files) · no changes |
| Frontend (unchanged by E3): Vitest, typecheck, lint | 83 passed · pass · pass |
| Migration round trip on a dev-database copy | data hash identical through upgrade, downgrade (below E2) and re-upgrade |
| Dedicated TLS smoke on this branch's images | 10/10 |

The adversarial tests cover:
- **Ownership and access:** foreign traces (another key, another agent, missing), trace reuse within and across
  evaluations, another runner's evaluation (read, write, heartbeat, finalize: all 404, writes audited), people, SDK
  and service keys refused, a revoked key, a dataset outside the key's sources, hash and configuration-hash
  mismatches.
- **Integrity:** identical vs conflicting uploads, 8 concurrent creations and 8 concurrent uploads (identical and
  conflicting), the append-only triggers.
- **Evidence:** telemetry gaps, open traces re-verified at finalization, runner-flagged delivery problems, trace-less
  runs (HTTP 429), and completion with partially verified evidence.
- **Lifecycle and the runner:** cancellation, lease expiry (abandoned, can't be resumed), SIGKILL of the runner
  during the baseline and during the candidate with a resume (nothing duplicated, overwritten or reattributed), a
  real per-key ingest quota producing 429, upload retry rules, and refusals before anything runs.

**Live TLS run.** The dedicated stack (nginx TLS edge, oidc mode, dedicated profile, default ingest quota) ran this
branch's images. The runner ran in a container on the edge network, under a runner key, with GitHub Actions context.
The dataset was 4 synthetic sample cases × 2 configurations × 3 repeats = 24 runs per evaluation. The repository's
sample file has a fifth case that asks for a `live` tool, which E2 refuses at upload.

| Scenario | Outcome |
|---|---|
| A: uninterrupted | exit 0, 24/24 accepted; server `completed`, evidence `all_verified` (24 scorable) |
| B: SIGKILL during the baseline (5 accepted), then resume | 5 skipped, 19 accepted; `completed`, 24 unique slots and traces; the 5 earlier runs unchanged; no local comparison (reason recorded) |
| C: SIGKILL during the candidate (16 accepted), then resume | 16 skipped, 8 accepted; `completed`, all verified; the 16 earlier runs unchanged; a third run with the same key refused (already completed) |
| D: uploads with the runner key | identical retry 200; conflicting 409; reused trace 409; unknown trace 409; a failed run without a trace 201 (unverified); finalized `incomplete` (2 of 4 missing), evidence `partially_verified` |
| Secrets | neither key in any container log or runner output |

An earlier live attempt ran under the smoke override's 50 events/minute quota. Relay batches got HTTP 429 and those
runs had no trace. The server then refused to record them, which lost evidence. That was fixed: they are now kept as
unverified runs (`no trace`). The same attempt exposed a runner crash in the local comparison after a resume, also
fixed. Both have regression tests.

## Limits (E3 by design, or deferred)

- **No judgement:** no scores, pass rates, comparisons or verdicts on the server (E4 and E5). The runner's local
  advisory comparison still exists, in `--out` only.
- **No UI** for evaluations yet. The read APIs exist for the dashboard (E5).
- **Durable evaluations need a runner key.** In `local` auth mode they're refused (`runner_key_required`).
- **Deployment (separate issue):** recreating the API container behind the dedicated nginx edge leaves the edge
  answering 502 until it is restarted, because nginx resolves the upstream only at startup. This was seen during
  the live run. It is tracked on its own (issue #18) and not changed here.
- **The lease is fixed at 10 minutes,** and is extended by uploads and the 60 s heartbeat.
- **Git context is a runner claim.** The server doesn't contact GitHub.
- **What "verified" covers:** a `verified_complete` run proves the trace is the runner key's own, terminal, and
  without known telemetry gaps. As with AD-16, it can't prove that an agent reported every action it took.
