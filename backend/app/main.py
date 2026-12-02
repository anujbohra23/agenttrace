"""FastAPI application factory."""

from __future__ import annotations

import logging
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import (
    routes_agents,
    routes_autopilot,
    routes_diagnoses,
    routes_evals,
    routes_experiments,
    routes_replay_registry,
    routes_system,
    routes_traces,
)
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.session import get_engine, get_session_factory, session_scope

log = logging.getLogger("agenttrace")


def _warm_models(app: FastAPI) -> None:
    from app.execution.runtime import get_retrieval_engine

    app.state.warm_status = {"state": "loading"}
    try:
        get_retrieval_engine().warm(rerank=True)
        app.state.warm_status = {"state": "ready"}
        log.info("retrieval models ready")
    except Exception as exc:
        app.state.warm_status = {"state": "error", "error": str(exc)[:300]}
        log.exception("failed to load retrieval models")


def build_worker(factory: Any, **options: Any) -> Any:
    """The job-kind -> handler map. ``options`` go to ``Worker`` (lanes, concurrency, mode, on_hung)."""
    from app.autopilot.service import mark_job_interrupted, run_job
    from app.diagnosis.service import mark_diagnosis_interrupted, run_diagnosis
    from app.evaluation.runner import mark_eval_interrupted, run_eval_run
    from app.execution.service import mark_interrupted, run_execution
    from app.execution.worker import Worker
    from app.experiments.service import mark_experiment_interrupted, run_experiment
    from app.improve.diagnosis import mark_interrupted as mark_agent_diagnosis_interrupted
    from app.improve.diagnosis import run as run_agent_diagnosis
    from app.improve.loops import mark_generation_interrupted as mark_loop_generation_interrupted
    from app.improve.loops import run_generation_job  # I2's generation, then its I4 loop (if any) advances
    from app.replay.service import mark_replay_interrupted, run_replay
    from app.v3.optimize import mark_interrupted as mark_v3_interrupted
    from app.v3.optimize import run_job as run_v3_optimize

    return Worker(
        factory,
        handlers={"execution": run_execution, "eval_run": run_eval_run, "experiment": run_experiment,
                  "diagnosis": run_diagnosis, "replay": run_replay, "autopilot": run_job,
                  "v3_optimize": run_v3_optimize, "agent_diagnosis": run_agent_diagnosis,
                  "proposal_generation": run_generation_job},
        interrupt_handlers={"execution": mark_interrupted, "eval_run": mark_eval_interrupted,
                            "experiment": mark_experiment_interrupted, "diagnosis": mark_diagnosis_interrupted,
                            "replay": mark_replay_interrupted, "autopilot": mark_job_interrupted,
                            "v3_optimize": mark_v3_interrupted, "agent_diagnosis": mark_agent_diagnosis_interrupted,
                            "proposal_generation": mark_loop_generation_interrupted},
        **options,
    )


def bootstrap_catalog(factory: Any) -> None:
    from app.evaluation.datasets import sync_all_datasets
    from app.execution.catalog import sync_agents
    from app.execution.runtime import get_retrieval_engine

    settings = get_settings()
    from app.registry.service import ensure_baseline

    with session_scope(factory) as s:
        sync_agents(s)
        sync_all_datasets(s, settings.datasets_dir, get_retrieval_engine().corpus)
        ensure_baseline(s, "research_agent")
        from app.v3.registry import sync_builtin, sync_legacy

        sync_builtin(s)
        from refund_agent.policies import seed_policies

        seed_policies(s, actor="bootstrap")  # idempotent: unchanged definitions keep their version
        from finance_workflow.policies import seed_policies as seed_finance

        seed_finance(s, actor="bootstrap")
        sync_legacy(s)


