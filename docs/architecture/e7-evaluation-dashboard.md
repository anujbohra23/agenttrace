# E7: evaluation dashboard

Branch `feat/e7-evaluation-dashboard` (on `main` @ `c4f287f`). A UI for the evaluations (E3), server scores (E4) and
gate verdicts (E5) of external agents, under `/agent-evaluations`. The built-in agents' `/evaluations` pages are
unchanged.

## Pages

| Route | Shows |
|---|---|
| `/agent-evaluations` | **Evaluations** tab: execution status and recorded/expected, the evidence class (verified, partly verified or none), Git commit and PR, runner key, dataset version and hash. Filters: dataset (`?dataset=`, linked from each dataset), status, commit prefix, PR. **Verdicts** tab: verdict, gate version and hash, both sides, pass rate base → candidate. **Suites & gates** tab: the latest version of each, with hash and spec |
| `/agent-evaluations/{id}` | **Provenance** (each item labelled: dataset, agent and source, runner key, config hashes as server-verified; runner and SDK versions, platform, isolation level (shown as *unverified* unless verified), Git as runner-reported). **Execution and evidence** per configuration (recorded, verified, unverified, not executed, missing) as an evidence bar. **Server scores** per suite version (pass, fail, not scorable, safety failures, including unverified ones; the runner's own "passed" count shown separately, labelled runner-reported). **Gate verdicts**. **Runs**, one per config × case × repeat: the runner status (runner-reported), the evidence (server-verified, with its reasons), and a link to the trace (or "no trace") |
| `/agent-evaluations/verdicts/{id}` | The verdict and its **reasons** (FAIL first). **Provenance** by id and hash (gate, suite, dataset, both config hashes and evaluations). **Baseline vs candidate** side by side: execution, per-case pass rate, scorable runs, and the not-scorable causes split out (missing, unverified, not executed, verified-not-scorable), plus safety and flaky cases. **Comparison**: paired and unpaired cases, mean change, bound, improved/regressed/unchanged, sign test, method. **Cases**: filterable (all, failing, changed, safety, flaky). Each repeat is a chip that links to its trace, with every evaluator's result on hover and in a details row |

**Actions:** "Score" and "Request verdict" are operator actions. The role-aware buttons are disabled with the reason
for viewers and approvers, and the API refuses them anyway (403; tested in the browser and in E5's OIDC session
tests). The UI never decides anything: it shows what AgentTrace recorded.

## Backend (read-only additions)

- **`GET /api/v3/verdicts/{id}/cases?only=all|failing|changed|safety|flaky`:** per case and repeat, both sides'
  server-computed outcomes, evidence class, safety flag, trace id and evaluator results, plus the runner's claim,
  labelled.
  - It is built only from the verdict and its two immutable scorings, so it always matches what was decided.
  - Missing repeats appear as `MISSING`.
  - Access is the verdict's: `read`, or a runner key of the same source and agent. Otherwise 404; unauthenticated is
    401.
- **`GET /api/v3/evaluations?git_sha=<prefix>&pull_request=<n>`:** filters on the runner-reported Git context. Runner
  keys still see only their own evaluations.

## Tests

- **Backend:** `backend/tests/test_dashboard_api_e7.py`, 9 tests:
  - the case detail against the verdict;
  - unverified and missing repeats;
  - every filter, and an invalid filter;
  - access for operate, read, the same-source runner, the other-source runner, unauthenticated and unknown id;
  - the evaluation filters and runner scoping.
- **Vitest:** `frontend/tests/unit/agentEvals.test.tsx`, 7 tests:
  - list columns and filters;
  - verdicts labelled server-computed;
  - provenance labels and isolation "unverified";
  - the evidence bar;
  - runs with and without traces;
  - operator score and verdict requests;
  - a viewer who can't trigger either (a mutation check confirms the test fails if the role guard is removed);
  - verdict reasons in order, both sides, the missing and unverified split, case chips linking to traces, the details
    row, filtering.
- **OIDC browser test:** `frontend/tests/e2e/agent-evals-ui.spec.ts`, with `scripts/e2e_seed_evaluation.py` seeding
  one finalized evaluation and a FAIL verdict through the public API.
  - A **viewer** goes dataset → evaluation → verdict → the failing case → its trace (the prohibited `send_email` call
    is visible). Their buttons are disabled, and direct API calls get 403.
  - An **operator** scores and requests a verdict, and gets the same stored verdict back.

## Limits

- **No editing:** suites and gates can't be created or published in the UI; that is the API, operators only.
- **No pagination:** lists show the latest 50 (the API's limit), with no paging yet.
- **Trace access:** trace links open the existing trace page, so they follow its access rules.
