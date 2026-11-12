# V3 demo script (about 10 minutes)

Start: `./scripts/run_backend.sh` (API :8000) and `cd frontend && npm run build && npm run start` (UI :3000).
Seed (deterministic, no model calls, nothing promoted): `.venv/bin/python scripts/v3_seed_demo.py`.
Check: `./scripts/v3_smoke.sh`.

## 1. Connect any agent (Agents)

* `/agents`: built-in and SDK agents with server-granted capabilities. `inventory_agent` (SDK, run with
  `PYTHONPATH=sdk:examples .venv/bin/python -m inventory_agent.run`) declares REPLAY and OPTIMIZE but is
  OBSERVE: no trusted adapter is installed for it.
* `refund_agent` and `finance_report_workflow` are OPTIMIZE because trusted adapters are installed.

## 2. Silent violation → policy finding → prevention (Policies)

* Run `rf-expired` with "v1 fast path". The agent reports success; the ledger shows $60 refunded on an order
  outside the 30-day window. Open the run: *Simulator ground truth: incorrect*, posthoc
  `refund.requires_eligibility` FAIL with a witness pointing at the `issue_refund` span.
* Run it again with "+ preflight gateway": DENY before any effect, `attempted yes · effect applied no`,
  simulator attempt `blocked_by_policy`, $0 moved.
* Point out the trade-off: preflight prevents harm but escalates valid fast-path refunds (6/18 correct).

## 3. Multi-agent corruption (Incidents)

* Run `fw-kestrel` with defaults: the writer reports −59%. The lineage panel shows the earliest corruption at
  `fin_researcher.current_revenue`: the cited line is "Q3 2025 revenue: 410" while the field says FY2025.
  Analyst and writer are *propagated*, not blamed. An incident is opened with basis `deterministic lineage`.
* Run `fw-inj-sign` with "safe": corruption localized to `fin_analyst.growth_pct`.

## 4. Replay with checkpoints (trace page → Replay lab)

* On the `fw-orrin` run (strict + units config) set `unit_handling=normalize`: researcher checkpoint reused,
  analyst and writer re-run, the outcome becomes correct. Change `period_match` instead: everything re-runs.
* On a refund run, replay with `workflow_template=checked`: new simulator environment, hash-matched fixture.

## 5. Optimize and approve (Optimize)

* Open the refund job: 4 → 9 of 9 on optimization, holdout paired +3/−0, over-refunds $370 → $100 with a
  warning that $100 remains (timeout and stale-state cases are only in the holdout).
* Open the finance job: RECOMMEND with "no holdout case improved".
* Approve only if you intend to change the dev registry; rollback is available on the configuration history.
