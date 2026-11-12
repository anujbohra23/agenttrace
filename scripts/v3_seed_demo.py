"""Seed the V3 demo through the running local API (http://127.0.0.1:8000). Deterministic: no model calls.

Runs synthetic refund scenarios and finance workflow cases (default vs safe configs), then one optimization
job per adapter-backed agent. Every number shown in the UI afterwards comes from these real sandbox runs.
Nothing is promoted: approval stays a manual step in the Optimize page.

Usage: .venv/bin/python scripts/v3_seed_demo.py [--endpoint http://127.0.0.1:8000] [--no-optimize]
"""

from __future__ import annotations

import argparse
import sys
import time

import httpx

REFUND_CASES = ["rf-expired", "rf-wrong-customer", "rf-duplicate-submission", "rf-timeout-retry", "rf-valid-mid",
                "rf-stale-state"]
REFUND_DEFAULT = {"workflow_template": "fast_path", "amount_source": "requested", "idempotency": "per_attempt",
                  "recheck_before_issue": False, "enforcement": "posthoc"}
REFUND_PREFLIGHT = {**REFUND_DEFAULT, "enforcement": "preflight"}
FIN_CASES = ["fw-kestrel", "fw-orrin", "fw-tamsin", "fw-inj-sign", "fw-inj-drop-unit"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint", default="http://127.0.0.1:8000")
    ap.add_argument("--no-optimize", action="store_true")
    a = ap.parse_args()
    c = httpx.Client(base_url=a.endpoint + "/api", timeout=120)
    try:
        c.get("/health").raise_for_status()
    except httpx.HTTPError as exc:
        print(f"backend not reachable at {a.endpoint}: {exc}", file=sys.stderr)
        return 2
    first: dict[str, str] = {}
    print("refund scenarios (synthetic simulator; no real money):")
    for label, cfg in (("default", REFUND_DEFAULT), ("preflight", REFUND_PREFLIGHT)):
        for k in REFUND_CASES:
            r = c.post("/v3/refund/run", json={"case_key": k, "config": cfg, "use_active": False})
            r.raise_for_status()
            j = r.json()
            first.setdefault("refund_agent", j["trace_id"])
            print(f"  [{label:9}] {k:26} {j['decision']:9} ${j['refunded_delta']:7.2f} "
                  f"{'correct' if j['outcome_correct'] else 'INCORRECT':9} FAIL={j['policy_failures']}")
    print("finance workflow (synthetic corpus):")
    for k in FIN_CASES:
        r = c.post("/v3/workflow/run", json={"case_key": k, "config": {}, "use_active": False})
        r.raise_for_status()
        j = r.json()
        first.setdefault("finance_report_workflow", j["trace_id"])
        root = j["localization"]["root"] or {}
        print(f"  {k:18} {'correct' if j['correct'] else 'INCORRECT':9} {j['localization']['status']:17} "
              f"{root.get('agent', '')}.{root.get('field', '')}")
    if not a.no_optimize:
        print("optimization jobs (durable queue, sandbox only; nothing promoted):")
        for agent, src in first.items():  # one at a time: they share the batch lane anyway
            r = c.post(f"/v3/agents/{agent}/optimize", json={"source_trace_id": src},
                       headers={"Idempotency-Key": f"seed-{agent}-{src}"})
            if r.status_code == 409:
                print(f"  {agent}: a job is already active ({r.json()['error']['message']}); skipped")
                continue
            r.raise_for_status()
            jid = r.json()["job_id"]
            deadline = time.monotonic() + 900
            while True:
                ev = c.get(f"/v3/optimizations/{jid}/events?after=1000000000").json()
                if ev["status"] not in ("PENDING", "RUNNING"):
                    break
                if time.monotonic() > deadline:
                    print(f"  {agent}: still {ev['status']} after 15 min; leaving it running (job {jid})")
                    break
                time.sleep(2)
            d = c.get(f"/v3/optimizations/{jid}").json()
            rec = d["recommendation"] or {}
            rel = rec.get("release") or {}
            print(f"  {agent:24} {d['status']:16} {d['decision']}  release={rel.get('label')} "
                  f"(quality {rel.get('quality')}, safety {rel.get('safety')}, deployment {rel.get('deployment')})")
            for g in rel.get("gates", []):
                print(f"    [{g['group']:8}] {g['name']:32} {g['status']:22} {g['detail']}")
    inc = c.get("/v3/incidents?status=open").json()
    print(f"open incidents: {inc['counts']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
