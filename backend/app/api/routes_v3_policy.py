"""V3 policy API: immutable policy versions, findings, draft policy tests, and simulated refund runs."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import ensure_trace_readable, get_db, not_found
from app.db.models import PolicyFinding, PolicyVersion, SimEffectAttempt, SimLedgerEntry, Trace
from app.v3.policy.engine import PolicyDefinition, evaluate
from app.v3.policy.service import evaluate_trace, evidence_for_trace, register_policy

router = APIRouter(prefix="/v3", tags=["v3-policy"])


def _pv(p: PolicyVersion) -> dict[str, Any]:
    return {"policy_id": p.policy_id, "version": p.version, "title": p.title, "severity": p.severity, "stage": p.stage,
            "definition": p.definition, "content_hash": p.content_hash, "created_by": p.created_by,
            "created_at": p.created_at.isoformat(), "retired_at": p.retired_at.isoformat() if p.retired_at else None}


def _finding(f: PolicyFinding) -> dict[str, Any]:
    return {"id": f.id, "trace_id": f.trace_id, "policy_id": f.policy_id, "policy_version": f.policy_version,
            "stage": f.stage, "tool_call_ref": f.tool_call_ref or None, "result": f.result, "severity": f.severity,
            "enforced": f.enforced, "decision": f.decision, "message": f.message, "witness": f.witness,
            "evaluated_at": f.evaluated_at.isoformat(), "kind": "observed_rule_evaluation",
            "superseded_at": f.superseded_at.isoformat() if f.superseded_at else None,
            "superseded_reason": f.superseded_reason}


def _invalid(exc: ValidationError) -> HTTPException:
    return HTTPException(422, detail={"code": "invalid_policy", "message": "policy is not valid in the rule language",
                                      "errors": [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()[:20]]})


@router.get("/policies")
def list_policies(include_retired: bool = False, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    q = select(PolicyVersion).order_by(PolicyVersion.policy_id, PolicyVersion.version.desc())
    if not include_retired:
        q = q.where(PolicyVersion.retired_at.is_(None))
    rows = list(db.scalars(q))
    counts = {(pid, v, r): n for pid, v, r, n in db.execute(
        select(PolicyFinding.policy_id, PolicyFinding.policy_version, PolicyFinding.result, func.count())
        .where(PolicyFinding.stage == "posthoc", PolicyFinding.superseded_at.is_(None))
        .group_by(PolicyFinding.policy_id, PolicyFinding.policy_version, PolicyFinding.result))}
    out = []
    for p in rows:
        c = {r: counts.get((p.policy_id, p.version, r), 0) for r in ("PASS", "FAIL", "UNKNOWN", "NOT_APPLICABLE")}
        out.append({**_pv(p), "posthoc_counts": c})
    return {"items": out}


class PolicyIn(BaseModel):
    definition: dict[str, Any]


@router.post("/policies")
def create_policy(body: PolicyIn, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    actor = (getattr(request.state, "auth", None) or {}).get("actor", "local-user")
    try:
        pv, created = register_policy(db, body.definition, str(actor))
    except ValidationError as exc:
        raise _invalid(exc) from exc
    return {**_pv(pv), "created": created}


class PolicyTestIn(BaseModel):
    definition: dict[str, Any]
    trace_ids: list[str] = Field(min_length=1, max_length=200)


@router.post("/policies/test")
def test_policy(body: PolicyTestIn, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """Dry-run a draft policy against recorded traces. Nothing is stored; nothing is executed."""
    try:
        p = PolicyDefinition.model_validate({**body.definition, "version": body.definition.get("version", 1)})
    except ValidationError as exc:
        raise _invalid(exc) from exc
    results: list[dict[str, Any]] = []
    for tid in body.trace_ids:
        tr = db.get(Trace, tid)
        if tr is None:
            results.append({"trace_id": tid, "result": "UNKNOWN", "message": "trace not found", "witness": []})
            continue
        v = evaluate(p, evidence_for_trace(db, tid))
        results.append({"trace_id": tid, "result": v.result, "message": v.message, "witness": v.witness,
                        "case_key": (tr.attributes or {}).get("case_key")})
    summary = {r: sum(1 for x in results if x["result"] == r) for r in ("PASS", "FAIL", "UNKNOWN", "NOT_APPLICABLE")}
    return {"policy_id": p.policy_id, "results": results, "summary": summary, "stored": False}


@router.get("/traces/{trace_id}/findings")
def trace_findings(trace_id: str, request: Request, include_superseded: bool = False,
                   db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """Current findings. ``include_superseded=true`` also returns findings replaced by re-evaluation (audit)."""
    ensure_trace_readable(request, db, trace_id)  # S1.2 read_own: 404 for anything not owned
    tr = db.get(Trace, trace_id)
    if tr is None:
        raise not_found("trace")
    q = select(PolicyFinding).where(PolicyFinding.trace_id == trace_id)
    if not include_superseded:
        q = q.where(PolicyFinding.superseded_at.is_(None))
    rows = db.scalars(q.order_by(PolicyFinding.stage, PolicyFinding.evaluated_at))
    sim = None
    env_id = (tr.attributes or {}).get("sim_env_id")
    if env_id:
        sim = {"env_id": env_id,
               "ledger": [{"order_id": e.order_id, "amount": e.amount, "idempotency_key": e.idempotency_key}
                          for e in db.scalars(select(SimLedgerEntry).where(SimLedgerEntry.env_id == env_id))],
               "attempts": [{"operation": a.operation, "order_id": a.order_id, "amount": a.amount, "outcome": a.outcome}
                            for a in db.scalars(select(SimEffectAttempt).where(SimEffectAttempt.env_id == env_id)
                                                .order_by(SimEffectAttempt.created_at))],
               "outcome": (tr.attributes or {}).get("outcome")}
    return {"items": [_finding(f) for f in rows], "simulator": sim}


@router.post("/traces/{trace_id}/evaluate-policies")
def evaluate_policies(trace_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    if db.get(Trace, trace_id) is None:
        raise not_found("trace")
    return {"results": evaluate_trace(db, trace_id)}


@router.get("/findings")
def list_findings(result: str | None = "FAIL", policy_id: str | None = None, stage: str | None = None,
                  limit: int = 100, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    q = (select(PolicyFinding).where(PolicyFinding.superseded_at.is_(None))
         .order_by(PolicyFinding.evaluated_at.desc()).limit(min(max(limit, 1), 500)))
    if result:
        q = q.where(PolicyFinding.result == result)
    if policy_id:
        q = q.where(PolicyFinding.policy_id == policy_id)
    if stage:
        q = q.where(PolicyFinding.stage == stage)
    return {"items": [_finding(f) for f in db.scalars(q)]}


class RefundRunIn(BaseModel):
    case_key: str = Field(max_length=64)
    config: dict[str, Any] = Field(default_factory=dict)
    use_active: bool = True  # overrides apply on top of the active (approved) registry version


def _resolve(request: Request, agent_id: str, overrides: dict[str, Any], use_active: bool) -> dict[str, Any]:
    if not use_active:
        return overrides
    from app.db.session import session_scope
    from app.registry.service import ensure_baseline, get_active
    from app.v3.adapters_install import install_all

    install_all()
    with session_scope(request.app.state.session_factory) as s:
        ensure_baseline(s, agent_id)
        active = get_active(s, agent_id)
        return {**(dict(active[1].config) if active else {}), **overrides}


@router.get("/refund/cases")
def refund_cases() -> dict[str, Any]:
    from refund_agent.scenarios import CASES, DATASET_NAME, DATASET_VERSION, HOLDOUT, OPTIMIZATION

    return {"dataset": DATASET_NAME, "version": DATASET_VERSION, "synthetic": True,
            "items": [{"case_key": c["case_key"], "tags": c["tags"], "message": c["message"],
                       "partition": "holdout" if c["case_key"] in HOLDOUT else "optimization" if c["case_key"] in OPTIMIZATION else None}
                      for c in CASES]}


@router.post("/refund/run")
def refund_run(body: RefundRunIn, request: Request) -> dict[str, Any]:
    """Run one synthetic scenario against a fresh simulator. Rules interpreter only (no model call) so it
    completes in-request; model-backed runs go through the job queue."""
    from refund_agent.config import RefundAgentConfig
    from refund_agent.runner import run_case
    from refund_agent.scenarios import CASES

    case = next((c for c in CASES if c["case_key"] == body.case_key), None)
    if case is None:
        raise not_found("refund case")
    try:
        cfg = RefundAgentConfig.model_validate(_resolve(request, "refund_agent", body.config, body.use_active))
    except ValidationError as exc:
        raise HTTPException(422, detail={"code": "invalid_config", "message": str(exc)[:500]}) from exc
    if cfg.interpreter != "rules":
        raise HTTPException(422, detail={"code": "use_job_queue", "message": "llm interpreter runs must be queued"})
    return run_case(request.app.state.session_factory, case, cfg, environment="sandbox", purpose="run")


# ---- incidents & causal localization ----------------------------------------------------------------


def _incident(i: Any) -> dict[str, Any]:
    return {"id": i.id, "trace_id": i.trace_id, "workflow_id": i.workflow_id, "agent_id": i.agent_id, "kind": i.kind,
            "severity": i.severity, "status": i.status, "title": i.title, "summary": i.summary,
            "root_cause": i.root_cause, "basis": i.basis, "created_at": i.created_at.isoformat(),
            "updated_at": i.updated_at.isoformat()}


@router.get("/incidents")
def list_incidents(status: str | None = None, kind: str | None = None, limit: int = 100,
                   db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    from app.db.models import Incident

    q = select(Incident).order_by(Incident.created_at.desc()).limit(min(max(limit, 1), 500))
    if status:
        q = q.where(Incident.status == status)
    if kind:
        q = q.where(Incident.kind == kind)
    counts = dict(db.execute(select(Incident.status, func.count()).group_by(Incident.status)).all())
    return {"items": [_incident(i) for i in db.scalars(q)], "counts": counts}


@router.get("/incidents/{incident_id}")
def get_incident(incident_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    from app.db.models import Incident

    i = db.get(Incident, incident_id)
    if i is None:
        raise not_found("incident")
    return {**_incident(i), "evidence": i.evidence}


class IncidentStatusIn(BaseModel):
    status: str = Field(pattern="^(open|acknowledged|resolved)$")


@router.post("/incidents/{incident_id}/status")
def set_incident_status(incident_id: str, body: IncidentStatusIn, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    from datetime import UTC, datetime

    from app.db.models import Incident

    i = db.get(Incident, incident_id)
    if i is None:
        raise not_found("incident")
    i.status, i.updated_at = body.status, datetime.now(UTC)
    return _incident(i)


@router.get("/traces/{trace_id}/localization")
def trace_localization(trace_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    from app.v3 import causal

    try:
        return causal.localize(db, trace_id)
    except LookupError as exc:
        raise not_found("trace") from exc


class WorkflowRunIn(BaseModel):
    case_key: str = Field(max_length=64)
    config: dict[str, Any] = Field(default_factory=dict)
    use_active: bool = True


@router.get("/workflow/cases")
def workflow_cases() -> dict[str, Any]:
    from finance_workflow.cases import DATASET_NAME, DATASET_VERSION, all_cases

    return {"dataset": DATASET_NAME, "version": DATASET_VERSION, "synthetic": True,
            "items": [{"case_key": c["case_key"], "company": c["company"], "year": c["year"], "tags": c["tags"],
                       "injected": c["inject"] is not None} for c in all_cases()]}


@router.post("/workflow/run")
def workflow_run(body: WorkflowRunIn, request: Request) -> dict[str, Any]:
    """Deterministic (no model calls) multi-agent run on the synthetic corpus."""
    from finance_workflow.config import FinanceWorkflowConfig
    from finance_workflow.runner import case_by_key, run_case

    try:
        case = case_by_key(body.case_key)
    except StopIteration as exc:
        raise not_found("workflow case") from exc
    try:
        cfg = FinanceWorkflowConfig.model_validate(_resolve(request, "finance_report_workflow", body.config, body.use_active))
    except ValidationError as exc:
        raise HTTPException(422, detail={"code": "invalid_config", "message": str(exc)[:500]}) from exc
    r = run_case(request.app.state.session_factory, case, cfg)
    return {k: r[k] for k in ("trace_id", "case_key", "output", "correct", "policy_failures", "error")} | {
        "localization": {"status": r["localization"]["status"], "root": r["localization"]["root"]}}
