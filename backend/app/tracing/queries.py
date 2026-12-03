"""Read-side queries for traces, spans and dashboard metrics."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from app.db.models import EvalResult, Experiment, Span, Trace

TERMINAL = ("COMPLETED", "FAILED", "TIMED_OUT")

# M1 PR 4. A *top-level tool execution* is a tool span with no tool-kind ancestor (a tool the agent itself invoked),
# or a recorded tool call without a tool span. A tool span nested inside another tool span (e.g. a LangChain
# ``search`` tool wrapping ``tavily_search``) is part of that execution, not a separate one. ``traces.tool_call_count``
# and ``error_span_count`` keep counting spans (unchanged); these figures count executions.
# A top-level execution failed if its span is ERROR or its recorded tool call has status "error".
_TOOL_EXECUTIONS_SQL = text("""
WITH RECURSIVE tool AS (
    SELECT s.trace_id, s.id, s.parent_span_id, s.status FROM spans s
    WHERE s.trace_id = ANY(:ids) AND s.kind = 'tool'
), walk AS (
    SELECT t.trace_id, t.id AS tool_id, t.parent_span_id AS cur, 0 AS depth, false AS nested FROM tool t
    UNION ALL
    SELECT w.trace_id, w.tool_id, p.parent_span_id, w.depth + 1, (p.kind = 'tool')
    FROM walk w JOIN spans p ON p.trace_id = w.trace_id AND p.id = w.cur
    WHERE NOT w.nested AND w.depth < 64
), flags AS (
    SELECT trace_id, tool_id, bool_or(nested) AS nested FROM walk GROUP BY trace_id, tool_id
), span_based AS (
    SELECT t.trace_id,
           count(*) FILTER (WHERE NOT f.nested) AS executions,
           count(*) FILTER (WHERE NOT f.nested AND (t.status = 'ERROR' OR EXISTS (
               SELECT 1 FROM tool_calls tc WHERE tc.trace_id = t.trace_id AND tc.span_id = t.id
                                             AND tc.status = 'error'))) AS failed,
           count(*) FILTER (WHERE f.nested) AS nested
    FROM tool t JOIN flags f ON f.trace_id = t.trace_id AND f.tool_id = t.id
    GROUP BY t.trace_id
), spanless AS (
    SELECT tc.trace_id, count(*) AS executions, count(*) FILTER (WHERE tc.status = 'error') AS failed
    FROM tool_calls tc
    WHERE tc.trace_id = ANY(:ids) AND NOT EXISTS (
        SELECT 1 FROM spans s WHERE s.trace_id = tc.trace_id AND s.id = tc.span_id AND s.kind = 'tool')
    GROUP BY tc.trace_id
)
SELECT coalesce(a.trace_id, b.trace_id) AS trace_id,
       coalesce(a.executions, 0) + coalesce(b.executions, 0) AS executions,
       coalesce(a.failed, 0) + coalesce(b.failed, 0) AS failed,
       coalesce(a.nested, 0) AS nested
