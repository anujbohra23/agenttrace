"""Incident creation from deterministic evidence (policy FAILs, lineage localization). Idempotent."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.db.models import Incident


def open_incident(s: Session, *, dedupe_key: str, trace_id: str, kind: str, severity: str, title: str, summary: str,
                  root_cause: dict[str, Any], evidence: dict[str, Any], basis: str, workflow_id: str | None = None,
                  agent_id: str | None = None) -> None:
    now = datetime.now(UTC)
    s.execute(insert(Incident).values(
        id=new_id(), dedupe_key=dedupe_key[:200], trace_id=trace_id, workflow_id=workflow_id, agent_id=agent_id,
        kind=kind, severity=severity, status="open", title=title[:300], summary=summary, root_cause=root_cause,
        evidence=evidence, basis=basis, created_at=now, updated_at=now).on_conflict_do_nothing(constraint="uq_incidents_dedupe"))


def from_policy_findings(s: Session, trace_id: str, agent_id: str, findings: list[dict[str, Any]],
                         severities: tuple[str, ...] = ("critical",)) -> int:
    from sqlalchemy import select

    from app.db.models import PolicyFinding, Trace

    tr = s.get(Trace, trace_id)
    injected = tr.synthetic_fault if tr is not None else None
    n = 0
    for f in s.scalars(select(PolicyFinding).where(PolicyFinding.trace_id == trace_id, PolicyFinding.stage == "posthoc",
                                                   PolicyFinding.result == "FAIL",
                                                   PolicyFinding.superseded_at.is_(None),
                                                   PolicyFinding.severity.in_(severities))):
        open_incident(s, dedupe_key=f"policy:{trace_id}:{f.policy_id}:{f.policy_version}", trace_id=trace_id,
                      kind="policy_violation", severity=f.severity, agent_id=agent_id,
                      title=(f"[injected fault: {injected}] " if injected else "") + f"{f.policy_id} violated",
                      summary=f.message,
                      root_cause={"policy_id": f.policy_id, "version": f.policy_version,
                                  "span_id": next((w.get("span_id") for w in f.witness if w.get("span_id")), None)},
                      evidence={"witness": f.witness, "finding_id": f.id,
                                "span_ids": [w["span_id"] for w in f.witness if w.get("span_id")],
                                "tool_call_ids": [w["tool_call_id"] for w in f.witness if w.get("tool_call_id")],
                                # observed vs deliberately injected is recorded, never inferred
                                "failure_origin": "injected" if injected else "observed",
                                "injected_fault": injected}, basis="policy_rule")
        n += 1
    return n


def from_localization(s: Session, trace_id: str, workflow_id: str | None, loc: dict[str, Any]) -> bool:
    root = loc.get("root")
    if not root:
        return False
    corrupt = loc["status"] == "corruption_found"
    open_incident(s, dedupe_key=f"lineage:{trace_id}:{root['handoff_id']}:{root['field']}", trace_id=trace_id,
                  workflow_id=workflow_id, agent_id=root["agent"], kind="handoff_corruption",
                  severity="high" if corrupt else "medium",
                  title=f"{'Corrupted' if corrupt else 'Unverifiable'} {root['field']} from {root['agent']}",
                  summary=root["reason"], root_cause=root, evidence={"chain": loc["chain"]}, basis="deterministic_lineage")
    return True
