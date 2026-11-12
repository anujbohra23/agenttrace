"""Run one finance workflow case as a single trace (workflow_id set) with three agent spans."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import update

from app.core.errors import classify_exception
from app.core.ids import new_trace_id, stable_hash
from app.db.models import Trace
from app.db.session import session_scope
from app.instrumentation.sinks import DbTraceSink
from app.instrumentation.tracer import Tracer
from app.instrumentation.types import SpanKind, TraceRecord, TraceStatus
from app.v3 import causal, incidents
from app.v3.recorder import Recorder
from finance_workflow import verify
from finance_workflow.cases import DATASET_NAME, DATASET_VERSION, all_cases
from finance_workflow.config import VERSION, WORKFLOW_ID, FinanceWorkflowConfig
from finance_workflow.corpus import CORPUS_VERSION
from finance_workflow.workflow import FinanceWorkflow

verify.install()


def case_by_key(key: str) -> dict[str, Any]:
    return next(c for c in all_cases() if c["case_key"] == key)


def grade(case: dict[str, Any], out: dict[str, Any] | None) -> bool:
    if out is None:
        return False
    if case["expect"].get("abstain"):
        return bool(out.get("abstained"))
    g = out.get("growth_pct")
    return g is not None and abs(float(g) - case["expect"]["growth_pct"]) <= 0.051


def run_case(factory: Any, case: dict[str, Any], config: FinanceWorkflowConfig, *, environment: str = "sandbox",
             trace_attributes: dict[str, Any] | None = None, resume: dict[str, Any] | None = None,
             open_incidents: bool = True) -> dict[str, Any]:
    trace_id = new_trace_id()
    cfg = config.model_dump()
    rec = TraceRecord(trace_id=trace_id, agent_id=WORKFLOW_ID, agent_version=VERSION, name="finance_report_workflow",
                      started_at=datetime.now(UTC), input_preview=f"{case['company']} FY{case['year']} revenue growth",
                      config=cfg, synthetic_fault=(case["inject"] or {}).get("mode"),
                      attributes={"config_hash": stable_hash(cfg), "case_key": case["case_key"],
                                  "dataset": f"{DATASET_NAME}@{DATASET_VERSION}", "corpus_version": CORPUS_VERSION,
                                  **(trace_attributes or {})})
    tracer = Tracer(rec, DbTraceSink(factory))
    out: dict[str, Any] | None = None
    error: BaseException | None = None
    try:
        with tracer.span("workflow.finance_report", SpanKind.AGENT, input={"company": case["company"], "year": case["year"]}) as root:
            with session_scope(factory) as s:
                s.execute(update(Trace).where(Trace.id == trace_id).values(environment=environment, source="in_process",
                                                                         workflow_id=WORKFLOW_ID))
            wf = FinanceWorkflow(tracer=tracer, recorder=Recorder(factory, trace_id=trace_id, agent_id=WORKFLOW_ID,
                                                                  workflow_id=WORKFLOW_ID),
                                 config=config, inject=case["inject"], resume=resume)
            out = wf.run(case["company"], case["year"])
            root.set_output(out)
    except Exception as exc:
        error = exc
    tracer.finish(TraceStatus.COMPLETED if error is None else TraceStatus.FAILED, error=error,
                  category=classify_exception(error) if error else None, output=(out or {}).get("answer"))
    correct = grade(case, out)
    with session_scope(factory) as s:
        from app.v3.policy.service import evaluate_trace

        policy = evaluate_trace(s, trace_id)
        loc = causal.localize(s, trace_id)
        if open_incidents:
            incidents.from_localization(s, trace_id, WORKFLOW_ID, loc)
        tr = s.get(Trace, trace_id)
        assert tr is not None
        tr.attributes = {**tr.attributes, "outcome": {"correct": correct, "expected": case["expect"],
                                                      "reported_growth_pct": (out or {}).get("growth_pct"),
                                                      "graded_from": "frozen_case_expectation"},
                         "localization": {"status": loc["status"], "root": loc["root"]}}
    return {"trace_id": trace_id, "case_key": case["case_key"], "output": out, "correct": correct,
            "duration_ms": tracer.trace.duration_ms, "localization": loc, "policy_failures": [p["policy_id"] for p in policy if p["result"] == "FAIL"], "error": repr(error) if error else None}
