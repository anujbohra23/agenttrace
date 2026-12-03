"""I1 API: diagnoses of scored evaluations, and dataset roles (holdout).

* ``POST /api/v3/agent-diagnoses`` (operate) queues a diagnosis (202, idempotent with ``idempotency_key``);
* ``GET /api/v3/agent-diagnoses[?evaluation_id=]``, ``GET /api/v3/agent-diagnoses/{id}`` (read);
* ``POST /api/v3/datasets/{id}/role`` (operate) marks a dataset as ``holdout`` (permanent);
  ``GET /api/v3/datasets/{id}/role`` (read).

Runner and SDK keys can't call these: they never hold ``operate``, and diagnosis reads aren't in their allow-lists.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.auth import audit
from app.core.config import require_model_features
from app.db.models import (
    AgentDataset,
    AgentDatasetRole,
    AgentDiagnosis,
    AgentEvaluation,
    ImprovementProposal,
    ProposalGeneration,
)
from app.improve import diagnosis as dg
from app.improve import proposals as pr
from app.v3 import evaluations as evs

router = APIRouter(prefix="/v3", tags=["improve"])


def _auth(request: Request) -> dict[str, Any]:
    return dict(getattr(request.state, "auth", None) or {})


def _actor(request: Request) -> str:
    return str(_auth(request).get("actor") or "local-user")


def _fail(exc: dg.DiagnosisError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": exc.message, "details": exc.details})


class DiagnosisIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evaluation_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    scoring_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    config_name: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    case_ids: list[str] | None = Field(default=None, max_length=50)
    idempotency_key: str | None = Field(default=None, max_length=128)


@router.post("/agent-diagnoses", status_code=202)
def request_diagnosis(body: DiagnosisIn, request: Request,
                      db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    require_model_features()  # P4-C: a diagnosis is one model call; never faked when no model is configured
    try:
        d, created = dg.create(db, _auth(request), evaluation_id=body.evaluation_id, scoring_id=body.scoring_id,
                               config_name=body.config_name, case_ids=body.case_ids,
                               idempotency_key=body.idempotency_key, actor=_actor(request))
    except dg.DiagnosisError as exc:
        raise _fail(exc) from exc
    if created:
        audit.record(db, actor=_actor(request), action="diagnosis.requested", target_type="diagnosis", target_id=d.id,
                     details={"evaluation_id": d.evaluation_id, "config": d.config_name, "model": d.model})
    return {**dg.to_json(d, detail=False), "created": created}


def _visible(db: Session, request: Request, d: AgentDiagnosis | None) -> AgentDiagnosis:
    if d is None or not evs.readable(db, _auth(request), db.get(AgentEvaluation, d.evaluation_id)):
        raise HTTPException(404, detail={"code": "not_found", "message": "diagnosis not found"})
    return d


def _readable_evaluations(q: Any, auth: dict[str, Any], evaluation_column: Any) -> Any:
    """W3: ``evs.readable`` as SQL, so a page and its total count only readable records: people and keys with
    ``read`` see every evaluation; an evaluate-only (runner) key only its own."""
    q = q.join(AgentEvaluation, AgentEvaluation.id == evaluation_column)
    if auth.get("member_sources") is not None:  # P4-C: a source-scoped member, their sources' evaluations only
        q = q.where(AgentEvaluation.source.in_(auth["member_sources"]))
    if auth.get("evaluate_only"):
        q = q.where(AgentEvaluation.runner_key_id == auth.get("key_id"))
    return q


@router.get("/agent-diagnoses")
def list_diagnoses(request: Request, evaluation_id: str | None = Query(default=None, pattern=r"^[0-9a-f]{32}$"),
                   agent_id: str | None = Query(default=None, max_length=64),
                   source: str | None = Query(default=None, max_length=64),
                   limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0, le=100_000),
                   db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """Newest first. W3: across evaluations, filtered by agent and source, paged with a total; each item says how
    many proposal generations it produced. Readability is the evaluation's, as before."""
    from sqlalchemy import func

    q = _readable_evaluations(select(AgentDiagnosis), _auth(request), AgentDiagnosis.evaluation_id)
    if evaluation_id:
        q = q.where(AgentDiagnosis.evaluation_id == evaluation_id)
    if agent_id:
        q = q.where(AgentDiagnosis.agent_id == agent_id)
    if source:
        q = q.where(AgentDiagnosis.source == source)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    page = list(db.scalars(q.order_by(AgentDiagnosis.created_at.desc(), AgentDiagnosis.id).limit(limit).offset(offset)))
    gens = dict(db.execute(select(ProposalGeneration.diagnosis_id, func.count()).where(
        ProposalGeneration.diagnosis_id.in_([d.id for d in page])).group_by(ProposalGeneration.diagnosis_id)).all()) \
        if page else {}
    return {"items": [{**dg.to_json(d, detail=False), "generation_count": int(gens.get(d.id, 0))} for d in page],
            "total": total, "limit": limit, "offset": offset}


