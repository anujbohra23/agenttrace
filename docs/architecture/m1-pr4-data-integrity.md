# M1 PR 4: data integrity and reporting accuracy

Status: **implemented** on branch `feat/m1-pr4-data-integrity` (based on `main` @ `22c05cf`). Committed locally, not
pushed, not merged, pending review. Date: 2026-11-19. This document supersedes the PR-4 section of
`m1-implementation-plan.md`.

**Principles:**
- Everything is **derived on read**. There are no migrations, and no historical rows are rewritten (traces, tool calls,
  jobs, release decisions and audit events stay as recorded).
- Every existing API field keeps its meaning; new fields are added alongside.

## 1. Tool executions vs tool spans

**Problem (verified on the dev database).** In the external ReAct agent, the LangChain `search` tool wraps a
`tavily_search` tool. Each logical call therefore produces two tool **spans** and two `tool_calls` **rows**: one under
the agent's tool node, and one nested inside the outer tool. On trace `2dd37c12…` (2 real search calls, both failed):
- `traces.tool_call_count = error_span_count = 4` (spans);
- `tool_calls` has 4 rows, all with status `error`;
- 2 top-level executions, both failed.

The dev database has 47 traces with 54 nested tool spans, all from that agent.

**Definition.** A *top-level tool execution* is either:
- a tool span with **no tool-kind ancestor**, checked through every ancestor, not just the parent; or
- a recorded tool call without a tool span.

It *failed* if its span is `ERROR` **or** its recorded tool call has status `error`. That covers a tool that returned an
error instead of raising.

**What uses which count:**

| Count | Meaning | Where |
|---|---|---|
| `tool_call_count`, `error_span_count` (unchanged) | tool **spans**, error **spans** | trace summary/list/detail; dashboard `tool_calls` |
| `tool_calls.total` / `errors` on the agent overview (unchanged) | recorded tool-call **rows**, nested ones included | agent overview |
| **new** `tool_execution_count`, `failed_tool_execution_count`, `nested_tool_call_count` | top-level executions; nested tool spans | trace summary/list/detail, agent overview `recent` |
| **new** `tool_executions` (dashboard), `tool_calls.executions` / `failed_executions` / `nested_tool_spans` (agent overview) | the same, summed | dashboard, agent page |

- **Policies are unchanged.** They select tool calls by tool name (`search_errors` counts `search` calls: still 2
  failures).
- **Correction to earlier guidance:** "use `tool_calls` for distinct tool executions" is **not** correct for agents whose
  tools call other tools. Use the execution fields above.

**UI:**
- **Trace header:** "LLM calls / tool executions", with the tool span count as secondary text.
- **"Completed with problems" notice:** names failed executions and error spans separately.
- **Runs table:** the tool column is "Tool runs" (executions, with spans in the tooltip), and "N issues" is now
  "N error spans".
- **Dashboard and agent page:** "Tool executions".

## 2. One source of truth for promotability; stale recommendations

**Problem (verified).**
- **Legacy jobs:** refund job `8b760618…` and finance job `2575b83f…` still show `AWAITING_REVIEW / RECOMMEND` with no
  release decision. Approval refuses them (`release_gate_missing`), but the optimize page listed them as awaiting
  review.
- **A narrower client-side rule:** the optimize page enabled Approve on `AWAITING_REVIEW && deployment == ELIGIBLE`,
  while approval also requires:
  - the job's baseline config is the **active** config;
  - the release-policy hash is current;
  - the decision's baseline version is the active one.

  So an ELIGIBLE recommendation whose baseline is no longer active showed an **enabled** Approve that returned 409.
  The V2 Autopilot page showed Approve for any AWAITING_REVIEW job.

**Change:**
- **`release_gate_status()`** (`optimization/release.py`) is the release-gate logic as a pure function.
  `guard_promotion` raises from it, so the codes, messages, the `promotion_blocked` audit row and the 409s are
  unchanged.