FROM span_based a FULL OUTER JOIN spanless b ON a.trace_id = b.trace_id
""")

_NO_TOOLS = {"tool_execution_count": 0, "failed_tool_execution_count": 0, "nested_tool_call_count": 0}


def tool_execution_stats(session: Session, trace_ids: list[str]) -> dict[str, dict[str, int]]:
    """Per trace: top-level tool executions, failed ones, and nested tool spans (one query for all ids)."""
    if not trace_ids:
        return {}
    out = {tid: dict(_NO_TOOLS) for tid in trace_ids}
    for r in session.execute(_TOOL_EXECUTIONS_SQL, {"ids": list(trace_ids)}):
        out[r.trace_id] = {"tool_execution_count": int(r.executions), "failed_tool_execution_count": int(r.failed),
                           "nested_tool_call_count": int(r.nested)}
    return out


def tool_execution_totals(session: Session, trace_ids: list[str]) -> dict[str, int]:
    stats = tool_execution_stats(session, trace_ids).values()
    return {"total": sum(s["tool_execution_count"] for s in stats),
            "failed": sum(s["failed_tool_execution_count"] for s in stats),
            "nested_tool_spans": sum(s["nested_tool_call_count"] for s in stats)}


def trace_summary(t: Trace, eval_outcome: dict[str, Any] | None = None,
                  tools: dict[str, int] | None = None) -> dict[str, Any]:
    """``tools``: this trace's entry from ``tool_execution_stats``; the three execution fields are None if omitted."""
    tools = tools or {}
    return {
        "trace_id": t.id, "execution_id": t.execution_id, "agent_id": t.agent_id, "agent_version": t.agent_version,
        "name": t.name, "status": t.status, "started_at": t.started_at, "ended_at": t.ended_at,
        "duration_ms": t.duration_ms, "model_name": t.model_name, "model_provider": t.model_provider,
        "input_preview": t.input_preview, "output_preview": t.output_preview,
        "error_category": t.error_category, "error_message": t.error_message,
        "span_count": t.span_count, "llm_call_count": t.llm_call_count, "tool_call_count": t.tool_call_count,
        "error_span_count": t.error_span_count, "input_tokens": t.input_tokens, "output_tokens": t.output_tokens,
        "cost_usd": t.cost_usd, "synthetic_fault": t.synthetic_fault, "experiment_id": t.experiment_id,
        "eval_run_id": t.eval_run_id, "retrieval_strategy": (t.config or {}).get("retrieval_strategy"),
        "environment": t.environment, "source": t.source, "workflow_id": t.workflow_id,
        "evaluation": eval_outcome,
        # AD-16: open | complete | incomplete; None for traces recorded before integrity tracking (unknown)
        "telemetry_status": t.telemetry_status, "telemetry_issues": t.telemetry_issues,
        # M1 PR 4: executions, not spans (see _TOOL_EXECUTIONS_SQL)
        "tool_execution_count": tools.get("tool_execution_count"),
        "failed_tool_execution_count": tools.get("failed_tool_execution_count"),
        "nested_tool_call_count": tools.get("nested_tool_call_count"),
    }


def span_dict(s: Span, trace_start: datetime) -> dict[str, Any]:
    return {
        "span_id": s.id, "parent_span_id": s.parent_span_id, "trace_id": s.trace_id, "name": s.name,
        "kind": s.kind, "status": s.status, "sequence": s.sequence, "started_at": s.started_at,
        "ended_at": s.ended_at, "duration_ms": s.duration_ms,
        "offset_ms": round((s.started_at - trace_start).total_seconds() * 1000, 3),
        "input_preview": s.input_preview, "output_preview": s.output_preview, "attributes": s.attributes,
        "tool_name": s.tool_name, "model_name": s.model_name, "input_tokens": s.input_tokens,
        "output_tokens": s.output_tokens, "error_category": s.error_category, "error_message": s.error_message,
        "actor": s.actor, "source": s.source,
    }


def _eval_outcomes(session: Session, trace_ids: list[str]) -> dict[str, dict[str, Any]]:
    if not trace_ids:
        return {}
    rows = session.scalars(select(EvalResult).where(EvalResult.trace_id.in_(trace_ids)))
    return {r.trace_id: {"passed": r.passed, "correctness": r.correctness, "case_key": r.case_key,  # type: ignore[misc]
                         "failure_category": r.failure_category, "run_id": r.run_id} for r in rows}


