"""Run the external LangGraph ReAct agent against a running AgentTrace and print what AgentTrace recorded.

    PYTHONPATH=sdk:examples .venv/bin/python -m external_react_agent.run --mode ok
    PYTHONPATH=sdk:examples .venv/bin/python -m external_react_agent.run --mode http_500   # injected fault

Everything printed after the run is read back from the AgentTrace API (spans, tool calls, findings,
incidents), not from the harness's memory.
"""

from __future__ import annotations

import argparse
import json
import sys

import httpx

from external_react_agent import harness, policies


def main() -> int:
    ap = argparse.ArgumentParser(description="External LangGraph ReAct agent under AgentTrace (observe only)")
    ap.add_argument("--mode", choices=["ok", "http_500"], default="ok")
    ap.add_argument("--question", default=harness.DEFAULT_QUESTION)
    ap.add_argument("--model", default=harness.DEFAULT_MODEL)
    ap.add_argument("--endpoint", default="http://127.0.0.1:8000")
    ap.add_argument("--ollama", default="http://127.0.0.1:11434")
    ap.add_argument("--recursion-limit", type=int, default=12)
    a = ap.parse_args()
    http = httpx.Client(timeout=30)
    try:
        http.get(f"{a.endpoint}/api/health").raise_for_status()
    except httpx.HTTPError as exc:
        print(f"AgentTrace not reachable at {a.endpoint}: {exc}", file=sys.stderr)
        return 2
    if a.model.startswith("ollama/"):
        try:
            names = [m["name"] for m in http.get(f"{a.ollama}/api/tags").json()["models"]]
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            print(f"Ollama not reachable at {a.ollama}: {exc}", file=sys.stderr)
            return 2
        if a.model.split("/", 1)[1] not in names:
            print(f"model {a.model} not pulled in Ollama (have: {names})", file=sys.stderr)
            return 2
    print("policies:", policies.register(http, a.endpoint))
    rep = harness.run(a.question, mode=a.mode, endpoint=a.endpoint, model=a.model, recursion_limit=a.recursion_limit)
    print(f"\nrun: mode={rep.mode} injected_fault={rep.synthetic_fault} messages={rep.messages}")
    print(f"answer: {rep.answer!r}")
    print(f"handler: {rep.handler_stats}")
    print(f"fixture server: {rep.fixture['requests']} request(s), statuses {rep.fixture['statuses']}")
    print(f"delivery: {rep.delivery}")
    api = f"{a.endpoint}/api"
    tr = http.get(f"{api}/traces/{rep.trace_id}").json()
    spans = tr["spans"]
    print(f"\ntrace {rep.trace_id}: status {tr['trace']['status']}, {len(spans)} spans, "
          f"synthetic_fault={tr['trace'].get('synthetic_fault')}")
    by_id = {s["span_id"]: s for s in spans}

    def depth(s: dict) -> int:
        d = 0
        while s.get("parent_span_id") in by_id:
            s, d = by_id[s["parent_span_id"]], d + 1
        return d
    for s in sorted(spans, key=lambda s: (s["started_at"], s["sequence"])):
        print(f"  {'  ' * depth(s)}{s['name']:<28} {s['kind']:<6} {s['status']:<5} {s['span_id']}"
              + (f"  [{s.get('error_category')}]" if s.get("error_category") else ""))
    ev = http.get(f"{api}/v3/traces/{rep.trace_id}/events").json()
    print("tool calls:")
    for t in ev["tool_calls"]:
        print(f"  {t['tool_name']:<14} status={t['status']:<5} attempt={t['attempt']} effect={t['effect']} "
              f"error={t['error_category']} span={t['span_id']}")
    print("links:", [(link["link_type"]) for link in ev["links"]])
    f = http.get(f"{api}/v3/traces/{rep.trace_id}/findings").json()
    print("policy findings:")
    for x in f["items"]:
        if x["result"] != "NOT_APPLICABLE":
            print(f"  {x['result']:<8} {x['policy_id']} v{x['policy_version']} ({x['severity']}): {x['message']}")
    inc = [i for i in http.get(f"{api}/v3/incidents?limit=500").json()["items"] if i["trace_id"] == rep.trace_id]
    print("incidents:", json.dumps([{"id": i["id"], "title": i["title"], "severity": i["severity"],
                                     "root_span": i["root_cause"].get("span_id")} for i in inc], indent=1))
    print(f"\nUI: http://localhost:3000/runs/{rep.trace_id}   ·   http://localhost:3000/incidents")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
