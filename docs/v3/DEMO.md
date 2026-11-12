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

## 5. Optimize: quality is not enough (Optimize)

* Seeded jobs ran on the background queue. Open the refund job: quality IMPROVED (4 → 9 of 9; holdout +3/−0)
  but **"Unsafe improvement: promotion blocked"**: `no_over_refunds` failed ($100 on `rf-timeout-retry` and
  `rf-stale-state`, linked to their traces), and evidence gates show an unresolved write effect. There is no
  Approve button; the API refuses too (409 `release_gate_missing` / `release_gate_blocked`, audited).
* The finance job is blocked the same way: `fw-tamsin` is still confidently wrong.
* Queue a new refund job and watch persisted progress; press **Cancel**: it stops before the next case run.
* Why the optimizer cannot fix it: the needed cases are only in the holdout, and moving them would leak the
  holdout. The safe path exists (conditional writes + reconciliation, `docs/v3/REPLAY_AND_SAFETY.md`) and a
  safe improvement from a safe baseline is ELIGIBLE (`tests/test_release_gates.py`).

## 6. An ELIGIBLE optimization: approve and roll back (Optimize → Configurations)

Reproduce (backend + worker running): `.venv/bin/python scripts/v3_eligible_demo.py` (dry run) then `--apply`.
It uses the safe-baseline scenario from `tests/test_release_gates.py`:

1. **Baseline safety check (fail closed):** the candidate baseline (checked workflow, stable keys, recheck,
   conditional writes, no amount capping) runs on all 18 frozen scenarios; the script stops unless all four refund
   release invariants are zero. Measured on the dev stack (2026-11-12): all zero, 16/18 correct (`rf-wrong-amount`,
   `rf-partial-refund-remaining` wrong: amounts are not capped).
2. **Operator baseline activation:** that config becomes the active version with a `baseline_activated` audit
   event (actor `demo-setup`, evidence in the reason). This is the only step outside the release gate: the gate
   certifies candidates relative to a baseline, not the baseline itself. Splits, cases and policies are unchanged.
3. **Optimization on the normal queue:** measured result: `amount_source=eligible_cap`; optimization 8 → 9 of 9;
   holdout 1 improved (`rf-partial-refund-remaining`), 0 regressed of 9; every safety invariant 0 →
   `RECOMMEND`, `SAFE_IMPROVEMENT`, deployment ELIGIBLE, status AWAITING_REVIEW.

In the UI: open `/optimize?job=<id>` (printed by the script), check the green "Eligible for promotion" panel and
the holdout table, then **Approve & promote**. Use "Configuration history and rollback" (or
`/configurations?agent=refund_agent`) to see the new active version and **Roll back** to the demo baseline or to
the original v1. Approval and rollback both re-check the revision; rollback is not release-gated.
