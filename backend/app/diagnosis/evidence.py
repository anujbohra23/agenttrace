"""Read-only investigation tools for the Failure Investigator.

Every tool opens its own ``READ ONLY`` PostgreSQL transaction, so the investigator is
structurally unable to modify historical traces, even through a bug.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import EvalCase, EvalResult, Execution, Experiment, Span, Trace


@contextmanager
def read_only(factory: sessionmaker[Session]) -> Iterator[Session]:
    s = factory()
    try:
        s.execute(text("SET TRANSACTION READ ONLY"))
        yield s
    finally:
        s.rollback()
        s.close()


def _offset_ms(trace: Trace, span: Span) -> float:
    return round((span.started_at - trace.started_at).total_seconds() * 1000, 1)


def span_brief(trace: Trace, s: Span) -> dict[str, Any]:
    return {"span_id": s.id, "parent_span_id": s.parent_span_id, "name": s.name, "kind": s.kind,
            "status": s.status, "offset_ms": _offset_ms(trace, s), "duration_ms": s.duration_ms,
            "error_category": s.error_category, "error_message": (s.error_message or "")[:400] or None,
            "tool_name": s.tool_name, "model_name": s.model_name}


class InvestigationTools:
    def __init__(self, factory: sessionmaker[Session], trace_id: str) -> None:
        self.factory = factory
        self.trace_id = trace_id

    def _load(self, s: Session) -> tuple[Trace, list[Span]]:
        tr = s.get(Trace, self.trace_id)
        if tr is None:
            raise KeyError(f"trace {self.trace_id} not found")
        spans = list(s.scalars(select(Span).where(Span.trace_id == self.trace_id).order_by(Span.started_at,
                                                                                           Span.sequence)))
        return tr, spans

    def get_trace(self, _: Any = None) -> dict[str, Any]:
        with read_only(self.factory) as s:
            tr, spans = self._load(s)
            ex = s.get(Execution, tr.execution_id) if tr.execution_id else None
            return {
                "trace_id": tr.id, "agent_id": tr.agent_id, "agent_version": tr.agent_version, "status": tr.status,
                "duration_ms": tr.duration_ms, "error_category": tr.error_category,
                "error_message": tr.error_message, "model_name": tr.model_name, "synthetic_fault": tr.synthetic_fault,
                "span_count": len(spans), "input": tr.input_preview, "output": (tr.output_preview or "")[:600],
                "execution_id": tr.execution_id, "experiment_id": tr.experiment_id, "eval_run_id": tr.eval_run_id,
                "execution_output": _compact_output(ex.output if ex else None),
            }

    def get_span_tree(self, _: Any = None) -> dict[str, Any]:
        with read_only(self.factory) as s:
            _, spans = self._load(s)
            children: dict[str | None, list[Span]] = {}
            for sp in spans:
                children.setdefault(sp.parent_span_id, []).append(sp)

            def node(sp: Span, depth: int) -> dict[str, Any]:
                kids = children.get(sp.id, []) if depth < 6 else []
                return {"id": sp.id, "name": sp.name, "status": sp.status, "ms": sp.duration_ms,
                        **({"error": sp.error_category} if sp.error_category else {}),
                        **({"children": [node(k, depth + 1) for k in kids]} if kids else {})}

            return {"roots": [node(r, 0) for r in children.get(None, [])]}

    def get_failed_spans(self, _: Any = None) -> dict[str, Any]:
        with read_only(self.factory) as s:
            tr, spans = self._load(s)
            failed = [sp for sp in spans if sp.status == "ERROR"]
            ids_with_failed_child = {sp.parent_span_id for sp in failed}
            leaves = [sp for sp in failed if sp.id not in ids_with_failed_child]
            earliest = min(leaves, key=lambda sp: (sp.started_at, sp.sequence)) if leaves else None
            chain: list[str] = []
            by_id = {sp.id: sp for sp in spans}
            cur = earliest
            while cur is not None:
                chain.append(cur.id)
                cur = by_id.get(cur.parent_span_id) if cur.parent_span_id else None
            return {"failed": [span_brief(tr, sp) for sp in failed],
                    "earliest_error": span_brief(tr, earliest) if earliest else None,
                    "error_chain": chain,
                    "error_details": (earliest.attributes or {}).get("error_details") if earliest else None}

    def get_tool_errors(self, _: Any = None) -> dict[str, Any]:
        with read_only(self.factory) as s:
            tr, spans = self._load(s)
            tools = [sp for sp in spans if sp.kind == "tool"]
            return {"tool_calls": len(tools),
                    "errors": [{**span_brief(tr, sp), "input": (sp.input_preview or "")[:300],
                                "details": (sp.attributes or {}).get("error_details")}
                               for sp in tools if sp.status == "ERROR"],
                    "repeated_calls": [{"span_id": sp.id, "tool": sp.tool_name, "input": (sp.input_preview or "")[:200],
                                        "identical_call_count": (sp.attributes or {}).get("identical_call_count")}
                                       for sp in tools if (sp.attributes or {}).get("repeated_call")]}

    def get_model_call_metadata(self, _: Any = None) -> dict[str, Any]:
        with read_only(self.factory) as s:
            tr, spans = self._load(s)
            out = []
            for sp in spans:
                if sp.kind != "llm":
                    continue
                a = sp.attributes or {}
                out.append({**span_brief(tr, sp), "input_tokens": sp.input_tokens, "output_tokens": sp.output_tokens,
                            "attempt": a.get("attempt"), "timeout_s": a.get("timeout_s"),
                            "done_reason": a.get("done_reason"), "context_utilization": a.get("context_utilization")})
            validation = [span_brief(tr, sp) for sp in spans if sp.kind == "validation" and sp.status == "ERROR"]
            return {"llm_calls": out, "failed_validations": validation}

    def get_retrieval_results(self, _: Any = None) -> dict[str, Any]:
        with read_only(self.factory) as s:
            tr, spans = self._load(s)
            ex = s.get(Execution, tr.execution_id) if tr.execution_id else None
            searches = []
            for sp in spans:
                if sp.kind == "tool" and sp.tool_name == "search_documents":
                    searches.append({"span_id": sp.id, "status": sp.status, "query": (sp.input_preview or "")[:200],
                                     "duration_ms": sp.duration_ms})
            stages = [{"span_id": sp.id, "name": sp.name, "parent_span_id": sp.parent_span_id,
                       "duration_ms": sp.duration_ms, "top": (sp.output_preview or "")[:400]}
                      for sp in spans if sp.kind in ("retrieval", "rerank")]
            out = (ex.output or {}) if ex else {}
            return {"strategy": (tr.config or {}).get("retrieval_strategy"), "searches": searches,
                    "stages": stages[:12], "retrieved_passage_ids": (out.get("retrieved_passage_ids")
                                                                     or out.get("ranked_passage_ids") or [])[:15],
                    "passages_used": out.get("passages_used")}

    def get_evaluation_result(self, _: Any = None) -> dict[str, Any]:
        with read_only(self.factory) as s:
            r = s.scalar(select(EvalResult).where(EvalResult.trace_id == self.trace_id))
            if r is None:
                return {"evaluated": False}
            case = s.get(EvalCase, r.case_id)
            return {"evaluated": True, "eval_result_id": r.id, "case_key": r.case_key, "passed": r.passed,
                    "correctness": r.correctness, "failure_category": r.failure_category,
                    "retrieval": (r.metrics or {}).get("retrieval"), "grounding": (r.metrics or {}).get("grounding"),
                    "expected_answer": case.expected_answer if case else None,
                    "relevant_passages": case.relevant_passages if case else None,
                    "answerable": case.answerable if case else None,
                    "correctness_detail": (r.details or {}).get("correctness")}

    def compare_with_successful_trace(self, _: Any = None) -> dict[str, Any]:
        with read_only(self.factory) as s:
            tr, spans = self._load(s)
            q = (select(Trace).where(Trace.agent_id == tr.agent_id, Trace.status == "COMPLETED",
                                     Trace.error_span_count == 0, Trace.id != tr.id))
            same_input = s.scalar(q.where(Trace.input_preview == tr.input_preview)
                                  .order_by(Trace.started_at.desc()).limit(1))
            ref = same_input or s.scalar(q.where(Trace.synthetic_fault.is_(None))
                                         .order_by(Trace.started_at.desc()).limit(1))
            if ref is None:
                return {"found": False}
            ref_spans = list(s.scalars(select(Span).where(Span.trace_id == ref.id)
                                       .order_by(Span.started_at, Span.sequence)))

            def kinds(xs: list[Span]) -> dict[str, int]:
                d: dict[str, int] = {}
                for x in xs:
                    d[x.kind] = d.get(x.kind, 0) + 1
                return d
            # Fault-injection settings are test harness metadata, not agent configuration: hide them.
            cfg_a = {k: v for k, v in (tr.config or {}).items() if k != "fault"}
            cfg_b = {k: v for k, v in (ref.config or {}).items() if k != "fault"}
            diff = {k: {"this": cfg_a.get(k), "reference": cfg_b.get(k)}
                    for k in sorted(set(cfg_a) | set(cfg_b)) if cfg_a.get(k) != cfg_b.get(k)}
            names_a = [x.name for x in spans if x.kind == "node"]
            names_b = [x.name for x in ref_spans if x.kind == "node"]
            return {"found": True, "reference_trace_id": ref.id, "same_question": same_input is not None,
                    "reference_duration_ms": ref.duration_ms, "this_duration_ms": tr.duration_ms,
                    "span_kinds": {"this": kinds(spans), "reference": kinds(ref_spans)},
                    "node_path": {"this": names_a, "reference": names_b},
                    "config_differences": diff}

    def get_experiment_configuration(self, _: Any = None) -> dict[str, Any]:
        with read_only(self.factory) as s:
            tr = s.get(Trace, self.trace_id)
            assert tr is not None
            exp = s.get(Experiment, tr.experiment_id) if tr.experiment_id else None
            return {"trace_config": tr.config,
                    "experiment": None if exp is None else {
                        "id": exp.id, "name": exp.name, "baseline": exp.baseline_config,
                        "candidate": exp.candidate_config}}


def _compact_output(out: dict[str, Any] | None) -> dict[str, Any] | None:
    if not out:
        return None
    keep = ("answer", "abstained", "grounding", "uncertainty", "queries", "followups_used", "budget")
    d = {k: out.get(k) for k in keep if k in out}
    if "citations" in out:
        d["citations"] = [{k: c.get(k) for k in ("passage_id", "exists", "retrieved_in_run", "supported",
                                                  "support_score")} for c in out["citations"]]
    return d
