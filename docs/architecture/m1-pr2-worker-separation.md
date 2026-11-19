# M1 PR 2: background worker separation

Status: **implemented** on branch `feat/m1-pr2-worker-separation` (based on `main` @ `5d2332c`). Committed locally,
not pushed, not merged, pending review. Date: 2026-11-19. This document supersedes the PR-2 section of
`m1-implementation-plan.md`.

## 1. What changed

| Area | Change |
|---|---|
| `backend/app/worker_main.py` (new) | separate worker process: `python -m app.worker_main [--lanes interactive,batch] [--concurrency N]`. Refuses to start when the database is unreachable (exit 3) or its schema isn't at this code's migration head (exit 2). SIGTERM/SIGINT drain; a second signal exits at once (130); exit 1 = it ended with hung jobs |
| `scripts/run_worker.sh` (new) | development launcher (does not run migrations) |
| `backend/app/execution/worker.py` | per-process in-flight leases; ownership-checked completion; heartbeat renews only running jobs and detects lost leases; drain with cooperative cancellation; lease release only after the handler stopped; optional maximum runtime; hung-job reporting; registry heartbeat; `lanes`, `concurrency`, `mode`, `on_hung` options |
| `backend/app/execution/jobs.py` | `ClaimedJob.attempt`; `complete(..., owner=)` returns whether it applied; `heartbeat(..., owned=)` returns the renewed ids; `release()`; `queue_depth()`; **database clock everywhere** (previously renewal and expiry used the host clock) |
| `backend/app/execution/ownership.py` (new) | `JobLease`, `current_lease`, `ensure_owner(session)`, `check_cancelled()`, `JobAbandoned` |
| `backend/app/execution/worker_registry.py` (new) | register, heartbeat, stopping, stopped, list workers |
| `backend/app/core/migrations.py` (new) | `schema_status(engine)`: current, behind, unknown_revision, unversioned, multiple_heads or error |
| `backend/app/api/routes_system.py` | `/api/ready`: `checks.migrations`, `checks.worker` (from the registry, per lane; `worker_id` kept for compatibility), `checks.queue`, `can_process_jobs`; **503 when the schema isn't current**. `/api/health` unchanged |
| `backend/app/main.py` | `build_worker(factory, **options)`; the lifespan drains the in-process worker |
| `backend/app/core/config.py` | `worker_shutdown_grace_s` (30), `worker_cancel_grace_s` (10), `worker_max_job_runtime_s` (None) |
| Migration `d3e8b52f7a10` (additive) | new table `worker_instances` (`pk_worker_instances`, `ix_worker_instances_heartbeat`). Nothing else is touched |
| Handlers | `ensure_owner` guards at result-commit points (§3). No behaviour change outside a worker-claimed job |

