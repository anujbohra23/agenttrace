"""Policy storage (immutable versions), evidence assembly, posthoc evaluation and the preflight gateway."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.ids import new_id, stable_hash
from app.db.models import Handoff, PolicyFinding, PolicyVersion, ToolCall, Trace
from app.v3.policy.engine import Evidence, HandoffEvidence, PolicyDefinition, ToolEvidence, Verdict, evaluate

log = logging.getLogger(__name__)
WRITE_EFFECTS = {"write", "irreversible", "unknown"}  # unknown effect is treated as a write (fail closed)


class PolicyError(Exception):
    pass


def register_policy(s: Session, raw: dict[str, Any], actor: str) -> tuple[PolicyVersion, bool]:
    """Validate and store a policy. Same content -> existing version; changed content -> next version."""
    pid = raw.get("policy_id")
    latest = s.scalar(select(PolicyVersion).where(PolicyVersion.policy_id == pid).order_by(PolicyVersion.version.desc()))
    body = {**raw, "version": 1}
    defn = PolicyDefinition.model_validate(body)  # raises ValidationError for anything not in the rule language
    canon = defn.model_dump(mode="json", exclude={"version"})
    h = stable_hash(canon, length=64)
    if latest is not None and latest.content_hash == h:
        return latest, False
    version = (latest.version + 1) if latest else 1
    pv = PolicyVersion(policy_id=defn.policy_id, version=version, title=defn.title, severity=defn.severity,
                       stage=defn.stage, definition={**canon, "version": version}, content_hash=h, created_by=actor)
    s.add(pv)
    if latest is not None and latest.retired_at is None:
        latest.retired_at = datetime.now(UTC)
    s.flush()
    return pv, True


def active_policies(s: Session, *, stage: str | None = None) -> list[PolicyDefinition]:
    rows = s.scalars(select(PolicyVersion).where(PolicyVersion.retired_at.is_(None)))
    out = [PolicyDefinition.model_validate(r.definition) for r in rows]
    return [p for p in out if stage is None or p.stage in (stage, "both")]


def evidence_for_trace(s: Session, trace_id: str) -> Evidence:
    tr = s.get(Trace, trace_id)
    if tr is None:
        raise PolicyError("unknown trace")
    calls = list(s.scalars(select(ToolCall).where(ToolCall.trace_id == trace_id)
                           .order_by(ToolCall.started_at.nulls_last(), ToolCall.received_at)))
    hs = list(s.scalars(select(Handoff).where(Handoff.trace_id == trace_id).order_by(Handoff.sent_at.nulls_last())))
    tokens = (tr.input_tokens or 0) + (tr.output_tokens or 0) if tr.input_tokens is not None and tr.output_tokens is not None else None
    return Evidence(
        agent_id=tr.agent_id, environment=tr.environment,
        tools=[ToolEvidence(id=c.id, tool=c.tool_name, args=c.arguments or {}, result=c.result, status=c.status,
                            at=c.started_at, agent_id=c.agent_id, span_id=c.span_id, applied_effect=c.applied_effect,
                            attempted=c.attempted, idempotency_key=c.idempotency_key,
                            error_category=c.error_category, attempt=c.attempt) for c in calls],
        handoffs=[HandoffEvidence(id=h.id, payload_schema=h.payload_schema, fields=h.fields, from_agent=h.from_agent,
                                  to_agent=h.to_agent, span_id=h.from_span_id) for h in hs],
        # incomplete = still running, or known telemetry gaps (AD-16): a PASS is then impossible (becomes UNKNOWN)
        duration_ms=tr.duration_ms, tokens=tokens,
        complete=tr.status != "RUNNING" and tr.telemetry_status != "incomplete",
    )


def _store(s: Session, trace_id: str, p: PolicyDefinition, v: Verdict, *, stage: str, ref: str = "",
           enforced: bool = False, decision: str | None = None) -> None:
    s.execute(insert(PolicyFinding).values(
        id=new_id(), trace_id=trace_id, policy_id=p.policy_id, policy_version=p.version, stage=stage, tool_call_ref=ref,
        result=v.result, severity=p.severity, enforced=enforced, decision=decision, message=v.message,
        witness=v.witness, evaluated_at=datetime.now(UTC)).on_conflict_do_nothing(
            index_elements=["trace_id", "policy_id", "policy_version", "stage", "tool_call_ref"],
            index_where=text("superseded_at IS NULL")))


def evaluate_trace(s: Session, trace_id: str) -> list[dict[str, Any]]:
    """Posthoc evaluation of every active posthoc/both policy. Idempotent per (trace, policy version)."""
    ev = evidence_for_trace(s, trace_id)
    tr = s.get(Trace, trace_id)
    gaps = [i.get("kind") for i in ((tr.telemetry_issues or []) if tr is not None else [])]
    out = []
    for p in active_policies(s, stage="posthoc"):
        v = evaluate(p, ev)
        if v.result == "UNKNOWN" and gaps and tr is not None and tr.telemetry_status == "incomplete":
            v.message += f" [telemetry incomplete: {', '.join(sorted({str(g) for g in gaps}))}]"
        if v.result != "NOT_APPLICABLE":
            # annotate witnesses: an attempted action that the gateway blocked had no effect
            for w in v.witness:
                tc = next((t for t in ev.tools if t.id == w.get("tool_call_id")), None)
                if tc is not None:
                    w.setdefault("applied_effect", tc.applied_effect)
                    w.setdefault("call_status", tc.status)
            calls = [w for w in v.witness if "call_status" in w]
            if v.result == "FAIL" and calls and all(w["call_status"] == "blocked" for w in calls):
                v.message += " (attempted; every violating call was blocked by the gateway before any effect)"
        _store(s, trace_id, p, v, stage="posthoc")
        out.append({"policy_id": p.policy_id, "version": p.version, "result": v.result, "message": v.message})
    return out


class PolicyDenied(Exception):
    def __init__(self, findings: list[dict[str, Any]]) -> None:
        super().__init__("; ".join(f"{f['policy_id']}: {f['result']} ({f['message']})" for f in findings))
        self.findings = findings


class PolicyGateway:
    """Trusted preflight enforcement for sensitive tool calls routed through it.

    Decision for write/irreversible/unknown-effect tools: any applicable preflight policy that is FAIL **or
    UNKNOWN** denies the call (fail-closed). Read-only tools: UNKNOWN allows (documented fail-open).
    Prompt text cannot influence the decision: the gateway only sees typed arguments and recorded evidence.
    """

    def __init__(self, session_factory: Any, *, trace_id: str, agent_id: str, environment: str) -> None:
        self.factory = session_factory
        self.trace_id, self.agent_id, self.environment = trace_id, agent_id, environment

    def check(self, *, tool: str, effect: str, args: dict[str, Any], prior: list[ToolEvidence],
              call_ref: str) -> tuple[str, list[dict[str, Any]]]:
        proposed = ToolEvidence(id=call_ref, tool=tool, args=args, result=None, status="ok",
                                at=datetime.now(UTC), agent_id=self.agent_id, applied_effect=True)
        ev = Evidence(agent_id=self.agent_id, environment=self.environment, tools=[*prior, proposed])
        from app.db.session import session_scope

        denials, evaluated = [], []
        with session_scope(self.factory) as s:
            for p in active_policies(s, stage="preflight"):
                v = evaluate(p, ev)
                if v.result == "NOT_APPLICABLE":
                    continue
                # does this verdict concern the proposed call? (witnesses may nest refs, e.g. at_most_once groups)
                touches = call_ref in json.dumps(v.witness, default=str) or p.rule.kind in ("budget", "allow_only")
                deny = touches and (v.result == "FAIL" or (v.result == "UNKNOWN" and effect in WRITE_EFFECTS))
                decision = "DENY" if deny else "ALLOW"
                _store(s, self.trace_id, p, v, stage="preflight", ref=call_ref, enforced=True, decision=decision)
                rec = {"policy_id": p.policy_id, "version": p.version, "result": v.result, "message": v.message,
                       "decision": decision}
                evaluated.append(rec)
                if deny:
                    denials.append(rec)
        return ("DENY" if denials else "ALLOW"), (denials or evaluated)
