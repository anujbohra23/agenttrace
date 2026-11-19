from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, not_found
from app.db.models import Execution
from app.execution.agents import get_agent, get_agent_registry
from app.execution.service import ExecutionRequestError, create_execution
from app.retrieval.pipeline import STRATEGY_LABELS

router = APIRouter(tags=["agents", "executions"])


def _agent_json(a: Any) -> dict[str, Any]:
    from research_agent.config import FAULT_DESCRIPTIONS

    return {"agent_id": a.id, "name": a.name, "description": a.description, "version": a.version,
            "uses_llm": a.uses_llm, "graph_nodes": a.graph_nodes,
            "config_schema": a.config_model.model_json_schema(),
            "default_config": a.config_model().model_dump(mode="json"),
            "retrieval_strategies": [{"value": k.value, "label": v} for k, v in STRATEGY_LABELS.items()],
            "faults": ([{"value": k.value, "description": v} for k, v in FAULT_DESCRIPTIONS.items()]
                       if a.id == "research_agent" else [])}


@router.get("/agents")
def list_agents() -> dict[str, Any]:
    items = [_agent_json(a) for a in get_agent_registry().values()]
    return {"items": items, "total": len(items)}


@router.get("/agents/{agent_id}")
def agent_detail(agent_id: str) -> dict[str, Any]:
    a = get_agent(agent_id)
    if a is None:
        raise not_found("agent")
    return _agent_json(a)


class ExecutionCreate(BaseModel):
    agent_id: str = Field(default="research_agent", max_length=64)
    input: dict[str, Any]
    config: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, max_length=128)
    use_active_config: bool = Field(default=True, description="start from the active registry version; "
                                    "`config` keys override it (the run is then not attributed to that version)")


def execution_json(ex: Execution) -> dict[str, Any]:
    return {"execution_id": ex.id, "agent_id": ex.agent_id, "agent_version": ex.agent_version, "status": ex.status,
            "input": ex.input, "config": ex.config, "config_hash": ex.config_hash, "output": ex.output,
            "error_category": ex.error_category, "error_message": ex.error_message, "trace_id": ex.trace_id,
            "synthetic_fault": ex.synthetic_fault, "eval_run_id": ex.eval_run_id,
            "config_version_id": ex.config_version_id,
            "created_at": ex.created_at, "started_at": ex.started_at, "finished_at": ex.finished_at}


def request_error(exc: ExecutionRequestError) -> HTTPException:
    return HTTPException(status_code=exc.status_code,
                         detail={"code": "invalid_request", "message": str(exc), "details": exc.details})


@router.post("/executions", status_code=202)
def start_execution(body: ExecutionCreate, db: Session = Depends(get_db, scope="function"),
                    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")) -> dict[str, Any]:
    """Queue an execution. Returns immediately; poll GET /executions/{id}. Retries with the same
    Idempotency-Key return the original execution instead of starting a duplicate."""
    from app.registry.service import resolve_run_config

    try:
        cfg, version_id = (resolve_run_config(db, body.agent_id, body.config) if body.use_active_config
                           else (body.config, None))
        ex, created = create_execution(db, body.agent_id, body.input, cfg, config_version_id=version_id,
                                       idempotency_key=idempotency_key or body.idempotency_key)
    except ExecutionRequestError as exc:
        raise request_error(exc) from exc
    return {**execution_json(ex), "created": created}


@router.get("/executions")
def list_executions(agent_id: str | None = None, status: str | None = None,
                    limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
                    db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    q = select(Execution).where(Execution.eval_run_id.is_(None))
    if agent_id:
        q = q.where(Execution.agent_id == agent_id)
    if status:
        q = q.where(Execution.status == status)
    rows = list(db.scalars(q.order_by(Execution.created_at.desc()).limit(limit).offset(offset)))
    return {"items": [execution_json(e) for e in rows], "limit": limit, "offset": offset}


@router.get("/executions/{execution_id}")
def get_execution(execution_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    ex = db.get(Execution, execution_id)
    if ex is None:
        raise not_found("execution")
    return execution_json(ex)


@router.post("/executions/{execution_id}/evaluate")
def evaluate_execution(execution_id: str, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """Deterministically evaluate a finished playground execution against the matching dataset
    case (same question). Without a matching case only tool/grounding/performance signals apply."""
    from app.db.models import EvalCase, Span
    from app.evaluation.evaluators import evaluate_case

    ex = db.get(Execution, execution_id)
    if ex is None:
        raise not_found("execution")
    if ex.status in ("PENDING", "RUNNING"):
        raise HTTPException(409, detail={"code": "not_finished", "message": "execution has not finished"})
    question = (ex.input or {}).get("question", "")
    case = db.scalar(select(EvalCase).where(EvalCase.question == question).limit(1))
    spans = list(db.scalars(select(Span).where(Span.trace_id == ex.trace_id)))
    mode = "retrieval" if ex.agent_id == "retrieval_probe" else "agent"
    if case is None:
        placeholder = EvalCase(id="adhoc", dataset_id="adhoc", case_key="adhoc", question=question,
                               answerable=True, acceptance={}, relevant_passages={}, difficulty="medium",
                               tags=[], relevant_doc_ids=[], expected_tools=[])
        fields = evaluate_case(placeholder, ex, spans, mode)
        fields["passed"], fields["correctness"] = None, None
        return {"matched_case": None, "note": "No dataset case matches this question; correctness and "
                "retrieval relevance cannot be scored. Tool, grounding and performance signals are shown.",
                **fields}
    return {"matched_case": {"case_key": case.case_key, "expected_answer": case.expected_answer,
                             "dataset_id": case.dataset_id}, **evaluate_case(case, ex, spans, mode)}
