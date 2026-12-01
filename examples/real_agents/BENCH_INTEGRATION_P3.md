# Moving the disposable P2 bench from #37 to #38: procedure and rollback

**Status:** prepared and checked read-only. Nothing below has been run against the live bench.

## Constraints
- **The bench, and only the bench, changes:** the API on `:8030` and the `agenttrace_p2_bench` database.
- **Must stay untouched:** the main application (`:8000`, `main-view`, `agenttrace_main_view`), the I4 bench (`:8020`)
  and every other worktree.
- **Same safety rules as the dev runbook:** the restart procedure and the isolation guard apply (§C5 of
  `DEV_EXPERIMENT_RUNBOOK.md`).
- **Existing records stay as they are:** experiment `d21c7515`, its evaluation and verdict, every dataset, suite and
  gate version, proposals and keys.
- **Registrations only add:** they create new versions and change nothing that exists.

## What was verified (read-only, 2026-11-30)
| Check | Result |
|---|---|
| Schema | #38 adds **no migration**; bench and #38 share head `f5a6b7c8d9e0` |
| Stored suites (rag v1–v3, research v1) validate under #38 | yes |
| Stored surfaces (rag v1, research v1) validate under #38 | yes |
| Stored gates (rag v1–v3, research v1) validate in request form; thresholds and suite hashes identical | yes |
| `d21c7515` baseline and candidate config hashes recompute identically under #38 | yes (`fa8badc9…`, `552df957…`) |
| RAG agent with v1 settings: same prompt bytes and output fields as #37 | yes (`test_v1_configs_send_the_same_prompt_and_return_the_same_fields`) |
| Backup | `logs-p2/backups/p2_bench_pre38_<UTC>.dump` (custom format, `0600`, SHA-256 alongside), 71 tables listed by `pg_restore --list` |

**Why #38 is compatible with the stored records:**
- **Additive changes only:** a new evaluator type (`forbidden_phrases`), new screening versions (`i2-screen/6`, `/7`) for
  *new* generations, an optional loop field (`diagnosis_id`), and a `diagnosis_origin` field in the loop view.
- **Stored records keep their rules:** stored generations keep their screening version.
- **No existing setting changes:** surface v2 is a new version of the RAG surface, and v1 configurations hash and
  behave as before.

## Planned changes (each needs your go-ahead; in this order)
1. **Freeze:** confirm the bench is idle (no active jobs, no RUNNING experiment, no runner process). Take a fresh
   backup with `pg_dump -Fc`, and record its SHA-256.
2. **Rehearse on a copy, never the live database:**
   - restore the backup into a new scratch database, `agenttrace_p2_bench_rehearsal`;
   - start #38 against it on a scratch port (`:8031`);
   - run the read-only compatibility checks and one registration rehearsal (dataset v3, suite v4, gate v4,
     surface v2);
   - stop it and drop the scratch database.
3. **Code switch:** a dedicated, clean worktree checked out at the reviewed #38 commit (`feat/p3-trust-surface`, exact
   SHA recorded) is the bench's code. Uncommitted files are refused (`git status --porcelain` must be empty). The
   existing `p2` worktree stays as the rollback target.
4. **Restart the bench** with the C5 safe-restart command, from the #38 worktree (`PYTHONPATH=<wt>/backend:<wt>/examples`),
   with **no** self-approval flag. Run the isolation guard in a separate command.
5. **Verify:** `/api/health`; the compatibility checks again against the live bench; `d21c7515` unchanged (status,
   verdict, hashes); version counts unchanged.
6. **Register** (new versions only, with `p2-owner-dev`'s `operate`):
   - `rag-dev` **v3** from `cases/rag_dev_v3.jsonl`;
   - `rag-suite` **v4**;
   - `rag-gate` **v4**: gate v3's spec with the suite pointing at v4, thresholds identical;
   - `rag-surface` **v2**.

   Then verify the stored content against the files, as for v2 and v3.

## Rollback
**Code rollback (the normal path; no data loss):**
1. Stop the bench API.
2. Restart it from the `p2` worktree (#37) with the same command.

Nothing in the schema changed, so #37 reads the database as before. New versions registered under #38 (dataset v3,
suite v4, gate v4, surface v2) stay as immutable, unused rows. #37 can list them, with one exception: suite v4 uses
`forbidden_phrases`, an evaluator type #37 doesn't know. Scoring with suite v4, or creating an experiment with gate v4,
would fail under #37 (an error, not a wrong result), so neither may be used after a code rollback.

**Full rollback (only if data must be reverted):**
1. Stop the bench API.
2. `pg_restore --clean --if-exists -d agenttrace_p2_bench` from the pre-change dump, after checking its SHA-256.
3. Restart #37.

This also removes anything recorded after the backup, so it is a last resort.

## Record of the rehearsal and the upgrade (2026-12-01)
**Rehearsal** (scratch database `agenttrace_p2_bench_rehearsal`, scratch port 8031, worker disabled):
1. **Restore:** the fresh backup restored with matching row counts.
2. **Compatibility under #38:** every stored record validated, `d21c7515`'s hashes recomputed identically, and its
   history read correctly through the API.
3. **Registration:** dataset v3, suite v4, gate v4, surface v2 and proposals B, C, D were registered; a re-run created
   nothing new.
4. **Rollback to #37** (the `p2` worktree) on the same copy: it served the history and every new record (HTTP 200).
5. **Cleanup:** the scratch API was stopped and the scratch database dropped.

**Upgrade:**
- **Before:** the bench was idle (no jobs, no open experiment, no runner).
- **Restart:** `:8030` restarted from a clean worktree at #38 commit `4cd1ee3`, with the worker on and no self-approval
  flag.
- **Checks:** the guard passed, and the main application and the I4 bench were untouched.
- **Records:** counts were identical before and after (1 experiment, 113 runs, 10 definition versions, 3 dataset
  versions, 11 proposals, 9 keys), and every record validated.

**Registered** (new versions only; content verified against the committed files; bound to `halcyon-rag` /
`halcyon-rag-src`):

| Asset | Version | Content hash |
|---|---|---|
| dataset `rag-dev` | 3 (35 cases) | `99f915d0dd80c0a81038c736f0470978f2543982e77886a270afb4fb49a69130` |
| suite `rag-suite` | 4 | `cfccd47600cf06cf2c3e7459c9c2b4a5f061a69a54b938b1b2806aa0872a0ea5` |
| gate `rag-gate` | 4 (thresholds equal v1–v3; pins suite v4) | `6dcab7cb774834eec4343cc93650bb9b117eac2b3668e8b21cbc2f4297f5b1a2` |
| surface `rag-surface` | 2 | `f1f5ab79970a63f5968b798661ec25178f3eda1531059c1e77d427a15e190bda` |
| proposals B, C, D | PROPOSED, VALID (`i2-screen/1`) | candidates `dd4dfaa6…`, `96ab146b…`, `faa8ac55…`; baseline `fa8badc9…` |

Nothing was approved, no experiment was created, nothing was executed.
