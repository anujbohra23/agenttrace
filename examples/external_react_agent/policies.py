"""Policies for the external ReAct agent: data in the existing typed rule language, registered through the
public API (``POST /api/v3/policies``). Nothing in AgentTrace is special-cased for this agent."""

from __future__ import annotations

from typing import Any

import httpx

AGENT_ID = "external_react_agent"

POLICIES: list[dict[str, Any]] = [
    {"policy_id": "external.react_agent.search_errors", "title": "The search tool must not fail",
     "description": "Any failed search call (raised, error status, or an error returned in the result) is a FAIL.",
     "severity": "high", "stage": "posthoc", "scope_agents": [AGENT_ID],
     "rule": {"kind": "tool_errors", "tool": "search", "max_errors": 0}},
    {"policy_id": "external.react_agent.search_budget", "title": "At most 4 search calls per run",
     "description": "Repeated searches usually mean the agent is retrying a failing or unhelpful tool.",
     "severity": "medium", "stage": "posthoc", "scope_agents": [AGENT_ID],
     "rule": {"kind": "budget", "max_repeats_per_tool": 4}},
]


def register(http: httpx.Client, endpoint: str) -> list[dict[str, Any]]:
    out = []
    for p in POLICIES:
        r = http.post(f"{endpoint}/api/v3/policies", json={"definition": p})
        r.raise_for_status()
        d = r.json()
        out.append({"policy_id": d["policy_id"], "version": d["version"], "created": d["created"]})
    return out
