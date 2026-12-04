from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response

from app.core.config import get_settings
from app.core.errors import AgentTraceError
from app.core.migrations import schema_status
from app.db.session import check_database, session_scope
from app.execution import jobs, worker_registry
from app.execution.runtime import get_provider
from app.retrieval.models import loaded_models
from app.v3.auth import readiness_detail

router = APIRouter(tags=["system"])


@router.get("/health")
def health() -> dict[str, str]:
    """Liveness: the process is up. Does not touch dependencies."""
    return {"status": "ok"}


@router.get("/ready")
def ready(request: Request, response: Response) -> dict[str, Any]:
    """Readiness of each dependency. The API is usable for history even if the LLM is down.

    503 when the database is unreachable **or its schema is not at this code's migration head**. Worker
    availability does not change the status code (the API still serves history and accepts work, which waits in the
    queue); it is reported in ``checks.worker`` and ``can_process_jobs``. Liveness is ``/api/health``.

    The body depends on the caller (``readiness_detail``): operators get every check, signed-in members booleans
    only, anonymous callers ``{"ready": ...}``. The status code is the same for everyone."""
    s = get_settings()
    checks: dict[str, Any] = {}
    engine = request.app.state.engine
    try:
        check_database(engine)
        checks["database"] = {"ok": True}
    except Exception as exc:
        checks["database"] = {"ok": False, "error": str(exc)[:200]}
    db_ok = checks["database"]["ok"]
    checks["migrations"] = schema_status(engine) if db_ok else {"ok": False, "state": "database_unavailable"}
    try:
        models = get_provider().list_models(timeout_s=2.0)
        checks["llm_provider"] = {"ok": True, "provider": "ollama", "models": models,
                                  "default_model_available": s.default_model in models,
                                  "default_model": s.default_model}
    except AgentTraceError as exc:
        checks["llm_provider"] = {"ok": False, "provider": "ollama", "error": str(exc), "category": exc.category}
    warm = getattr(request.app.state, "warm_status", {"state": "unknown"})
    checks["retrieval_models"] = {"ok": warm.get("state") == "ready", **warm, "loaded": loaded_models()}
    in_process = getattr(request.app.state, "worker", None)
    checks["worker"] = {"ok": False, "worker_id": getattr(in_process, "worker_id", None),
                        "in_process": in_process is not None}
    if db_ok and checks["migrations"].get("ok"):
        try:
            with session_scope(request.app.state.session_factory) as sess:
                seen = worker_registry.workers(sess, stale_after_s=s.job_lease_s)
                checks["queue"] = jobs.queue_depth(sess)
            lanes = {lane: sum(w["concurrency"] for w in seen if w["accepting"] and lane in w["lanes"])
                     for lane in ("interactive", "batch")}
            checks["worker"].update({"ok": all(lanes.values()), "lanes": lanes, "workers": seen})
        except Exception as exc:
            checks["worker"]["error"] = str(exc)[:200]
    ready_ = db_ok and bool(checks["migrations"].get("ok"))
    if not ready_:
        response.status_code = 503
    # P5: provider connectivity (checks.llm_provider.ok) is not feature availability. With model features off,
    # nothing in AgentTrace calls a model, so agents that need one cannot run whatever the provider says.
    model_features = bool(s.model_features)
    full = {"ready": ready_, "model_features": model_features,
            "can_run_agents": ready_ and model_features and checks["llm_provider"]["ok"],
            "can_process_jobs": ready_ and checks["worker"]["ok"], "checks": checks}
    detail = readiness_detail(request, request.app.state.session_factory)
    if detail == "full":
        return full
    if detail == "member":  # booleans only: no provider, models, revision, errors or worker ids
        return {**{k: full[k] for k in ("ready", "model_features", "can_run_agents", "can_process_jobs")},
                "checks": {name: {"ok": bool(checks[name].get("ok"))}
                           for name in ("database", "migrations", "llm_provider", "retrieval_models", "worker")}}
    return {"ready": ready_}