- **`job_promotability(session, job)`** (`autopilot/review.py`) is read-only. It runs `approve_job`'s checks in its
  order:
  1. reviewable state;
  2. an active configuration exists;
  3. the baseline is the active config;
  4. a recommended candidate exists;
  5. the release gates (on the candidate's existing version, looked up by config hash; never registered);
  6. not already active.

  Codes: `not_awaiting_review`, `no_active_configuration`, `baseline_not_active`, `candidate_missing`,
  `candidate_invalid` (the candidate config fails the validation registration applies; same message as approval),
  `release_gate_missing`, `release_gate_blocked`, `release_policy_changed`, `release_baseline_changed`,
  `already_active`. **`stale = true`** means awaiting review but no longer promotable. It's derived on read; job
  status and decision stay as recorded.
- **`approve_job` enforces the same checks:**
  - It takes the agent's registry advisory lock first, then the job's row lock, and evaluates `job_promotability`
    **inside the promotion transaction**. A concurrent approval or promotion for that agent waits, then re-checks
    against the new state (the lock order matches the optimizer's decision transaction).
  - Review-type failures raise with the same messages and 409 as before.
  - Release-gate, revision and already-active failures still come from `registry.promote`, unchanged.
- **Payloads:** `promotability` is added to the V2 `/api/autopilot/jobs` items and detail, and the V3
  `/api/v3/optimizations` items and detail.
- **UI:**
  - The optimize page enables Approve only when `promotability.promotable`, and otherwise shows "Not promotable
    (stale recommendation): <message> [code]"; the list shows "stale · not promotable".
  - The V2 review panel disables Approve the same way. Reject stays available.

## 3. Completion, telemetry and agent-reported evaluations

**Problem:**
- **Agent overview "Success":** it counted every COMPLETED run, including runs whose AD-16 telemetry is `incomplete`.
- **"Agent-reported evaluations: passed":** it included passes reported on incomplete traces, which AD-16 says are
  "reported, not scorable".
- **Runs table:** it didn't show incomplete telemetry.

**Change (additive; `runs.success`, `evaluations.recorded/passed/failed` and dashboard `success_rate` keep their
meanings):**
- **Runs:**
  - `runs.completed` (= `success`);
  - `runs.completed_with_complete_telemetry`;
  - `runs.telemetry {complete, incomplete, unknown, of}`;
  - the dashboard's `completed_with_complete_telemetry` and `telemetry {incomplete, unknown, of}`.
- **Agent-reported evaluations:**
  - `scorable {passed, failed}`: on complete-telemetry traces;
  - `not_scorable {count, reported_passed, reason}`: on incomplete traces, never counted as a pass;
  - `telemetry_unknown`: legacy or open traces.
- **UI labels:**
  - **"Completed"** ("not a correctness measure") and **"Completed · complete telemetry"** are separate metrics;
    neither is labelled "Success".
  - Agent-reported evaluations are labelled as claims by the agent, with a scorable / not scorable / unknown split.
  - The runs table marks "telemetry incomplete".

**What these numbers do not mean:**
- Completion is not task correctness.
- Complete telemetry means **no known gaps**. It doesn't prove that an agent, especially a hostile one, disclosed every
  action.
- Built-in in-process runs don't track telemetry status, so it shows as unknown.

## 4. Smaller fixes

- **V2 approval panel:** it said "there is no authentication". It now states what the audit log records: the
  self-declared name in local mode; the authenticated API key (e.g. the shared `web-proxy` key, not a per-user login)
  in token mode, per M1 PR 3.
- **Trace page, agent-reported metrics:** on a trace with incomplete telemetry, an agent-reported *pass* is shown as
  "✓ (not scorable)" in amber, never as a green pass (`ReportedMetricBadge`).
- **Playwright:** the two specs that pick "an approvable job" now use the backend's `promotability.promotable`
  instead of the old client rule.

## 5. Changed files

| File | Change |
|---|---|
| `backend/app/tracing/queries.py` | `tool_execution_stats` / `tool_execution_totals` (one recursive SQL query); execution fields in summaries; dashboard executions and telemetry fields |
| `backend/app/api/routes_v3.py` | agent overview: completed / complete-telemetry / telemetry; executions; scorable evaluation split |
| `backend/app/optimization/release.py` | `release_gate_status` (pure); `guard_promotion` raises from it |
| `backend/app/registry/service.py` | `lock_agent` (public form of the existing lock), `find_version` (read-only) |
| `backend/app/autopilot/review.py` | `Promotability`, `job_promotability`; `approve_job` checks under the lock |
| `backend/app/api/routes_autopilot.py`, `routes_v3_reliability.py` | `promotability` on job payloads |
| `frontend/lib/api.ts` | additive types |
| `frontend/app/page.tsx`, `app/agents/[id]/page.tsx`, `app/runs/[traceId]/page.tsx`, `components/TraceTable.tsx` | executions, completion and telemetry labels |
| `frontend/app/optimize/page.tsx`, `app/autopilot/jobs/[id]/page.tsx` | Approve gated on `promotability`; stale and not-promotable messages; approval wording |
| `frontend/tests/e2e/v3.spec.ts`, `autopilot.spec.ts` | pick approvable jobs by `promotability` |
| Tests | `backend/tests/test_data_integrity.py` (7), `backend/tests/test_promotability.py` (10), `frontend/tests/unit/integrity-reporting.test.tsx` (3) |

## 6. Validation (actual results, 2026-11-19, macOS arm64)

| Check | Result |
|---|---|
| Backend `pytest -m "not ollama"` | **414 passed, 6 deselected, 0 failed** (397 before + 17 new). Includes the **unmodified** `test_release_gates.py`, Autopilot, registry and optimizer suites (66 tests, also run separately before the new tests) |
| ruff / mypy | clean (120 files) |
| Frontend Vitest / typecheck / lint / source-mode build | **39 passed** (36 before + 3) / pass / pass / pass |
| Playwright, source mode (`run_backend.sh` + `next start` on a disposable copy of the dev database) | `proxy-credentials`, `integrity`, `v3` (including the new stale-recommendation test): **11 passed, 1 skipped**. The skip is the "eligible … approvable" test, because the data has no *promotable* job (`1ff6dc5d…` is already approved) |

**New tests:**
- **Tool executions:** nested tools give 2 executions for 4 spans; flat and spanless calls are counted; a tool that
  returns an error on an OK span counts as a failed execution; policy results are unchanged; the agent and dashboard
  overviews report executions.
- **Promotability:**
  - an eligible job is promotable and approval agrees;
  - **a missing release gate** is not promotable, with an identical 409, the audit row preserved and the job row
    unchanged;
  - a **changed policy** makes the recommendation stale;
  - after the first of two recommendations from one baseline is approved, the second becomes **stale**;
  - **UI payloads** carry the backend promotability and the API message matches;
  - **concurrent approvals** (two jobs plus a duplicate of one) promote exactly once;
  - a **V2** recommendation goes stale when the active config changes;
  - jobs that aren't awaiting review are neither promotable nor stale.
- **Telemetry:** completed vs complete telemetry; incomplete and unknown counts; an agent-reported pass on an
  incomplete trace is **not scorable**.
- **Vitest:** the runs table shows executions (with spans in the tooltip), falls back for older payloads, and marks
  incomplete telemetry.
- **Playwright:** a stale recommendation shows "Not promotable", its code, a disabled Approve, and the list badge.

**Reproduced on a disposable copy of the dev database.** The copy was made with `CREATE DATABASE … TEMPLATE`, and only
the copy was upgraded to the current schema; the dev database stayed at `a48957aba872`. The copy was dropped
afterwards. Read through the real API:
- **Trace `2dd37c12…`:** 4 tool spans and 4 error spans; **2 executions, 2 failed, 2 nested**.
- **Trace `8f2f7252…`:** 2 spans; **1 execution**.
- **External ReAct agent:** 108 tool-call rows (52 errors), but **54 executions (26 failed)**; every row total was
  exactly double.
- **Research agent (dashboard):** no nesting, so 975 executions = 975 spans (unchanged).
- **Stale legacy jobs:**
  - `2575b83f…` (finance): **stale, `release_gate_missing`**;
  - `8b760618…` (refund): **stale, `baseline_not_active`**. Its baseline is no longer the active refund config, and
    that check precedes the release gate in `approve_job`, so it's the reason approval would actually give.
- **Completed jobs:** `1ff6dc5d…` and `0637efaf…` are `not_awaiting_review`, not stale.
- **No historical data changed:** hashes of jobs (status, decision, recommendation, review), release decisions, audit
  events (count), tool calls, traces (count) and the active refund config were identical before and after.

**Pre-push review (second commit):**
- **Differential API check:** `main`'s code and this branch's code served the same disposable database copy, over 76
  GET endpoints (trace lists and details, both overviews, every agent overview, and V2/V3 job lists and details).
  - **0 removed fields and 0 changed values** for every field `main` returns. Only new fields appear.
  - A `main` vs `main` run shows 0 differences, so the comparison is meaningful.
- **Divergence fixed:** a candidate whose config fails validation was shown as unregistered, while approval fails
  validation. Now `candidate_invalid`, with the same message (tested).
- **The agent-reported pass badge** on incomplete traces (above): 2 Vitest tests.

**Not run:**
- the Compose smoke test (runs in CI on push);
- the real-model tests;
- the opt-in, state-changing Playwright approval spec (`E2E_PROMOTION`).

The new promotability tests take about 6 minutes, because they run real refund optimizations.