@router.get("/agent-diagnoses/{diagnosis_id}")
def get_diagnosis(diagnosis_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return dg.to_json(_visible(db, request, db.get(AgentDiagnosis, diagnosis_id)))


class RoleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["holdout"]


@router.post("/datasets/{dataset_id}/role", status_code=201)
def assign_role(dataset_id: str, body: RoleIn, request: Request,
                db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    if db.get(AgentDataset, dataset_id) is None:
        raise HTTPException(404, detail={"code": "not_found", "message": "dataset not found"})
    existing = db.get(AgentDatasetRole, dataset_id)
    if existing is not None:
        if existing.role != body.role:
            raise HTTPException(409, detail={"code": "role_assigned", "message": f"the dataset is already {existing.role}"})
        return {"dataset_id": dataset_id, "role": existing.role, "created": False}
    db.add(AgentDatasetRole(dataset_id=dataset_id, role=body.role, created_by=_actor(request)[:64]))
    audit.record(db, actor=_actor(request), action="dataset.role_assigned", target_type="dataset", target_id=dataset_id,
                 details={"role": body.role})
    return {"dataset_id": dataset_id, "role": body.role, "created": True}


@router.get("/datasets/{dataset_id}/role")
def get_role(dataset_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    from app.v3 import datasets as ds

    d = db.get(AgentDataset, dataset_id)
    if d is None or not ds.Reader.from_auth(_auth(request)).may_read(d):
        raise HTTPException(404, detail={"code": "not_found", "message": "dataset not found"})
    r = db.get(AgentDatasetRole, dataset_id)
    return {"dataset_id": dataset_id, "role": r.role if r else None}


# ---- I2: proposal generations, proposals, review ------------------------------------------------------------------

def _pfail(exc: Exception) -> HTTPException:
    e: Any = exc
    return HTTPException(e.status, detail={"code": e.code, "message": e.message, "details": e.details})


class GenerationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    diagnosis_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    surface_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    surface_version: int | None = Field(default=None, ge=1)
    candidates: int = Field(default=3, ge=1, le=pr.MAX_REQUESTED)
    select_k: int = Field(default=3, ge=1, le=pr.MAX_SELECT)
    idempotency_key: str | None = Field(default=None, max_length=128)


class ManualIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    diagnosis_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    surface_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    surface_version: int | None = Field(default=None, ge=1)
    candidates: list[dict[str, Any]] = Field(min_length=1, max_length=pr.MAX_REQUESTED)
    idempotency_key: str | None = Field(default=None, max_length=128)


@router.post("/proposal-generations", status_code=202)
def request_generation(body: GenerationIn, request: Request,
                       db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    require_model_features()  # P4-C (manual, human-authored proposals stay available)
    try:
        g, created = pr.request_generation(db, _auth(request), diagnosis_id=body.diagnosis_id, surface_id=body.surface_id,
                                           surface_version=body.surface_version, requested=body.candidates,
                                           select_k=body.select_k, idempotency_key=body.idempotency_key,
                                           actor=_actor(request))
    except pr.ProposalError as exc:
        raise _pfail(exc) from exc
    if created:
        audit.record(db, actor=_actor(request), action="proposals.requested", target_type="proposal_generation",
                     target_id=g.id, details={"diagnosis_id": g.diagnosis_id, "author": g.author})
    return {**pr.generation_json(g), "created": created}


@router.post("/proposal-generations/manual", status_code=201)
def author_manually(body: ManualIn, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    from pydantic import ValidationError

    try:
        g, created = pr.author_manually(db, _auth(request), diagnosis_id=body.diagnosis_id, surface_id=body.surface_id,
                                        surface_version=body.surface_version, candidates=body.candidates,
                                        idempotency_key=body.idempotency_key, actor=_actor(request))
    except pr.ProposalError as exc:
        raise _pfail(exc) from exc
    except ValidationError as exc:
        raise HTTPException(422, detail={"code": "invalid_candidate", "message": "a candidate is malformed",
                                         "details": [{"loc": ".".join(map(str, e["loc"])), "error": e["msg"]}
                                                     for e in exc.errors(include_url=False)][:20]}) from exc
    if created:
        audit.record(db, actor=_actor(request), action="proposals.requested", target_type="proposal_generation",
                     target_id=g.id, details={"diagnosis_id": g.diagnosis_id, "author": g.author})
    return _with_experiments(db, {**pr.generation_json(g, _proposals(db, g.id)), "created": created})


def _proposals(db: Session, generation_id: str) -> list[ImprovementProposal]:
    return list(db.scalars(select(ImprovementProposal).where(ImprovementProposal.generation_id == generation_id)))


def _with_experiments(db: Session, out: dict[str, Any]) -> dict[str, Any]:
    """I3: each proposal's experiments (status and the separate results), newest first; none = not run."""
    from app.db.models import ImprovementExperiment

    for p in out.get("proposals") or ([out] if "screen_status" in out else []):
        xs = db.scalars(select(ImprovementExperiment).where(ImprovementExperiment.proposal_id == p["id"])
                        .order_by(ImprovementExperiment.created_at.desc()))
        p["experiments"] = [{"id": x.id, "status": x.status, "gate_verdict": x.gate_verdict,
                             "measured_outcome": x.measured_outcome, "created_at": x.created_at} for x in xs]
    return out


def _readable_generation(db: Session, request: Request, g: ProposalGeneration | None) -> ProposalGeneration:
    if g is None or not evs.readable(db, _auth(request), db.get(AgentEvaluation, g.evaluation_id)):
        raise HTTPException(404, detail={"code": "not_found", "message": "proposal generation not found"})
    return g


@router.get("/proposal-generations")
def list_generations(request: Request, diagnosis_id: str | None = Query(default=None, pattern=r"^[0-9a-f]{32}$"),
                     db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    q = select(ProposalGeneration).order_by(ProposalGeneration.created_at.desc()).limit(100)
    if diagnosis_id:
        q = q.where(ProposalGeneration.diagnosis_id == diagnosis_id)
    auth = _auth(request)
    return {"items": [pr.generation_json(g) for g in db.scalars(q)
                      if evs.readable(db, auth, db.get(AgentEvaluation, g.evaluation_id))]}


@router.get("/proposal-generations/{generation_id}")
def get_generation(generation_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    g = _readable_generation(db, request, db.get(ProposalGeneration, generation_id))
    return _with_review(db, g, _with_experiments(db, pr.generation_json(g, _proposals(db, g.id))))


_REVIEW = r"^(PROPOSED|APPROVED_FOR_EXPERIMENT|REJECTED)$"


@router.get("/proposals")
def list_proposals(request: Request, agent_id: str | None = Query(default=None, max_length=64),
                   source: str | None = Query(default=None, max_length=64),
                   review_status: str | None = Query(default=None, pattern=_REVIEW),
                   screen_status: str | None = Query(default=None, pattern=r"^(VALID|INVALID|REDUNDANT)$"),
                   author_kind: str | None = Query(default=None, pattern=r"^(model|human)$"),
                   limit: int = Query(default=25, ge=1, le=100), offset: int = Query(default=0, ge=0, le=100_000),
                   db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """W3 (plan G1): proposals across generations, newest first, for the review queue. Readability is the
    generation's evaluation (as for generations); unreadable proposals are excluded from the page and the total.
    Ids, statuses and titles only: no rationale, expected effect, risks or ops (open the proposal for those)."""
    from sqlalchemy import func

    from app.db.models import ImprovementExperiment

    q = _readable_evaluations(select(ImprovementProposal, ProposalGeneration)
                              .join(ProposalGeneration, ProposalGeneration.id == ImprovementProposal.generation_id),
                              _auth(request), ProposalGeneration.evaluation_id)
    if agent_id:
        q = q.where(ImprovementProposal.agent_id == agent_id)
    if source:
        q = q.where(ImprovementProposal.source == source)
    if review_status:
        q = q.where(ImprovementProposal.review_status == review_status)
    if screen_status:
        q = q.where(ImprovementProposal.screen_status == screen_status)
    if author_kind == "model":
        q = q.where(ImprovementProposal.author.startswith("model:"))
    elif author_kind == "human":
        q = q.where(~ImprovementProposal.author.startswith("model:"))
    total = db.scalar(select(func.count()).select_from(q.with_only_columns(ImprovementProposal.id).subquery())) or 0
    rows = db.execute(q.order_by(ImprovementProposal.created_at.desc(), ImprovementProposal.position,
                                 ImprovementProposal.id).limit(limit).offset(offset)).all()
    ids = [p.id for p, _ in rows]
    xcount = dict(db.execute(select(ImprovementExperiment.proposal_id, func.count()).where(
        ImprovementExperiment.proposal_id.in_(ids)).group_by(ImprovementExperiment.proposal_id)).all()) if ids else {}
    items = [{"id": p.id, "title": p.title, "agent_id": p.agent_id, "source": p.source,
              "author_kind": "model" if p.author.startswith("model:") else "human", "author": p.author,
              "review_status": p.review_status, "screen_status": p.screen_status, "risk": p.risk,
              "dimension": p.dimension, "rank": p.rank, "selected": p.selected, "content_hash": p.content_hash,
              "reviewed_by": p.reviewed_by, "reviewed_at": p.reviewed_at.isoformat() if p.reviewed_at else None,
              "created_at": p.created_at.isoformat() if p.created_at else None,
              "generation": {"id": g.id, "diagnosis_id": g.diagnosis_id, "evaluation_id": g.evaluation_id,
                             "status": g.status, "requested_by": g.requested_by,
                             "created_at": g.created_at.isoformat() if g.created_at else None},
              "experiment_count": int(xcount.get(p.id, 0))} for p, g in rows]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


def _with_review(db: Session, g: ProposalGeneration, out: dict[str, Any]) -> dict[str, Any]:
    """W3: each proposal's review authorization, derived at read time (``principals.review_authorization``)."""
    from app.auth.principals import review_authorization

    for p in out.get("proposals") or ([out] if "screen_status" in out else []):
        p["review_authorization"] = review_authorization(db, g.requested_by, p.get("reviewed_by"))
    return out


@router.get("/proposals/{proposal_id}")
def get_proposal(proposal_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    p = db.get(ImprovementProposal, proposal_id)
    if p is None:
        raise HTTPException(404, detail={"code": "not_found", "message": "proposal not found"})
    g = _readable_generation(db, request, db.get(ProposalGeneration, p.generation_id))
    return _with_review(db, g, _with_experiments(db, pr.proposal_json(p)))


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str | None = Field(default=None, max_length=2000)


def _review(proposal_id: str, decision: Literal["approve", "reject"], body: ReviewIn, request: Request,
            db: Session) -> dict[str, Any]:
    # The body has no client-declared actor, so the authenticated principal is recorded and the note is kept verbatim
    # (attributed_actor would label the principal itself as an unauthenticated self-declared name).
    actor, note = _actor(request), body.note
    try:
        p, changed = pr.review(db, proposal_id, decision=decision, actor=actor, note=note, auth=_auth(request))
    except pr.ProposalError as exc:
        raise _pfail(exc) from exc
    if changed:
        audit.record(db, actor=actor, action="proposal.approved" if decision == "approve" else "proposal.rejected",
                     target_type="proposal", target_id=p.id, details={"generation_id": p.generation_id})
        from app.improve import loops

        if (lid := loops.loop_of_proposal(db, p)) is not None:
            # I4: commit the human decision first, then let the loop react (an approval creates the experiment in
            # CREATED state, which still needs its own separate approval; a rejection may end the iteration)
            db.commit()
            from app.db.session import get_session_factory

            loops.reconcile_in(getattr(request.app.state, "session_factory", None) or get_session_factory(), lid)
            db.refresh(p)
    return {**pr.proposal_json(p), "changed": changed}


@router.post("/proposals/{proposal_id}/approve")
def approve(proposal_id: str, body: ReviewIn, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return _review(proposal_id, "approve", body, request, db)


@router.post("/proposals/{proposal_id}/reject")
def reject(proposal_id: str, body: ReviewIn, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    return _review(proposal_id, "reject", body, request, db)
