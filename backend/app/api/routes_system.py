from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response

from app.core.config import get_settings
from app.core.errors import AgentTraceError
from app.db.session import check_database
from app.execution.runtime import get_provider
from app.retrieval.models import loaded_models

router = APIRouter(tags=["system"])


@router.get("/health")
def health() -> dict[str, str]:
    """Liveness: the process is up. Does not touch dependencies."""
    return {"status": "ok"}


@router.get("/ready")
def ready(request: Request, response: Response) -> dict[str, Any]:
    """Readiness of each dependency. The API is usable for history even if the LLM is down."""
    s = get_settings()
    checks: dict[str, Any] = {}
    try:
        check_database(request.app.state.engine)
        checks["database"] = {"ok": True}
    except Exception as exc:
        checks["database"] = {"ok": False, "error": str(exc)[:200]}
    try:
        models = get_provider().list_models(timeout_s=2.0)
        checks["llm_provider"] = {"ok": True, "provider": "ollama", "models": models,
                                  "default_model_available": s.default_model in models,
                                  "default_model": s.default_model}
    except AgentTraceError as exc:
        checks["llm_provider"] = {"ok": False, "provider": "ollama", "error": str(exc), "category": exc.category}
    warm = getattr(request.app.state, "warm_status", {"state": "unknown"})
    checks["retrieval_models"] = {"ok": warm.get("state") == "ready", **warm, "loaded": loaded_models()}
    worker = getattr(request.app.state, "worker", None)
    checks["worker"] = {"ok": worker is not None, "worker_id": getattr(worker, "worker_id", None)}
    db_ok = checks["database"]["ok"]
    if not db_ok:
        response.status_code = 503
    return {"ready": db_ok, "can_run_agents": db_ok and checks["llm_provider"]["ok"], "checks": checks}