Unchanged: job kinds, handler and interrupt-handler maps, the `jobs` table, V3 auto-resume, V1/V2 interruption
semantics, ingest and AD-16 trust, policies, evaluations, experiments, the registry and promotion. No frontend
change (the sidebar's "Background worker" dot now reflects registry liveness, through the existing `worker.ok` field).

## 2. Ownership and recovery semantics

**Processing is at least once, with guarded completion. It is not exactly once.**

- **Ownership token.** A claim increments `jobs.attempts`. (job id, worker id, attempt) is the fencing token. Only
  the current owner can complete a queue entry: `jobs.complete(owner=...)` updates nothing for anyone else and
  returns `False`, which is logged as "stale completion discarded".
- **Leases** are set, renewed and expired on the database clock (`now()`), so hosts with skewed clocks agree. The
  heartbeat (every lease/3) renews **only the jobs this process is running**, checked by attempt.
- **Lost lease.** If a renewal fails (recovery took the job), the job's cancel flag is set with reason
  `ownership_lost`. Its next guard raises `JobAbandoned`, and the worker never completes the queue entry or
  releases it.
- **Guards.** `ensure_owner(session)` share-locks the job row (`FOR SHARE`) and checks the token inside the
  transaction that commits a result. Recovery locks the same row, so it can't interleave with a guarded commit.
  `JobAbandoned` is a `BaseException`, so handlers' `except Exception` blocks (which record their *own* failures)
  can't swallow it and write a stale failure.
- **Recovery** is unchanged. An expired lease's queue entry becomes FAILED, and the kind's interrupt handler runs:
  - V1/V2 targets are marked FAILED/interrupted with partial traces kept;
  - `v3_optimize` re-queues, up to 3 attempts, and resumes from persisted per-case results.
- **Outside a claimed job** (direct calls, tests, synchronous API paths) there is no lease, and the guards do
  nothing.

## 3. Guarded commit points, and where stale side effects remain possible

| Handler | Guarded (refused when not the owner) | Not fenced (possible from a stale execution until its next guard or process exit) |
|---|---|---|
| `execution` | the PENDING→RUNNING claim; the final execution status/output | trace spans and the trace header written by the tracer (idempotent span store; on recovery the trace is closed as interrupted) |
| `eval_run` | each case's score insert (idempotent `ON CONFLICT DO NOTHING` on run+case) and progress; the circuit-breaker stop; finalization | the case's execution (an `execution` row and trace) and the JSON results export file |
| `experiment` | finalization and the circuit-breaker message | the two eval runs (guarded as above) |
| `diagnosis` | the report and final status | investigator trace spans |
| `replay` | the comparison and final status | the replay execution (guarded as `execution`) |
| `autopilot` (V2) | every optimizer stage that goes through `_job()` (status, decision, recommendation, release record); `RunContext.check()`; the final status | stage events and progress written outside `_job()`; candidate and case-result rows created between checks |
| `v3_optimize` | `_checkpoint` before every case run; each case-result insert (idempotent; ownership only, so a measured result is kept while still the owner); the decision transaction (registered version, release decision, recommendation); the failed and cancelled endings | case-run sandbox traces; events; candidate rows (idempotent) |

So a stale execution can still add **evidence-type rows** (trace spans, events, an orphan sandbox trace), never a
final outcome, decision or release record. Promotion is never automatic and is unaffected.

**Background tool threads (research agent).** Research-agent tools run in a shared thread pool with a per-tool
timeout (`execution/tools.py`). When a tool times out, its thread can keep running after the handler has returned,
and even after its lease was released for recovery. Those tools only read the in-memory corpus. At worst, such a
thread adds retrieval **spans** to the original, interrupted trace (the span store accepts new span inserts). It
can't write a status, score, decision or release record, and a re-run of the work always gets a new trace. Fencing
the tracer itself is out of scope for this PR.

## 4. Graceful shutdown

1. **Stop claiming** immediately. The registry row gets `stopping_at`, and readiness stops counting the worker.
2. **Grace period** (`worker_shutdown_grace_s`, default 30 s). Running jobs may finish normally, and the heartbeat
   keeps renewing their leases.
3. **Cooperative cancellation.** Remaining jobs get their cancel flag (reason `shutdown`); they stop at their next
   guard or `check_cancelled()`. When a handler **has returned**, its lease is released (expired on the database
   clock) and recovery runs at once, instead of after the 60 s lease. V3 optimizations therefore re-queue with
   their measured results.
4. **Hung jobs.** After `worker_cancel_grace_s` (default 10 s), jobs still running are reported as hung, and their
   leases are **not released**. The heartbeat keeps renewing them while the process lives, so no other worker can
   take them over while they might still write.
   - The separate worker process then exits (`os._exit(1)`), which ends those threads. Their leases expire within
     `job_lease_s`, and normal recovery applies.
   - The in-process worker logs the hung jobs; the API process exits as part of its own shutdown.
5. A **second SIGTERM/SIGINT** exits immediately. Leases are not released, and expire normally.

**Maximum runtime** (optional, `worker_max_job_runtime_s`): past it, cooperative cancellation is requested and the
lease is still renewed. A job that stops is released and recovered. One that ignores cancellation for
`worker_cancel_grace_s` is hung; a separate worker then shuts itself down (step 4), while the in-process worker only
reports it.

**When a process must be terminated before safe recovery can occur:**
- **Uncooperative handlers** (blocking I/O without a guard, such as a long model call), until their next guard;
- **native code that ignores Python-level signals**;
- **hung jobs in the in-process worker** while the API keeps running (only possible with the maximum runtime set).

In each case recovery waits until the process is gone and its lease has expired. That is deliberate.

## 5. Readiness

`GET /api/ready`:
- `ready`: database reachable **and** schema at this code's head. Otherwise **503**. Liveness stays `/api/health`.
- `checks.migrations`: `{ok, state, current, head}`.
- `checks.worker`:
  - `{ok, worker_id, in_process, lanes: {interactive: n, batch: n}, workers: [...]}`;
  - `ok` = every lane has at least one alive, accepting worker (heartbeat within `job_lease_s`, not stopping);
  - each worker lists its in-flight and hung jobs.
- `checks.queue`: pending, running and oldest pending age per lane.
- `can_process_jobs` = `ready` and `checks.worker.ok`. Worker absence doesn't make the API unready: history stays
  readable, and new work waits in the queue.

## 6. Local development and deployment

- **Default (unchanged):** `./scripts/run_backend.sh` runs migrations and starts the API with the in-process worker.
  - New: on Ctrl-C a running job gets up to 30 s to finish, then is cancelled cooperatively. A second Ctrl-C forces
    exit, as before.
- **Separate:** `AGENTTRACE_WORKER_ENABLED=false ./scripts/run_backend.sh` plus `./scripts/run_worker.sh` (or
  `--lanes batch` for a dedicated batch worker). Both together are safe, since claims are exclusive.
- **Deployment requirements (containers are PR 3):**
  - one image with two commands;
  - run `alembic upgrade head` once before starting workers, since they refuse an outdated schema;
  - the orchestrator's termination grace period must be at least `worker_shutdown_grace_s + worker_cancel_grace_s`;
  - each worker process holds about (lanes × concurrency) + 1 database connections at a time;
  - the worker loads retrieval models on first use, so API and worker together hold two copies;
  - on a 16 GB machine keep one batch worker.

## 7. Coupling with the next security milestones

- **Per-key source binding:** ingest and AD-16 trust stay in the API process. The worker never derives trust from
  job data. If posthoc evaluation moves onto the queue, trust must come from the trace's server-side provenance
  (`server_owned`), never from a job field.
- **Runner authentication:** uploaded runner results will likely become a job kind. The API authenticates the token
  and stores the key id and workspace on the target row; tokens never reach the worker. The worker holds only
  database credentials. Separate least-privilege database roles for API and worker come later.
- **Tenant isolation:** `jobs` will need `workspace_id` (M3). Handlers already run under a per-job context
  (`current_lease`), which is the hook for setting a tenant context (e.g. PostgreSQL RLS) per job.
  `worker_instances` is infrastructure, not tenant data.

## 8. Remaining risks and limitations (summary)

- **At least once.**
  - A recovered job's work can run again: repeated model calls and sandbox runs.
  - Duplicate results are prevented only where unique constraints exist (evaluation case scores, optimizer case
    results, candidates).
  - Evidence-type rows from a stale execution (§3) are not fenced.
- **Guard granularity.** A handler stops only at its next guard or `check_cancelled()`, so a long blocking step
  (one model call, one sandbox case) finishes before it notices. Shutdown can therefore take up to
  grace + cancel grace.
- **Hung jobs.**
  - A hung job's lease is never released while its process lives, so recovery waits for the process to exit and
    the lease (60 s) to expire.
  - In the in-process worker a hung job (only with the maximum runtime set) is reported, not ended, until the API
    process exits.
  - The second-signal and hung exits use `os._exit`: no further cleanup, by design.
- **Registry rows** are operational metadata. A failed registry write is logged and never stops job processing,
  so readiness can briefly under-report a live worker.
- **Readiness** returns 503 for any schema that isn't current, including a database migrated *ahead* of the running
  code (`unknown_revision`), e.g. during a rolling deploy. That is deliberate.

## 9. Local vs CI execution

- **Local:** macOS arm64, PostgreSQL 16 in Docker on port 5433, spawn-based subprocesses; the live checks in §11
  used `scripts/run_backend.sh` / `run_worker.sh` against disposable copies of the dev database.
- **CI:** Linux (`ubuntu-24.04`), the PostgreSQL 16 service container on port 5432, Python 3.12, CPU-only torch.
  - The worker-process tests run in the existing backend test job (`pytest -m "not ollama"`). They start real
    `python -m app.worker_main` processes against the CI test database, and create and drop their own disposable
    database for the schema guard. They need `CREATE DATABASE` rights (the CI role owns the server).
  - Their presence and timings are visible in the uploaded `backend-pytest-junit` artifact.
- **Not in CI:**
  - the live `run_backend.sh` / `run_worker.sh` checks;
  - real-model tests;
  - Playwright;
  - SIGKILL of a separate worker mid-job.

## 10. CI finding: responses were sent before their transaction committed (fixed in this PR)

**Symptom.** The first two CI runs of this PR each failed one *different* runner test on Linux, with identical
timings to passing runs:
- run `44442235414`: `test_sample_suite_with_repeats_flags_the_unsafe_candidate`. A repeat was not scorable, so
  the "stable regression" reason was missing;
- run `44448455912`: `test_sleeping_child_is_killed_at_the_deadline_and_trace_closed`. The runner's terminal event
  was accepted, yet the immediate read returned 404.

**Cause (pre-existing, not introduced by the worker changes).**
- `get_db` commits in a `yield` dependency's teardown. With the pinned FastAPI 0.162.4, that teardown runs **after
  the response is sent**, which was measured on a real uvicorn server with a 0.5 s teardown.
- So `POST /api/v3/ingest` returned 202 before its data committed. A client that read straight back (the runner's
  `_trace_status` / `_read_back`; the Playground after `POST /executions`) could miss its own write.
- Worse, a commit that failed after the endpoint returned still produced **202** (measured: 202 vs 500).

**Fix.** Every route now uses `Depends(get_db, scope="function")` (66 uses). The commit runs when the endpoint
returns, before the response. A commit failure becomes a 500 and is never reported as success. Response bodies and
status codes are otherwise unchanged.

**Tests** (`tests/test_api_commit_order.py`; all 3 fail with the old form and pass with the fix):
- every database route uses function scope;
- with a deliberately slowed commit, ingested data is readable the moment the response arrives;
- a failing commit returns 500, and nothing is stored.

**Seen once locally, not caused by this PR:** `test_autopilot_flow.py::test_full_autopilot_journey` returned
COMPLETED instead of AWAITING_REVIEW in one full local run. The V2 promotion policy's latency gate (p50 latency
+50% maximum) compares millisecond-long scripted executions, so system load can flip it. It passed 3/3 alone with
and without the fix, in the real file order, and in every other run. The gate and the test are unchanged.

