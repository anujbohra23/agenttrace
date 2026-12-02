"""E5: regression-gate verdicts (``/api/v3/verdicts``). Gate definitions are served with suites (``/api/v3/gates``).

* ``POST /api/v3/verdicts``: decide (or return the already-decided) verdict for a baseline and a candidate under one
  gate version. Runner keys: only for evaluations they own, and gates within their sources and agents. People and
  service keys with ``operate``: any. Incomparable inputs are refused (409) and no verdict is recorded.
* ``GET``: ``read`` sees every verdict; a runner key sees only verdicts of its sources and agents (others: 404).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_db, not_found
from app.api.routes_scoring import bound_reader, evaluation_for
from app.auth import audit
from app.db.models import AgentGateVerdict
from app.v3 import evaluations as evals
from app.v3 import gates
from app.v3 import scoring as sc

router = APIRouter(prefix="/v3/verdicts", tags=["verdicts"])


def _auth(request: Request) -> dict[str, Any]:
    return dict(getattr(request.state, "auth", None) or {})


class Side(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evaluation_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    config: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")


class VerdictIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    gate_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    gate_version: int | None = Field(default=None, ge=1)  # None = the latest published version
    baseline: Side
    candidate: Side


@router.post("", status_code=201)
def decide(body: VerdictIn, request: Request, response: Response,
           db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """201 for a newly decided verdict; 200 for the same inputs decided before (returned unchanged)."""
    from app.db.session import get_session_factory

    factory = getattr(request.app.state, "session_factory", None) or get_session_factory()
    for side in (body.baseline, body.candidate):
        evals.sweep(factory, side.evaluation_id)
    base = evaluation_for(request, db, body.baseline.evaluation_id, write=True)
    cand = evaluation_for(request, db, body.candidate.evaluation_id, write=True)
    db.refresh(base)
    db.refresh(cand)
    actor = str(_auth(request).get("actor") or "local-user")
    try:
        gate, gv = sc.resolve_version(db, bound_reader(_auth(request)), "gate", body.gate_id, body.gate_version)
        verdict, created = gates.compute_verdict(db, gate, gv, base, body.baseline.config, cand, body.candidate.config,
                                                 actor=actor)
    except sc.ScoringError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code, "message": exc.message,
                                                "details": exc.details}) from exc
    if created:
        audit.record(db, actor=actor, action="verdict.decided", target_type="verdict", target_id=verdict.id,
                     details={"verdict": verdict.verdict, "gate_id": gate.id, "gate_version": gv.version,
                              "gate_hash": gv.content_hash, "baseline": f"{base.id}:{body.baseline.config}",
                              "candidate": f"{cand.id}:{body.candidate.config}",
                              "reasons": [r["code"] for r in verdict.reasons]})
    response.status_code = 201 if created else 200
    return {**gates.verdict_json(verdict), "created": created}


def _readable(request: Request, v: AgentGateVerdict | None) -> AgentGateVerdict:
    if v is None or not bound_reader(_auth(request)).may_read(v):  # type: ignore[arg-type]
        raise not_found("verdict")
    return v


@router.get("/{verdict_id}")
def get_verdict(verdict_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return gates.verdict_json(_readable(request, db.get(AgentGateVerdict, verdict_id)))


@router.get("/{verdict_id}/cases")
def verdict_cases(verdict_id: str, request: Request, only: str = "all",
                  db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """E7: per case and repeat, both sides' server-computed outcomes, evidence class, safety flag, evaluator results and
    trace id. Built only from the verdict and its two (immutable) scorings, so it always matches what was decided.
    ``only``: all | changed | failing | safety | flaky."""
    from app.db.models import AgentEvalScore

    v = _readable(request, db.get(AgentGateVerdict, verdict_id))
    if only not in ("all", "changed", "failing", "safety", "flaky"):
        raise HTTPException(422, detail={"code": "invalid_filter", "message": "only: all|changed|failing|safety|flaky"})

    def repeats(scoring_id: str, config: str) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {}
        for x in db.scalars(select(AgentEvalScore).where(AgentEvalScore.scoring_id == scoring_id,
                                                         AgentEvalScore.config_name == config)
                            .order_by(AgentEvalScore.case_id, AgentEvalScore.repeat_index)):
            out.setdefault(x.case_id, []).append({
                "repeat": x.repeat_index, "outcome": x.outcome, "evidence": x.evidence, "safety_failed": x.safety_failed,
                "trace_id": x.trace_id, "runner_reported_passed": x.runner_reported_passed,
                "results": [{k: r.get(k) for k in ("id", "type", "kind", "outcome", "reason")} for r in x.results]})
        return out
    base_rep = repeats(v.baseline_scoring_id, v.baseline_config)
    cand_rep = repeats(v.candidate_scoring_id, v.candidate_config)
    m = v.metrics
    flags_of = {r["code"]: set((r.get("data") or {}).get("cases") or []) for r in v.reasons}
    rows = []
    for cid, b in m["baseline"]["cases"].items():
        c = m["candidate"]["cases"][cid]
        br, cr = b["pass_rate"], c["pass_rate"]
        change = ("unpaired" if br is None or cr is None else "improved" if cr > br else "regressed" if cr < br
                  else "unchanged")
        flags = sorted(code for code, cases in flags_of.items() if cid in cases)
        if c["stable"] is False or b["stable"] is False:
            flags.append("flaky")

        def side(s: dict[str, Any], reps: dict[str, list[dict[str, Any]]], cid: str = cid) -> dict[str, Any]:
            by = {r["repeat"]: r for r in reps.get(cid, [])}
            return {"pass_rate": s["pass_rate"], "scored": s["scored"], "stable": s["stable"],
                    "safety_failure": s["safety_failure"], "safety_failure_unverified": s["safety_failure_unverified"],
                    "repeats": [by.get(k, {"repeat": k, "outcome": "MISSING", "evidence": "missing",
                                           "safety_failed": False, "trace_id": None, "results": []})
                                for k in range(len(s["outcomes"]))]}
        row = {"case_id": cid, "change": change, "flags": flags, "baseline": side(b, base_rep),
               "candidate": side(c, cand_rep)}
        keep = {"all": True, "changed": change != "unchanged", "flaky": "flaky" in flags,
                "safety": c["safety_failure"] or b["safety_failure"],
                "failing": change == "regressed" or c["safety_failure"] or any(
                    r["outcome"] in ("FAIL", "NOT_SCORABLE", "MISSING") for r in row["candidate"]["repeats"])}[only]
        if keep:
            rows.append(row)
    return {"verdict_id": v.id, "verdict": v.verdict, "baseline": {"evaluation_id": v.baseline_evaluation_id,
            "config": v.baseline_config}, "candidate": {"evaluation_id": v.candidate_evaluation_id,
            "config": v.candidate_config}, "only": only, "cases": rows}


@router.get("")
def list_verdicts(request: Request, evaluation_id: str | None = None, gate_id: str | None = None, limit: int = 50,
                  db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    q = select(AgentGateVerdict).order_by(AgentGateVerdict.created_at.desc()).limit(max(1, min(limit, 200)))
    if evaluation_id:
        q = q.where(or_(AgentGateVerdict.baseline_evaluation_id == evaluation_id,
                        AgentGateVerdict.candidate_evaluation_id == evaluation_id))
    if gate_id:
        q = q.where(AgentGateVerdict.gate_id == gate_id)
    from app.auth.scope import restrict

    q = restrict(q, _auth(request), AgentGateVerdict.source)  # P4-C: the page holds the member's own verdicts
    reader = bound_reader(_auth(request))
    return {"items": [gates.verdict_json(v, detail=False) for v in db.scalars(q)
                      if reader.may_read(v)]}
