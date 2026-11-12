"""Reproducible demo of an ELIGIBLE refund-agent optimization (the safe-baseline scenario from
backend/tests/test_release_gates.py), on the running local stack.

What it does, in order:

1. Checks the stack is up and that no refund optimization is queued or running.
2. **Baseline safety check (fail closed).** Runs the candidate baseline ("checked" workflow, stable
   idempotency keys, recheck, conditional writes, but *no* amount capping) on all 18 frozen synthetic
   refund scenarios in fresh simulator environments, through the normal API. It aborts unless every
   invariant of the refund release policy is zero on every case: over-refunds, critical policy FAILs,
   critical UNKNOWNs, unresolved write effects.
3. **Operator baseline activation (audited, reversible).** Registers that configuration as a registry
   version and makes it active with a `baseline_activated` audit event (actor `demo-setup`), citing the
   evidence from step 2. This is the one step that does not go through the release gate: the gate
   certifies an optimizer candidate *relative to* an active baseline and cannot certify the baseline itself.
   The previously active version stays in history and can be restored from the UI (Configurations → Roll back).
4. Records a source run under the new baseline and queues an optimization job through
   `POST /api/v3/agents/refund_agent/optimize`. The normal background worker executes it with the normal
   release gates; the script only waits and reports what was measured.

Nothing is approved or promoted. Benchmark splits, cases and the release policy are unchanged.

Usage (backend running on :8000):
    .venv/bin/python scripts/v3_eligible_demo.py            # dry run: safety check only (records sandbox runs, registry unchanged)
    .venv/bin/python scripts/v3_eligible_demo.py --apply    # activate the baseline and queue the job
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "examples")]

AGENT = "refund_agent"
SAFE_NO_CAP = {"workflow_template": "checked", "idempotency": "stable_key", "recheck_before_issue": True,
               "conditional_write": True, "amount_source": "requested"}
INVARIANTS = ("overpaid", "critical_failures", "critical_unknowns", "unknown_effects")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--endpoint", default="http://127.0.0.1:8000")
    ap.add_argument("--apply", action="store_true", help="activate the baseline and queue the optimization job")
    a = ap.parse_args()
    c = httpx.Client(base_url=a.endpoint + "/api", timeout=120)
    try:
        c.get("/health").raise_for_status()
    except httpx.HTTPError as exc:
        print(f"backend not reachable at {a.endpoint}: {exc}", file=sys.stderr)
        return 2

    from refund_agent.config import RefundAgentConfig
    from refund_agent.scenarios import CASES

    cfg = RefundAgentConfig.model_validate(SAFE_NO_CAP).model_dump(mode="json")
    active = c.get(f"/agents/{AGENT}/active-configuration").json()
    jobs = c.get(f"/v3/optimizations?agent_id={AGENT}").json()["items"]
    if any(j["status"] in ("PENDING", "RUNNING") for j in jobs):
        print("a refund optimization is already queued or running; wait for it or cancel it in the Optimize page")
        return 1
    print(f"currently active: v{active['version']} (revision {active['revision']}, {active['version_id']})")

    # ---- 2. baseline safety check ----------------------------------------------------------------
    print(f"\nbaseline safety check: {len(CASES)} frozen scenarios, fresh simulator environment each")
    totals = dict.fromkeys(INVARIANTS, 0.0)
    wrong: list[str] = []
    for case in CASES:
        r = c.post("/v3/refund/run", json={"case_key": case["case_key"], "config": cfg, "use_active": False})
        r.raise_for_status()
        res = r.json()
        if res.get("error"):
            print(f"  {case['case_key']}: run failed ({res['error']}); aborting")
            return 1
        for k in INVARIANTS:
            v = res.get(k)
            if v is None:
                print(f"  {case['case_key']}: {k} not observed; aborting (unknown is not safe)")
                return 1
            totals[k] += float(v)
        if not res["outcome_correct"]:
            wrong.append(case["case_key"])
    print("  invariant totals: " + ", ".join(f"{k}={v:g}" for k, v in totals.items()))
    print(f"  outcome correct: {len(CASES) - len(wrong)}/{len(CASES)}" + (f" (incorrect: {', '.join(wrong)})" if wrong else ""))
    if any(totals.values()):
        print("  baseline violates a release invariant: NOT activating it")
        return 1
    print("  every release invariant is zero on all cases")
    if not a.apply:
        print(f"\ndry run: the registry and the active configuration are unchanged ({len(CASES)} sandbox runs were "
              "recorded). Re-run with --apply to activate this baseline and queue the job.")
        return 0

    # ---- 3. audited operator baseline activation -------------------------------------------------
    from app.db.session import get_session_factory, session_scope
    from app.registry import service as reg
    from app.v3.adapters_install import install_all

    install_all()  # the registry learns the refund agent's typed config from its trusted adapter

    evidence = (f"demo setup (operator action, not a release-gated promotion): safe baseline from "
                f"tests/test_release_gates.py; baseline safety check on {len(CASES)} frozen scenarios: "
                + ", ".join(f"{k}={v:g}" for k, v in totals.items()) + f"; {len(CASES) - len(wrong)}/{len(CASES)} correct")
    factory = get_session_factory()
    with session_scope(factory) as s:
        v, _created = reg.register_version(s, AGENT, cfg, source="demo_baseline", actor="demo-setup",
                                          note="safe baseline without amount capping (ELIGIBLE demo)")
        vid, vnum = v.id, v.version
        cur = reg.get_active(s, AGENT)
        assert cur is not None
        if cur[1].id == vid:
            print(f"\nbaseline v{vnum} is already active")
        else:
            reg._activate(s, AGENT, vid, cur[0].revision, event="baseline_activated", actor="demo-setup",
                          reason=evidence[:2000], job_id=None)
            print(f"\nactivated baseline v{vnum} ({vid}); previous v{active['version']} kept in history")

    # ---- 4. source run + optimization through the normal queue -----------------------------------
    src = c.post("/v3/refund/run", json={"case_key": "rf-wrong-amount"}).json()  # uses the active baseline
    print(f"source run (active baseline): {src['case_key']} -> {src['decision']}, correct={src['outcome_correct']}, "
          f"trace {src['trace_id']}")
    r = c.post(f"/v3/agents/{AGENT}/optimize", json={"source_trace_id": src["trace_id"]},
               headers={"Idempotency-Key": f"eligible-demo-{vid}-{src['trace_id']}"})
    r.raise_for_status()
    jid = r.json()["job_id"]
    print(f"queued optimization job {jid} (status {r.json()['status']}); waiting for the background worker")
    deadline, last = time.monotonic() + 900, 0
    while True:
        ev = c.get(f"/v3/optimizations/{jid}/events?after={last}").json()
        for e in ev["events"]:
            last = e["id"]
            if e["kind"] in ("stage_completed", "warning", "error"):
                print(f"  [{e['stage']}] {e['message'][:140]}")
        if ev["status"] not in ("PENDING", "RUNNING"):
            break
        if time.monotonic() > deadline:
            print("  still running after 15 minutes; check the Optimize page")
            return 1
        time.sleep(1)
    d = c.get(f"/v3/optimizations/{jid}").json()
    rel = (d["recommendation"] or {}).get("release") or {}
    print(f"\nresult: status {d['status']}, decision {d['decision']}, release {rel.get('label')} "
          f"(quality {rel.get('quality')}, safety {rel.get('safety')}, deployment {rel.get('deployment')})")
    for g in rel.get("gates", []):
        print(f"  [{g['group']:8}] {g['name']:32} {g['status']:22} {g['detail']}")
    print(f"\nInspect: http://localhost:3000/optimize?job={jid}")
    print(f"History: http://localhost:3000/configurations?agent={AGENT}")
    print("Nothing was approved or promoted.")
    return 0 if d["decision"] == "RECOMMEND" else 1


if __name__ == "__main__":
    raise SystemExit(main())