def create_app(*, start_worker: bool | None = None, warm: bool = True, database_url: str | None = None) -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level)
    from app.core.config import validate_auth_settings

    validate_auth_settings(settings)  # S1.1: an oidc deployment that is misconfigured refuses to start
    from app.core.config import validate_deployment_settings

    validate_deployment_settings(settings)  # S1.4: a dedicated deployment refuses development settings

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = get_engine(database_url)
        factory = get_session_factory(engine)
        app.state.engine, app.state.session_factory = engine, factory
        app.state.warm_status = {"state": "skipped"}
        bootstrap_catalog(factory)
        if warm:
            threading.Thread(target=_warm_models, args=(app,), daemon=True, name="warm-models").start()
        worker = None
        if settings.worker_enabled if start_worker is None else start_worker:
            worker = build_worker(factory)
            worker.start()
        app.state.worker = worker
        log.info("AgentTrace API started")
        yield
        if worker is not None:
            # Drain: no new claims; running jobs get worker_shutdown_grace_s, then cooperative cancellation. Hung jobs
            # keep their leases; they are recovered after this process exits and the lease expires.
            report = worker.stop()
            if not report.clean:
                log.error("API shutting down with hung background jobs", extra={"jobs": report.hung})

    app = FastAPI(title="AgentTrace API", version="0.1.0", lifespan=lifespan,
                  description="Run agents, inspect traces, evaluate, diagnose failures and compare experiments. "
                              "Auth modes: local (loopback, development), token (API keys), oidc (signed-in "
                              "users + API keys).")
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"],
                       allow_headers=["*"])
    from app.core.config import effective_max_request_bytes
    from app.core.limits import BodyLimitMiddleware

    body_limit = effective_max_request_bytes(settings)
    if body_limit is not None:  # S1.4 (dedicated default 8 MiB); none in development (unchanged)
        app.add_middleware(BodyLimitMiddleware, limit=body_limit)

    @app.middleware("http")
    async def deliver_rotated_session(request: Request, call_next: Any) -> Any:
        """S1.1: a request that rotated its session gets the new cookie on whatever response it produces."""
        response = await call_next(request)
        token = getattr(request.state, "rotated_session_token", None)
        if token:
            from app.auth.sessions import SESSION_COOKIE, cookie_options

            response.set_cookie(SESSION_COOKIE, token, **cookie_options(get_settings().session_absolute_ttl_s))
        path = request.url.path
        # S1.4: baseline headers on every API response (JSON is never rendered or framed by a browser)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if (path == "/api/admin" or path.startswith("/api/admin/") or path.startswith("/api/auth/")
                or path.startswith("/api/v3/member/")):
            # S1.3a: administration responses (one carries a new key's secret) and identity data are never cached
            response.headers["Cache-Control"] = "no-store"
            response.headers["Pragma"] = "no-cache"
        return response

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException) -> JSONResponse:
        detail = exc.detail if isinstance(exc.detail, dict) else {"code": "error", "message": str(exc.detail)}
        return JSONResponse(status_code=exc.status_code, content={"error": detail}, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"error": {
            "code": "validation_error", "message": "request validation failed",
            "details": [{"loc": e.get("loc"), "msg": e.get("msg")} for e in exc.errors()][:20]}})

    from app.core.config import ModelFeaturesDisabled

    @app.exception_handler(ModelFeaturesDisabled)
    async def model_disabled(_: Request, exc: ModelFeaturesDisabled) -> JSONResponse:
        return JSONResponse(status_code=409, content={"error": {"code": exc.code, "message": exc.message}})

    @app.exception_handler(Exception)
    async def unhandled(_: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled API error")
        return JSONResponse(status_code=500, content={"error": {"code": "internal_error",
                                                                "message": type(exc).__name__}})

    from fastapi import Depends

    from app.api import (
        routes_admin,
        routes_auth,
        routes_datasets,
        routes_evaluations,
        routes_gates,
        routes_improve,
        routes_improvement_experiments,
        routes_improvement_loops,
        routes_member,
        routes_releases,
        routes_scoring,
        routes_v3,
        routes_v3_policy,
        routes_v3_reliability,
    )
    from app.core.config import demo_agents_enabled
    from app.core.limits import is_demo_route
    from app.v3.auth import authorize

    def auth_dependency(request: Request) -> None:
        try:
            request.state.auth = authorize(request, request.app.state.session_factory)
            if is_demo_route(request.method, request.url.path) and not demo_agents_enabled(get_settings()):
                raise HTTPException(403, detail={"code": "demo_disabled", "message": "the built-in demo agents (synthetic "
                                                 "data) are disabled in this deployment (AGENTTRACE_DEMO_AGENTS)"})
        except HTTPException as exc:
            path = request.url.path
            who = getattr(request.state, "auth_identity", None)
            if exc.status_code == 403 and who and (path == "/api/admin" or path.startswith("/api/admin/")):
                # S1.3a: an authenticated caller (non-admin user, any API key, a cross-origin request with a valid
                # session) refused at an admin endpoint leaves a durable audit record. Unauthenticated noise doesn't.
                from app.auth.audit import record_denial

                d: dict[str, Any] = exc.detail if isinstance(exc.detail, dict) else {}
                record_denial(request.app.state.session_factory, actor=who, code=str(d.get("code", "forbidden")),
                              message=str(d.get("message", "")), method=request.method, path=path)
            raise

    for r in (routes_system, routes_agents, routes_traces, routes_evals, routes_experiments, routes_diagnoses,
              routes_replay_registry, routes_autopilot, routes_v3, routes_v3_policy, routes_v3_reliability, routes_auth,
              routes_admin, routes_datasets, routes_evaluations, routes_scoring,
              routes_gates, routes_improve, routes_improvement_experiments, routes_improvement_loops,
              routes_releases, routes_member):
        app.include_router(r.router, prefix="/api", dependencies=[Depends(auth_dependency)])
    return app


app = create_app()
