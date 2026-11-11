#!/usr/bin/env python3
"""End-to-end smoke test against a *running* AgentTrace stack (real API, worker, DB and Ollama).

Checks: readiness -> real agent run -> trace hierarchy -> evaluation -> synthetic failure ->
diagnosis -> retrieval experiment. Exits non-zero on the first failed check. Nothing is mocked.
Usage: .venv/bin/python scripts/smoke_test.py [--api http://127.0.0.1:8000] [--skip-llm]
"""

from __future__ import annotations

import argparse
import sys
import time
import uuid

import httpx


def wait(client: httpx.Client, path: str, done, timeout: float) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        body = client.get(path).json()
        if done(body):
            return body
        time.sleep(1)
    raise TimeoutError(f"{path} did not finish within {timeout}s")


def check(ok: bool, msg: str) -> None:
    print(("  PASS " if ok else "  FAIL ") + msg)
    if not ok:
        sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--skip-llm", action="store_true", help="skip checks that need Ollama")
    args = ap.parse_args()
    c = httpx.Client(base_url=f"{args.api}/api", timeout=20)
    key = uuid.uuid4().hex[:8]

    print("1. readiness")
    ready = c.get("/ready").json()
    check(ready["checks"]["database"]["ok"], "database reachable")
    llm = ready["checks"]["llm_provider"]["ok"]
    if not llm and not args.skip_llm:
        check(False, "Ollama reachable (use --skip-llm to skip LLM checks)")
    ds = {d["name"]: d["dataset_id"] for d in c.get("/datasets").json()["items"]}
    check("kestrel-qa" in ds, "evaluation dataset synced")

    if not args.skip_llm:
        print("2. real research-agent execution")
        q = "How long was wind turbine T4 offline after its gearbox failure?"
        ex = c.post("/executions", json={"agent_id": "research_agent", "input": {"question": q},
                                         "config": {"retrieval_strategy": "hybrid_rerank"}},
                    headers={"Idempotency-Key": f"smoke-{key}"}).json()
        dup = c.post("/executions", json={"agent_id": "research_agent", "input": {"question": q},
                                          "config": {"retrieval_strategy": "hybrid_rerank"}},
                     headers={"Idempotency-Key": f"smoke-{key}"}).json()
        check(dup["execution_id"] == ex["execution_id"], "idempotent retry returns the same execution")
        ex = wait(c, f"/executions/{ex['execution_id']}", lambda b: b["status"] not in ("PENDING", "RUNNING"), 240)
        check(ex["status"] == "COMPLETED", f"execution completed ({ex['status']} {ex.get('error_message')})")
        tr = c.get(f"/traces/{ex['trace_id']}").json()
        kinds = {s["kind"] for s in tr["spans"]}
        check({"agent", "node", "llm", "tool", "retrieval", "rerank", "validation"} <= kinds, f"span kinds {sorted(kinds)}")
        roots = [s for s in tr["spans"] if s["parent_span_id"] is None]
        check(len(roots) == 1, "single root span")
        check(all(s["input_tokens"] is not None for s in tr["spans"] if s["kind"] == "llm"), "real token counts")
        ev = c.post(f"/executions/{ex['execution_id']}/evaluate").json()
        check(ev["matched_case"] is not None, f"evaluated against case {ev['matched_case']}: {ev['correctness']}")

        print("3. synthetic failure + diagnosis")
        f = c.post("/executions", json={"agent_id": "research_agent", "input": {"question": q},
                                        "config": {"fault": "tool_timeout"}}).json()
        f = wait(c, f"/executions/{f['execution_id']}", lambda b: b["status"] not in ("PENDING", "RUNNING"), 120)
        check(f["status"] == "FAILED" and f["error_category"] == "tool_timeout", "fault recorded as tool_timeout")
        d = c.post("/diagnoses", json={"trace_id": f["trace_id"]}).json()
        d = wait(c, f"/diagnoses/{d['diagnosis_id']}", lambda b: b["status"] not in ("PENDING", "RUNNING"), 120)
        p = (d.get("report") or {}).get("primary_finding") or {}
        check(p.get("category") == "tool_timeout" and p.get("method") == "deterministic", "deterministic diagnosis")
        span_ids = {s["span_id"] for s in c.get(f"/traces/{f['trace_id']}").json()["spans"]}
        check(set(p.get("evidence_span_ids", [])) <= span_ids, "diagnosis evidence references real spans")

    if not args.skip_llm:
        print("3b. v2: reconstruction, stage-scoped replay, registry")
        rec = c.post("/replays", json={"trace_id": ex["trace_id"], "mode": "reconstruction"}).json()
        check(rec["status"] == "COMPLETED" and rec["new_execution_id"] is None, "reconstruction made no new execution")
        rp = c.post("/replays", json={"trace_id": ex["trace_id"], "mode": "stage_synthesis",
                                      "config_overrides": {"synthesis_instructions": ["enumerate_specifics"]}}).json()
        rp = wait(c, f"/replays/{rp['replay_id']}", lambda b: b["status"] not in ("PENDING", "RUNNING"), 180)
        cmp = rp["comparison"]
        check(rp["status"] == "COMPLETED" and cmp["replay"]["node_path"] == ["node.synthesize", "node.verify"],
              f"stage replay re-ran only synthesis+verify ({cmp['verdict']})")
        act = c.get("/agents/research_agent/active-configuration").json()
        check(act["version"] >= 1 and act["revision"] >= 1, f"active configuration v{act['version']} (rev {act['revision']})")

    print("4. retrieval experiment (no LLM)")
    e = c.post("/experiments", json={"name": f"smoke {key}", "dataset_id": ds["kestrel-qa"], "mode": "retrieval",
                                     "baseline_config": {"retrieval_strategy": "bm25"},
                                     "candidate_config": {"retrieval_strategy": "hybrid_rerank"},
                                     "case_keys": ["fact-01", "fact-04", "conflict-01", "multi-03"]}).json()
    e = wait(c, f"/experiments/{e['experiment_id']}", lambda b: b["status"] not in ("PENDING", "RUNNING"), 300)
    cmp = e["comparison"]
    check(e["status"] == "COMPLETED" and cmp["paired_cases"] == 4, "experiment compared 4 paired cases")
    print(f"     NDCG@5 {cmp['metrics']['ndcg@5']}")
    print("ALL SMOKE CHECKS PASSED")


if __name__ == "__main__":
    main()