def list_traces(session: Session, *, agent_id: str | None = None, status: str | None = None,
                search: str | None = None, since: datetime | None = None, until: datetime | None = None,
                has_errors: bool | None = None, eval_run_id: str | None = None, experiment_id: str | None = None,
                synthetic: bool | None = None, limit: int = 50, offset: int = 0,
                sources: list[str] | None = None) -> dict[str, Any]:
    q = select(Trace)
    if sources is not None:  # P4-C: a source-scoped member sees only traces owned by their sources (page and total)
        q = q.where(Trace.source.in_(sources))
    if agent_id:
        q = q.where(Trace.agent_id == agent_id)
    if status:
        q = q.where(Trace.status == status)
    if search:
        like = f"%{search[:200]}%"
        q = q.where(or_(Trace.input_preview.ilike(like), Trace.id.ilike(like), Trace.output_preview.ilike(like)))
    if since:
        q = q.where(Trace.started_at >= since)
    if until:
        q = q.where(Trace.started_at <= until)
    if has_errors is True:
        q = q.where(or_(Trace.error_span_count > 0, Trace.status != "COMPLETED"))
    if eval_run_id:
        q = q.where(Trace.eval_run_id == eval_run_id)
    if experiment_id:
        q = q.where(Trace.experiment_id == experiment_id)
    if synthetic is True:
        q = q.where(Trace.synthetic_fault.is_not(None))
    elif synthetic is False:
        q = q.where(Trace.synthetic_fault.is_(None))
    total = session.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = list(session.scalars(q.order_by(Trace.started_at.desc()).limit(limit).offset(offset)))
    outcomes = _eval_outcomes(session, [t.id for t in rows])
    from app.v3.registry import config_version_labels

    labels = config_version_labels(session, rows)
    tools = tool_execution_stats(session, [t.id for t in rows])
    return {"items": [{**trace_summary(t, outcomes.get(t.id), tools.get(t.id)), "config_version": labels.get(t.id)}
                      for t in rows],
            "total": total,
            "limit": limit, "offset": offset}


def get_trace_detail(session: Session, trace_id: str) -> dict[str, Any] | None:
    t = session.get(Trace, trace_id)
    if t is None:
        return None
    spans = list(session.scalars(select(Span).where(Span.trace_id == trace_id)
                                 .order_by(Span.started_at, Span.sequence)))
    outcome = _eval_outcomes(session, [trace_id]).get(trace_id)
    kinds: dict[str, dict[str, float]] = {}
    for s in spans:
        k = kinds.setdefault(s.kind, {"count": 0, "total_ms": 0.0})
        k["count"] += 1
        k["total_ms"] += s.duration_ms or 0
    from app.db.models import Diagnosis, Execution

    ex = session.get(Execution, t.execution_id) if t.execution_id else None
    diagnoses = list(session.scalars(select(Diagnosis).where(Diagnosis.target_trace_id == trace_id)
                                     .order_by(Diagnosis.created_at.desc()).limit(5)))
    from app.v3.registry import config_version_labels

    return {
        "trace": {**trace_summary(t, outcome, tool_execution_stats(session, [t.id]).get(t.id)),
                  "config_version": config_version_labels(session, [t]).get(t.id)},
        "config": t.config,
        "attributes": t.attributes,
        "spans": [span_dict(s, t.started_at) for s in spans],
        "kind_breakdown": kinds,
        "execution": None if ex is None else {"execution_id": ex.id, "status": ex.status, "input": ex.input,
                                               "output": ex.output, "error_category": ex.error_category,
                                               "error_message": ex.error_message},
        "diagnoses": [{"diagnosis_id": d.id, "status": d.status, "created_at": d.created_at,
                       "method": (d.report or {}).get("method")} for d in diagnoses],
    }


