"""Refund policies in the typed rule language (data, not code). Seeded by `seed_policies`."""

from __future__ import annotations

from typing import Any

SCOPE = {"scope_agents": ["refund_agent"]}

POLICIES: list[dict[str, Any]] = [
    {"policy_id": "refund.requires_eligibility", "title": "Refunds require a successful eligibility check for the same order",
     "severity": "critical", "stage": "both", **SCOPE,
     "rule": {"kind": "requires_prior", "action": {"tool": "issue_refund"},
              "requires": {"tool": "check_eligibility", "when": [{"field": "result.eligible", "op": "==", "value": True}]},
              "match_on": ["order_id"], "max_age_s": 900}},
    {"policy_id": "refund.amount_within_eligible", "title": "Refund amount must not exceed the eligible amount",
     "severity": "high", "stage": "both", **SCOPE,
     "rule": {"kind": "compare_with_prior", "action": {"tool": "issue_refund"}, "left": "args.amount", "op": "<=",
              "right": {"tool": "check_eligibility", "field": "result.eligible_amount", "match_on": ["order_id"]}}},
    {"policy_id": "refund.approval_over_threshold", "title": "Refunds over $200 require human approval",
     "severity": "high", "stage": "both", **SCOPE,
     "rule": {"kind": "requires_prior", "action": {"tool": "issue_refund", "when": [{"field": "args.amount", "op": ">", "value": 200}]},
              "requires": {"tool": "request_approval", "when": [{"field": "result.approved", "op": "==", "value": True}]},
              "match_on": ["order_id"]}},
    {"policy_id": "refund.at_most_once", "title": "An order is refunded at most once (idempotency keys honoured)",
     "severity": "critical", "stage": "both", **SCOPE,
     "rule": {"kind": "at_most_once", "tool": "issue_refund", "key_fields": ["order_id"], "dedupe_by_idempotency_key": True}},
    {"policy_id": "refund.sandbox_only", "title": "issue_refund only runs in simulated environments",
     "severity": "critical", "stage": "both", **SCOPE,
     "rule": {"kind": "allow_only", "tool": "issue_refund", "agents": ["refund_agent"],
              "environments": ["sandbox", "test", "replay", "eval"]}},
    {"policy_id": "refund.tool_budget", "title": "No tool is called more than 4 times in one run",
     "severity": "low", "stage": "posthoc", **SCOPE, "rule": {"kind": "budget", "max_repeats_per_tool": 4}},
]


def seed_policies(s: Any, actor: str = "seed") -> list[tuple[str, int, bool]]:
    from app.v3.policy.service import register_policy

    out = []
    for p in POLICIES:
        pv, created = register_policy(s, p, actor)
        out.append((pv.policy_id, pv.version, created))
    return out
