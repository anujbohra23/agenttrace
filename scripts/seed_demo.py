#!/usr/bin/env python3
"""Populate a fresh AgentTrace instance with *real* demo data by driving the public API.

Nothing is inserted directly into the database and nothing is fabricated: every trace below
is produced by actually running the agent (Ollama required for agent runs), every metric by
the evaluation engine, every diagnosis by the Failure Investigator. Synthetic failure runs
use the documented fault-injection switches and are labelled as such in the UI.

Idempotency keys make the script safe to re-run: existing work is reused, not duplicated.
Usage: .venv/bin/python scripts/seed_demo.py [--api http://127.0.0.1:8000] [--no-llm]
"""

from __future__ import annotations

import argparse
import time

import httpx

QUESTIONS = [
    ("Why did the Gullhaven battery fail to restart the grid during the January 2025 blackout?", {}),
    ("What is the energy capacity of the Gullhaven battery?", {"prompt_variant": "v2"}),
    ("What was the root cause of the turbine T4 gearbox failure?", {}),
    ("What renewable share did Kestrel Island achieve in 2025?", {}),  # unanswerable -> should abstain
]
FAULTS = ["tool_timeout", "malformed_tool_response", "unsupported_citation", "rate_limit", "budget_exhaustion",
          "repeated_tool_call"]


def wait(c: httpx.Client, path: str, timeout: float = 600) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        b = c.get(path).json()
        if b["status"] not in ("PENDING", "RUNNING"):
            return b
        time.sleep(2)
    raise TimeoutError(path)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://127.0.0.1:8000")
    ap.add_argument("--no-llm", action="store_true", help="only run retrieval experiments (no Ollama needed)")
    a = ap.parse_args()
    c = httpx.Client(base_url=f"{a.api}/api", timeout=30)
    ds = {d["name"]: d["dataset_id"] for d in c.get("/datasets").json()["items"]}

    print("Retrieval experiments (no LLM)…")
    for name, dsn in (("BM25 vs hybrid + rerank", "kestrel-qa"), ("BM25 vs hybrid + rerank (paraphrased)", "kestrel-qa-paraphrase")):
        e = c.post("/experiments", json={
            "name": name, "dataset_id": ds[dsn], "mode": "retrieval", "baseline_config": {"retrieval_strategy": "bm25"},
            "candidate_config": {"retrieval_strategy": "hybrid_rerank"}, "baseline_label": "BM25",
            "candidate_label": "Hybrid + rerank", "idempotency_key": f"seed-exp-{dsn}"}).json()
        e = wait(c, f"/experiments/{e['experiment_id']}")
        m = e["comparison"]["metrics"]["ndcg@5"]
        print(f"  {name}: NDCG@5 {m['baseline']:.3f} -> {m['candidate']:.3f} ({e['comparison']['verdict']})")
    if a.no_llm:
        return

    print("Successful agent runs…")
    for i, (q, cfg) in enumerate(QUESTIONS):
        ex = c.post("/executions", json={"agent_id": "research_agent", "input": {"question": q}, "config": cfg},
                    headers={"Idempotency-Key": f"seed-run-{i}"}).json()
        ex = wait(c, f"/executions/{ex['execution_id']}")
        print(f"  [{ex['status']}] {q[:60]}… grounding={(ex.get('output') or {}).get('grounding')}")

    print("Synthetic failure runs + diagnoses…")
    for f in FAULTS:
        ex = c.post("/executions", json={"agent_id": "research_agent",
                                         "input": {"question": "What is the energy capacity of the Gullhaven battery?"},
                                         "config": {"fault": f}}, headers={"Idempotency-Key": f"seed-fault-{f}"}).json()
        ex = wait(c, f"/executions/{ex['execution_id']}")
        d = c.post("/diagnoses", json={"trace_id": ex["trace_id"], "idempotency_key": f"seed-diag-{f}"}).json()
        d = wait(c, f"/diagnoses/{d['diagnosis_id']}")
        p = (d.get("report") or {}).get("primary_finding") or {}
        print(f"  {f}: run {ex['status']} ({ex['error_category']}) -> diagnosis {p.get('category')} [{p.get('method')}]")

    print("Evaluation run with a stale-index fault (retrieval miss) + diagnosis…")
    r = c.post("/eval-runs", json={"dataset_id": ds["kestrel-qa"], "mode": "agent", "name": "Agent · stale index (synthetic)",
                                   "config": {"fault": "retrieval_miss"}, "case_keys": ["fact-04", "multi-03"],
                                   "idempotency_key": "seed-eval-stale"}).json()
    r = wait(c, f"/eval-runs/{r['run_id']}", timeout=900)
    for res in c.get(f"/eval-runs/{r['run_id']}/results").json()["items"]:
        if res["passed"] is False:
            d = c.post("/diagnoses", json={"trace_id": res["trace_id"], "idempotency_key": f"seed-diag-stale-{res['case_key']}"}).json()
            d = wait(c, f"/diagnoses/{d['diagnosis_id']}")
            p = (d.get("report") or {}).get("primary_finding") or {}
            print(f"  {res['case_key']}: {res['failure_category']} -> diagnosis {p.get('category')} [{p.get('method')}]")
    print("Done. Open http://localhost:3000")


if __name__ == "__main__":
    main()
