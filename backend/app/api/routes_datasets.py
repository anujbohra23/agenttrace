"""E2: versioned evaluation datasets (``/api/v3/datasets``).

* ``POST`` (create a dataset, add a version): the ``operate`` scope (operators, admins; never a runner or SDK key).
* ``GET``: the ``read`` scope sees every dataset. A runner key (scope ``evaluate``, no ``read``) sees only datasets
  bound to its sources and agents; anything else is answered exactly like a dataset that does not exist (404).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, not_found
from app.auth import audit
from app.db.models import AgentDataset, AgentDatasetVersion
from app.v3 import datasets as ds

router = APIRouter(prefix="/v3/datasets", tags=["datasets"])


def _actor(request: Request) -> str:
    return str((getattr(request.state, "auth", None) or {}).get("actor") or "local-user")


def _readable(request: Request, db: Session, dataset_id: str) -> AgentDataset:
    d = db.get(AgentDataset, dataset_id)
    if d is None or not ds.Reader.from_auth(getattr(request.state, "auth", None)).may_read(d):
        raise not_found("dataset")  # the same answer whether it does not exist or is not authorized
    return d


def _fail(exc: ds.DatasetError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": exc.message, "details": exc.details})


class DatasetIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=64)
    agent_id: str = Field(max_length=64)
    source: str = Field(max_length=64)
    description: str | None = Field(default=None, max_length=2000)


class VersionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    jsonl: str | None = None
    cases: list[Any] | None = Field(default=None, max_length=ds.MAX_CASES)
    note: str | None = Field(default=None, max_length=2000)


@router.post("", status_code=201)
def create(body: DatasetIn, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    from app.auth.scope import require_source

    require_source(getattr(request.state, "auth", None), body.source, "dataset")  # P4-C: own sources only
    try:
        d = ds.create_dataset(db, name=body.name, agent_id=body.agent_id, source=body.source,
                              description=body.description, actor=_actor(request))
    except ds.DatasetError as exc:
        raise _fail(exc) from exc
    audit.record(db, actor=_actor(request), action="dataset.created", target_type="dataset", target_id=d.id,
                 details={"name": d.name, "agent_id": d.agent_id, "source": d.source})
    return ds.dataset_json(d, [])


@router.get("")
def list_datasets(request: Request, agent_id: str | None = None,
                  db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    reader = ds.Reader.from_auth(getattr(request.state, "auth", None))
    q = select(AgentDataset).order_by(AgentDataset.created_at.desc())
    if agent_id:
        q = q.where(AgentDataset.agent_id == agent_id)
    items = [d for d in db.scalars(q) if reader.may_read(d)]
    versions: dict[str, list[AgentDatasetVersion]] = {}
    if items:
        for v in db.scalars(select(AgentDatasetVersion).where(AgentDatasetVersion.dataset_id.in_([d.id for d in items]))):
            versions.setdefault(v.dataset_id, []).append(v)
    return {"items": [ds.dataset_json(d, versions.get(d.id, [])) for d in items]}


@router.get("/{dataset_id}")
def get_dataset(dataset_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    d = _readable(request, db, dataset_id)
    vs = list(db.scalars(select(AgentDatasetVersion).where(AgentDatasetVersion.dataset_id == d.id)))
    return ds.dataset_json(d, vs)


@router.post("/{dataset_id}/versions", status_code=201)
def add_version(dataset_id: str, body: VersionIn, request: Request, response: Response,
                db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """201 with a new version; 200 with the existing one when the content is identical (nothing is modified)."""
    d = _readable(request, db, dataset_id)
    try:
        cases = ds.parse_cases(jsonl=body.jsonl, cases=body.cases)
    except ds.DatasetError as exc:
        raise _fail(exc) from exc
    v, created = ds.add_version(db, d, cases, note=body.note, actor=_actor(request))
    if created:
        audit.record(db, actor=_actor(request), action="dataset.version_created", target_type="dataset",
                     target_id=d.id, details={"version": v.version, "content_hash": v.content_hash,
                                              "case_count": v.case_count})
    response.status_code = 201 if created else 200
    return {**ds.version_json(v), "created": created}


@router.get("/{dataset_id}/versions")
def list_versions(dataset_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    d = _readable(request, db, dataset_id)
    vs = db.scalars(select(AgentDatasetVersion).where(AgentDatasetVersion.dataset_id == d.id)
                    .order_by(AgentDatasetVersion.version.desc()))
    return {"items": [ds.version_json(v) for v in vs]}


@router.get("/{dataset_id}/versions/{version}")
def get_version(dataset_id: str, version: int, request: Request, include_cases: bool = False,
                db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    d = _readable(request, db, dataset_id)
    v = ds.get_version(db, d, version)
    if v is None:
        raise not_found("dataset version")
    return {**ds.version_json(v, with_cases=include_cases), "dataset": ds.dataset_json(d)}
