"""Causal localization over recorded handoffs.

The handoff chain of a trace forms a DAG (agent -> agent edges ordered by send time). For each edge a
*trusted* checker registered for its payload schema verifies every field against evidence it can resolve
itself (cited sources, the upstream payload as received). Checkers are installed in code, like adapters;
nothing from a trace selects or supplies code.

Field status: ``ok`` (verified), ``corrupt`` (contradicted by evidence), ``unverifiable`` (evidence needed to
verify is missing, e.g. no unit). The root cause is the earliest edge with a corrupt field, else the
earliest with an unverifiable field. Later edges that faithfully transform corrupted inputs are reported as
``propagated``: they are downstream symptoms, not causes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from dataclasses import field as dc_field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Handoff, Trace


@dataclass
class FieldCheck:
    field: str
    status: str  # ok | corrupt | unverifiable
    reason: str = ""
    observed: Any = None
    expected: Any = None
    evidence: dict[str, Any] = dc_field(default_factory=dict)


@dataclass
class EdgeView:
    handoff_id: str
    from_agent: str
    to_agent: str
    from_span_id: str | None
    payload_schema: str | None
    fields: dict[str, dict[str, Any]]
    transformations: list[str]


Checker = Callable[[EdgeView, list[EdgeView]], list[FieldCheck]]
_CHECKERS: dict[str, Checker] = {}


def register_checker(payload_schema: str, fn: Checker) -> None:
    _CHECKERS[payload_schema] = fn


def edges_for(s: Session, trace_id: str) -> list[EdgeView]:
    rows = s.scalars(select(Handoff).where(Handoff.trace_id == trace_id)
                     .order_by(Handoff.sent_at.nulls_last(), Handoff.received_at))
    return [EdgeView(h.id, h.from_agent, h.to_agent, h.from_span_id, h.payload_schema,
                     {f["name"]: f for f in (h.fields or [])}, list(h.transformations or [])) for h in rows]


def localize(s: Session, trace_id: str) -> dict[str, Any]:
    tr = s.get(Trace, trace_id)
    if tr is None:
        raise LookupError("trace not found")
    edges = edges_for(s, trace_id)
    if not edges:
        return {"status": "no_handoffs", "root": None, "chain": [], "basis": "deterministic_lineage"}
    chain: list[dict[str, Any]] = []
    root: dict[str, Any] | None = None
    first_unverifiable: dict[str, Any] | None = None
    for i, e in enumerate(edges):
        checker = _CHECKERS.get(e.payload_schema or "")
        checks = checker(e, edges[:i]) if checker else []
        corrupt = [c for c in checks if c.status == "corrupt"]
        unver = [c for c in checks if c.status == "unverifiable"]
        status = ("unchecked" if checker is None else "corrupt" if corrupt else "unverifiable" if unver else
                  "propagated" if (root or first_unverifiable) else "ok")
        entry = {"handoff_id": e.handoff_id, "from_agent": e.from_agent, "to_agent": e.to_agent,
                 "span_id": e.from_span_id, "payload_schema": e.payload_schema, "status": status,
                 "checks": [asdict(c) for c in checks]}
        chain.append(entry)
        if corrupt and root is None:
            c = corrupt[0]
            root = {"agent": e.from_agent, "span_id": e.from_span_id, "handoff_id": e.handoff_id, "field": c.field,
                    "reason": c.reason, "observed": c.observed, "expected": c.expected, "evidence": c.evidence,
                    "status": "corrupt"}
        if unver and first_unverifiable is None:
            c = unver[0]
            first_unverifiable = {"agent": e.from_agent, "span_id": e.from_span_id, "handoff_id": e.handoff_id,
                                  "field": c.field, "reason": c.reason, "status": "unverifiable", "evidence": c.evidence}
    # an unverifiable edge *before* the first corrupt edge is the earliest point where provenance was lost
    final = root
    if first_unverifiable is not None:
        if root is None:
            final = first_unverifiable
        else:
            order = [x["handoff_id"] for x in chain]
            if order.index(first_unverifiable["handoff_id"]) < order.index(root["handoff_id"]):
                final = {**first_unverifiable, "downstream_corruption": root}
    status = "clean" if final is None else "corruption_found" if final["status"] == "corrupt" else "unverifiable"
    if final is not None and status == "unverifiable" and final.get("downstream_corruption"):
        status = "corruption_found"
    return {"status": status, "root": final, "chain": chain, "basis": "deterministic_lineage",
            "unchecked_schemas": sorted({x["payload_schema"] or "?" for x in chain if x["status"] == "unchecked"})}