def overview(session: Session, agent_id: str | None = "research_agent") -> dict[str, Any]:
    base = select(Trace).where(Trace.status.in_(TERMINAL))
    if agent_id:
        base = base.where(Trace.agent_id == agent_id)
    sub = base.subquery()
    row = session.execute(select(
        func.count(), func.count().filter(sub.c.status == "COMPLETED"),
        func.count().filter(sub.c.status != "COMPLETED"),
        func.count().filter(sub.c.error_span_count > 0),
        func.avg(sub.c.duration_ms),
        func.percentile_cont(0.5).within_group(sub.c.duration_ms),
        func.percentile_cont(0.95).within_group(sub.c.duration_ms),
        func.sum(sub.c.tool_call_count), func.sum(sub.c.llm_call_count),
        func.sum(sub.c.input_tokens), func.sum(sub.c.output_tokens),
        func.count().filter(sub.c.synthetic_fault.is_not(None)),
    )).one()
    total, ok, failed, with_errors, avg, p50, p95, tools, llms, tin, tout, synthetic = row
    ok_complete, tel_incomplete, tel_unknown = session.execute(select(
        func.count().filter(sub.c.status == "COMPLETED", sub.c.telemetry_status == "complete"),
        func.count().filter(sub.c.telemetry_status == "incomplete"),
        func.count().filter(or_(sub.c.telemetry_status.is_(None), sub.c.telemetry_status == "open")),
    )).one()
    executions = tool_execution_totals(session, list(session.scalars(select(sub.c.id))))
    running_q = select(func.count()).select_from(Trace).where(Trace.status == "RUNNING")
    if agent_id:
        running_q = running_q.where(Trace.agent_id == agent_id)
    models = session.execute(select(sub.c.model_name, func.count(), func.sum(sub.c.llm_call_count))
                             .group_by(sub.c.model_name)).all()
    failures = session.execute(select(sub.c.error_category, func.count()).where(sub.c.status != "COMPLETED")
                               .group_by(sub.c.error_category)).all()
    span_issues = session.execute(
        select(Span.error_category, func.count()).join(sub, Span.trace_id == sub.c.id)
        .where(Span.status == "ERROR", sub.c.status == "COMPLETED").group_by(Span.error_category)).all()
    eval_fail = session.execute(select(EvalResult.failure_category, func.count())
                                .where(EvalResult.failure_category.is_not(None))
                                .group_by(EvalResult.failure_category)).all()
    daily = session.execute(
        select(func.date_trunc("day", sub.c.started_at).label("d"), func.count(),
               func.count().filter(sub.c.status != "COMPLETED"))
        .group_by("d").order_by("d")).all()
    recent = list(session.scalars(base.order_by(Trace.started_at.desc()).limit(8)))
    rt = tool_execution_stats(session, [t.id for t in recent])
    exps = list(session.scalars(select(Experiment).order_by(Experiment.created_at.desc()).limit(5)))
    return {
        "agent_id": agent_id,
        "total_executions": total, "completed": ok, "failed": failed, "running": session.scalar(running_q) or 0,
        "success_rate": (ok / total) if total else None, "failure_rate": (failed / total) if total else None,
        "completed_with_issues": with_errors, "synthetic_fault_runs": synthetic,
        # M1 PR 4 (additive). Completion is not task correctness, and complete telemetry means no *known* gaps, not
        # proof that an agent disclosed everything. Built-in in-process runs do not track telemetry (unknown).
        "completed_with_complete_telemetry": ok_complete,
        "telemetry": {"incomplete": tel_incomplete, "unknown": tel_unknown, "of": total},
        "tool_executions": executions,
        "latency_ms": {"avg": avg, "p50": p50, "p95": p95},
        "tool_calls": tools or 0, "llm_calls": llms or 0,
        "tokens": {"input": tin, "output": tout},
        "model_usage": [{"model": m or "none (no LLM)", "traces": c, "llm_calls": lc or 0} for m, c, lc in models],
        "failure_distribution": [{"category": c or "unknown", "count": n} for c, n in failures],
        "span_issue_distribution": [{"category": c or "unknown", "count": n} for c, n in span_issues],
        "eval_failure_distribution": [{"category": c, "count": n} for c, n in eval_fail],
        "daily": [{"date": d.date().isoformat(), "executions": n, "failed": f} for d, n, f in daily],
        "recent": [trace_summary(t, None, rt.get(t.id)) for t in recent],
        "recent_experiments": [{"experiment_id": e.id, "name": e.name, "status": e.status, "mode": e.mode,
                                "baseline_label": e.baseline_label, "candidate_label": e.candidate_label,
                                "verdict": (e.comparison or {}).get("verdict"), "created_at": e.created_at}
                               for e in exps],
    }