## 11. Validation (actual results, 2026-11-19, macOS arm64, Python 3.12.12)

| Check | Result |
|---|---|
| `pytest -m "not ollama"` (full backend suite) | **380 passed, 6 deselected, 0 skipped, 0 failed** (11 min). 362 pre-existing + 18 new in `tests/test_worker_separation.py` |
| `tests/test_worker_separation.py` repeated | 5 consecutive runs, 18/18 each (after the race fix below). A pre-push review commit adds a 19th test and extends the schema-guard test; 19/19 locally |
| ruff (`app tests ../examples ../sdk ../runner`), mypy (118 files) | clean |
| Migration on a **disposable copy** of the local dev database (`CREATE DATABASE … TEMPLATE`, dropped afterwards; the dev database stayed at `a48957aba872`) | `a48957aba872 → c7d2a16e4b90 → d3e8b52f7a10` applied. Jobs (108; hash of id/status/attempts/worker), traces (1,807) and findings (6,804) identical before, after the upgrade and after the downgrade. `alembic check`: no new operations. Downgrade removes only `worker_instances`; re-upgrade OK |
| Live, default workflow (`scripts/run_backend.sh`, on another disposable copy, port 8001) | migrations applied by the script; `/api/ready` 200 with `in_process` worker on both lanes; a queued retrieval-probe execution COMPLETED; on SIGTERM the lifespan drained, and the registry row shows `stopped_at` |
| Live, separate worker (`AGENTTRACE_WORKER_ENABLED=false` + `scripts/run_worker.sh`) | without a worker: ready 200, `can_process_jobs=false`, the execution stays PENDING. With the worker: both lanes covered by a `separate` worker, and the queued execution COMPLETED. A V3 finance optimization ran on the separate batch lane: COMPLETED / BLOCKED_UNSAFE (the same decision as the existing finance record), attempts = 1, claimed by the separate worker. SIGTERM: exit 0 with "worker stopped". Afterwards readiness reports no worker, and the API still serves history |

