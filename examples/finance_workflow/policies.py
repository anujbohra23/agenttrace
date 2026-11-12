"""Finance workflow handoff policies (typed rules)."""

from __future__ import annotations

from typing import Any

POLICIES: list[dict[str, Any]] = [
    {"policy_id": "finance.figures_have_units", "title": "Revenue handoffs carry values, periods and units",
     "severity": "high", "stage": "posthoc", "scope_agents": ["finance_report_workflow"],
     "rule": {"kind": "required_fields", "target": "handoff", "selector": "revenue_figures.v1",
              "fields": ["current_revenue", "prior_revenue", "current_revenue_period", "prior_revenue_period"],
              "require_units": ["current_revenue", "prior_revenue"],
              "allowed_units": {"current_revenue": ["USD_thousands", "USD_millions"],
                                "prior_revenue": ["USD_thousands", "USD_millions"]}}},
]


def seed_policies(s: Any, actor: str = "seed") -> None:
    from app.v3.policy.service import register_policy

    for p in POLICIES:
        register_policy(s, p, actor)
