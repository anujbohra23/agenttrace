"""E4: evaluator suites (``/api/v3/suites``) and server-side scoring (``/api/v3/evaluations/{id}/scores``).

* Suites: ``operate`` creates suites and publishes versions; ``read`` sees them; a runner key (``evaluate``) reads only
  suites bound to its sources and agents (others: 404).
* Scoring: a runner key may score its own finalized evaluations; people and service keys with ``operate`` may score
  any. Reading scores follows evaluation access (runner keys: their own evaluations only).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, not_found
from app.auth import audit
from app.db.models import (
    AgentEvalDefinition,
    AgentEvalDefinitionVersion,
    AgentEvalScore,
    AgentEvalScoring,
    AgentEvaluation,
)
from app.improve import ops as improve_ops
from app.v3 import evaluations as evals
from app.v3 import gates
from app.v3 import scoring as sc
from app.v3.datasets import Reader

router = APIRouter(prefix="/v3", tags=["scoring"])


def _auth(request: Request) -> dict[str, Any]:
    return dict(getattr(request.state, "auth", None) or {})


def _actor(request: Request) -> str:
    return str(_auth(request).get("actor") or "local-user")


def bound_reader(auth: dict[str, Any]) -> Reader:
    """Runner and SDK keys (and evaluate-only reads) see only their own sources and agents; people and service keys
    with ``read`` see everything."""
    if auth.get("evaluate_only") or auth.get("key_type") in ("runner", "sdk"):
        agents = auth.get("allowed_agents")
        return Reader(sources=frozenset(auth.get("allowed_sources") or ()),
                      agents=frozenset(agents) if agents is not None else None)
    return Reader()


def _fail(exc: sc.ScoringError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": exc.message, "details": exc.details})


# ---- suites -----------------------------------------------------------------------------------------------------

class DefinitionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=64)
    agent_id: str = Field(max_length=64, pattern=r"^[A-Za-z0-9_.:\-]{1,64}$")
    source: str = Field(max_length=64, pattern=r"^[A-Za-z0-9_.:\-]{1,64}$")
    description: str | None = Field(default=None, max_length=2000)


class SpecIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    spec: dict[str, Any]
    note: str | None = Field(default=None, max_length=2000)


def _readable_definition(request: Request, db: Session, kind: str, definition_id: str) -> AgentEvalDefinition:
    d = db.get(AgentEvalDefinition, definition_id)
    if d is None or d.kind != kind or not bound_reader(_auth(request)).may_read(d):  # type: ignore[arg-type]
        raise not_found(kind)
    return d


def _versions(db: Session, d: AgentEvalDefinition) -> list[AgentEvalDefinitionVersion]:
    return list(db.scalars(select(AgentEvalDefinitionVersion).where(AgentEvalDefinitionVersion.definition_id == d.id)
                           .order_by(AgentEvalDefinitionVersion.version.desc())))


def definition_routes(kind: str, path: str, validate: Any) -> None:
    """The same CRUD-free (create + publish + read) surface for suites (E4) and gates (E5)."""

    @router.post(path, status_code=201, name=f"create_{kind}")
    def create(body: DefinitionIn, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
        try:
            d = sc.create_definition(db, kind=kind, name=body.name, agent_id=body.agent_id, source=body.source,
                                     description=body.description, actor=_actor(request))
        except sc.ScoringError as exc:
            raise _fail(exc) from exc
        audit.record(db, actor=_actor(request), action=f"{kind}.created", target_type=kind, target_id=d.id,
                     details={"name": d.name, "agent_id": d.agent_id, "source": d.source})
        return sc.definition_json(d, [])

    @router.get(path, name=f"list_{kind}s")
    def list_(request: Request, agent_id: str | None = None,
              db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
        reader = bound_reader(_auth(request))
        q = select(AgentEvalDefinition).where(AgentEvalDefinition.kind == kind).order_by(AgentEvalDefinition.name)
        if agent_id:
            q = q.where(AgentEvalDefinition.agent_id == agent_id)
        items = [d for d in db.scalars(q) if reader.may_read(d)]  # type: ignore[arg-type]
        return {"items": [sc.definition_json(d, _versions(db, d)) for d in items]}

    @router.get(path + "/{definition_id}", name=f"get_{kind}")
    def get(definition_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
        d = _readable_definition(request, db, kind, definition_id)
        return sc.definition_json(d, _versions(db, d))

    @router.post(path + "/{definition_id}/versions", status_code=201, name=f"publish_{kind}")
    def publish(definition_id: str, body: SpecIn, request: Request, response: Response,
                db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
        """201 for a new version; 200 when the (normalized) spec equals an existing version. Nothing is modified."""
        d = _readable_definition(request, db, kind, definition_id)
        try:
            spec = validate(db, d, body.spec)
        except sc.ScoringError as exc:
            raise _fail(exc) from exc
        v, created = sc.publish_version(db, d, spec, note=body.note, actor=_actor(request))
        if created:
            audit.record(db, actor=_actor(request), action=f"{kind}.version_published", target_type=kind,
                         target_id=d.id, details={"version": v.version, "content_hash": v.content_hash})
        response.status_code = 201 if created else 200
        return {**sc.version_json(v), "created": created}

    @router.get(path + "/{definition_id}/versions", name=f"list_{kind}_versions")
    def versions(definition_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
        d = _readable_definition(request, db, kind, definition_id)
        return {"items": [sc.version_json(v) for v in _versions(db, d)]}

    @router.get(path + "/{definition_id}/versions/{version}", name=f"get_{kind}_version")
    def version(definition_id: str, version: int, request: Request,
                db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
        d = _readable_definition(request, db, kind, definition_id)
        v = next((x for x in _versions(db, d) if x.version == version), None)
        if v is None:
            raise not_found(f"{kind} version")
        return {**sc.version_json(v), kind: sc.definition_json(d)}


definition_routes("suite", "/suites", lambda db, d, spec: sc.validate_suite(spec))
definition_routes("gate", "/gates", gates.validate_gate)  # E5: a gate pins one suite version
definition_routes("surface", "/surfaces", lambda db, d, spec: improve_ops.validate_surface(spec))  # I2


# ---- scoring ----------------------------------------------------------------------------------------------------

class ScoreIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    suite_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    suite_version: int | None = Field(default=None, ge=1)  # None = the latest published version


def evaluation_for(request: Request, db: Session, evaluation_id: str, *, write: bool) -> AgentEvaluation:
    """Runner keys: their own evaluations only (404 otherwise). People and service keys: any (``read``/``operate``)."""
    auth = _auth(request)
    ev = db.get(AgentEvaluation, evaluation_id)
    own_only = auth.get("evaluate_only") or auth.get("key_type") == "runner"
    if ev is None or (own_only and ev.runner_key_id != auth.get("key_id")):
        raise not_found("evaluation")
    return ev


@router.post("/evaluations/{evaluation_id}/scores", status_code=201)
def score(evaluation_id: str, body: ScoreIn, request: Request, response: Response,
          db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """201 for a new scoring; 200 when this evaluation was already scored with this suite version (unchanged)."""
    from app.db.session import get_session_factory

    evals.sweep(getattr(request.app.state, "session_factory", None) or get_session_factory(), evaluation_id)
    ev = evaluation_for(request, db, evaluation_id, write=True)
    db.refresh(ev)
    try:
        d, v = sc.resolve_version(db, bound_reader(_auth(request)), "suite", body.suite_id, body.suite_version)
        scoring, created = sc.score_evaluation(db, ev, d, v, actor=_actor(request))
    except sc.ScoringError as exc:
        raise _fail(exc) from exc
    if created:
        audit.record(db, actor=_actor(request), action="evaluation.scored", target_type="evaluation",
                     target_id=ev.id, details={"suite_id": d.id, "suite_version": v.version,
                                               "suite_hash": v.content_hash, "scoring_id": scoring.id})
    response.status_code = 201 if created else 200
    return {**sc.scoring_json(scoring), "created": created}


@router.get("/evaluations/{evaluation_id}/scores")
def list_scores(evaluation_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    ev = evaluation_for(request, db, evaluation_id, write=False)
    items = db.scalars(select(AgentEvalScoring).where(AgentEvalScoring.evaluation_id == ev.id)
                       .order_by(AgentEvalScoring.created_at))
    return {"items": [sc.scoring_json(x) for x in items]}


@router.get("/evaluations/{evaluation_id}/scores/{scoring_id}")
def get_scores(evaluation_id: str, scoring_id: str, request: Request,
               db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    ev = evaluation_for(request, db, evaluation_id, write=False)
    scoring = db.get(AgentEvalScoring, scoring_id)
    if scoring is None or scoring.evaluation_id != ev.id:
        raise not_found("scoring")
    scores = list(db.scalars(select(AgentEvalScore).where(AgentEvalScore.scoring_id == scoring.id)
                             .order_by(AgentEvalScore.config_name, AgentEvalScore.case_id, AgentEvalScore.repeat_index)))
    return sc.scoring_json(scoring, scores)