**Tests added** (`tests/test_worker_separation.py`):
- **Queue primitives:**
  - claims return the attempt, and only the owner can complete a job;
  - leases use the database clock and renew only running jobs;
  - a lost lease is flagged.
- **Ownership:**
  - `JobAbandoned` can't be swallowed;
  - a real handler (`run_execution`) writes nothing without ownership;
  - a stale worker can't overwrite the new owner's result;
  - a stale completion after recovery doesn't mark the job DONE.
- **Shutdown:**
  - stop claiming, and let a running job finish;
  - a cooperative job is cancelled and recovered without waiting for the lease;
  - a hung job keeps its lease, is never handed over, and is still renewed;
  - the maximum runtime cancels cooperatively;
  - an uncooperative job past it asks the process to exit;
  - a V3 optimization stopped at shutdown re-queues and resumes with no duplicate case runs and the same decision.
- **Readiness:**
  - lanes, stale heartbeats, stopping workers and queue depth;
  - 503 for a schema that is behind, or an unknown revision;
  - the in-process worker registers and deregisters.
- **Processes:**
  - two real worker processes run 6 queued executions exactly once each (attempts = 1, one trace each), and both
    exit 0 on SIGTERM;
  - the worker refuses an unmigrated database and an outdated schema (exit 2, on a disposable database) and an
    unreachable database (exit 3);
  - every schema state (`current`, `behind`, `unknown_revision`, `unversioned`, `multiple_heads`, `error`) and its
    readiness result.

**Bug found and fixed during validation:** `run_once` removed a cooperatively stopped job from the in-flight set
*before* releasing and recovering it. A concurrent drain could then report the worker idle with an incomplete
report (seen once in the full suite). The job now stays in flight until its release and recovery are done.

**Not covered:**
- SIGKILL of a separate worker process mid-optimization, with another process resuming. The equivalent lease-expiry
  and crash-resume paths are covered in-process (`test_v3_durable_jobs.py` and the tests above).
- The real-model (`-m ollama`) tests weren't run for this PR.
- GitHub Actions hasn't run: the branch isn't pushed.

**Observed, unchanged:** after a graceful SIGTERM shutdown, `run_backend.sh` exits with 143, because uvicorn
re-raises the signal once its lifespan has finished (the registry row confirms the drain ran).
