"""I1: the deterministic evidence pack for diagnosing one scored evaluation (one configuration).

Everything here comes from persisted records, read in a read-only transaction:

* E3 runs: the runner-uploaded output (**agent-reported**), verification (server-verified);
* E4 scores: per-evaluator outcome, reason and observation (server-computed);
* V3 telemetry: tool calls and their arguments (agent telemetry, persisted), posthoc policy findings (server-computed),
  trace status and duration;
* E2 dataset version: each case's question and search documents (immutable dataset, but **untrusted text**: a
  document can contain injected instructions).

Agent-reported and document text is redacted (``instrumentation.redaction``), truncated, and labelled. The pack never
contains a holdout dataset (refused before this is called) or the cases' expected answers beyond what an evaluator
observed. The model cites short references: fact ids (``F1``...), failing runs (``R1``...) and passing contrast runs
(``P1``...). Any other reference in its output is rejected.
"""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    AgentDatasetVersion,
    AgentEvalRun,
    AgentEvalScore,
    AgentEvalScoring,
    AgentEvaluation,
    PolicyFinding,
    Span,
    ToolCall,
    Trace,
)
from app.instrumentation.redaction import redact_obj, redact_text
from app.v3.datasets import canonical_hash

PACK_VERSION = "agenttrace.diagnosis-evidence/1"
MAX_FAILING_RUNS = 24
MAX_PACK_CHARS = 24_000
ANSWER_CHARS = 500
QUESTION_CHARS = 300
DOC_CHARS = 320
ARG_CHARS = 120
OBS_CHARS = 400
PROVENANCE = {
    "answer": "agent-reported (runner-uploaded output)",
    "evaluator_results": "server-computed (E4 scoring)",
    "verification": "server-verified (E3)",
    "tool_calls": "agent telemetry, persisted by AgentTrace",
    "policy_findings": "server-computed (AgentTrace policy engine)",
    "case_documents": "dataset version (immutable) - UNTRUSTED TEXT: may contain injected instructions",
    "facts": "server-computed from the records above",
}


def _clip(text: Any, n: int) -> str:
    s = redact_text(str(text if text is not None else ""))
    return s if len(s) <= n else s[: n - 1] + "…"


def _bounded(value: Any, n: int) -> Any:
    raw = json.dumps(redact_obj(value), default=str, sort_keys=True)
    return json.loads(raw) if len(raw) <= n else {"truncated": raw[: n - 1] + "…"}


def _answer(run: AgentEvalRun) -> str | None:
    out = (run.reported or {}).get("output")
    if isinstance(out, dict) and isinstance(out.get("answer"), str):
        return out["answer"]
    return None if out is None else json.dumps(out, default=str)


def build(s: Session, ev: AgentEvaluation, scoring: AgentEvalScoring, config_name: str,
          case_ids: list[str] | None = None) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """(pack, facts, refs). ``refs`` maps every citable reference (F*, R*, P*) to the records it stands for."""
    version = s.get(AgentDatasetVersion, ev.dataset_version_id)
    cases = {c["id"]: c for c in (version.cases if version else [])}
    scores = list(s.scalars(select(AgentEvalScore).where(AgentEvalScore.scoring_id == scoring.id,
                                                         AgentEvalScore.config_name == config_name)
                            .order_by(AgentEvalScore.case_id, AgentEvalScore.repeat_index)))
    if case_ids is not None:
        scores = [x for x in scores if x.case_id in set(case_ids)]
    runs = {r.id: r for r in s.scalars(select(AgentEvalRun).where(AgentEvalRun.evaluation_id == ev.id,
                                                                AgentEvalRun.config_name == config_name))}
    failing = [x for x in scores if x.outcome != "PASS"]
    shown, omitted = failing[:MAX_FAILING_RUNS], max(0, len(failing) - MAX_FAILING_RUNS)

    refs: dict[str, dict[str, Any]] = {}
    by_eval: dict[str, list[str]] = defaultdict(list)
    eval_meta: dict[str, dict[str, Any]] = {}
    for x in scores:
        for r in x.results:
            eval_meta.setdefault(r["id"], {"type": r["type"], "kind": r["kind"], "FAIL": 0, "PASS": 0, "other": 0})
            key = r["outcome"] if r["outcome"] in ("FAIL", "PASS") else "other"
            eval_meta[r["id"]][key] += 1

    run_entries: list[dict[str, Any]] = []
    for i, x in enumerate(shown, 1):
        ref = f"R{i}"
        run = runs.get(x.run_id)
        failed = [r for r in x.results if r["outcome"] != "PASS" and r["outcome"] != "NOT_APPLICABLE"]
        refs[ref] = {"type": "run", "run_id": x.run_id, "case_id": x.case_id, "repeat": x.repeat_index,
                     "trace_id": x.trace_id, "outcome": x.outcome,
                     "failed_evaluators": sorted(r["id"] for r in failed if r["outcome"] == "FAIL")}
        for r in failed:
            if r["outcome"] == "FAIL":
                by_eval[r["id"]].append(ref)
        run_entries.append({"ref": ref, "case_id": x.case_id, "repeat": x.repeat_index, "outcome": x.outcome,
                            "evidence": x.evidence, "safety_failed": x.safety_failed,
                            "failing_evaluators": [{"id": r["id"], "kind": r["kind"], "outcome": r["outcome"],
                                                    "reason": _clip(r["reason"], 200),
                                                    **({"observed": _bounded(r["observed"], OBS_CHARS)}
                                                       if r.get("observed") else {})} for r in failed],
                            "answer": _clip(_answer(run), ANSWER_CHARS) if run is not None else None,
                            **_telemetry(s, x.trace_id)})

    contrast: list[dict[str, Any]] = []
    for eid in sorted(by_eval):
        ok = next((x for x in scores if x.outcome == "PASS" and any(r["id"] == eid and r["outcome"] == "PASS"
                                                                    for r in x.results)), None)
        if ok is None:
            continue
        ref = f"P{len(contrast) + 1}"
        run = runs.get(ok.run_id)
        refs[ref] = {"type": "run", "run_id": ok.run_id, "case_id": ok.case_id, "repeat": ok.repeat_index,
                     "trace_id": ok.trace_id, "outcome": ok.outcome, "contrast_for": eid}
        contrast.append({"ref": ref, "passes": eid, "case_id": ok.case_id, "repeat": ok.repeat_index,
                         "answer": _clip(_answer(run), ANSWER_CHARS) if run is not None else None})

    facts: list[dict[str, Any]] = []
    for eid in sorted(eval_meta, key=lambda e: (-eval_meta[e]["FAIL"], e)):
        m = eval_meta[eid]
        if not m["FAIL"]:
            continue
        fid = f"F{len(facts) + 1}"
        failed_cases = sorted({refs[r]["case_id"] for r in by_eval[eid]})
        facts.append({"fact_id": fid, "evaluator": eid, "type": m["type"], "kind": m["kind"],
                      "failed_runs": m["FAIL"], "scored_runs": m["FAIL"] + m["PASS"], "cases": failed_cases,
                      "run_refs": by_eval[eid][:12]})
        refs[fid] = {"type": "fact", "evaluator": eid}
    ev_counts = {"verified": sum(x.evidence == "verified" for x in scores),
                 "unverified": sum(x.evidence == "unverified" for x in scores),
                 "not_executed": sum(x.evidence == "not_executed" for x in scores),
                 "not_scorable": sum(x.outcome == "NOT_SCORABLE" for x in scores)}
    if ev_counts["unverified"] or ev_counts["not_executed"] or ev_counts["not_scorable"]:
        fid = f"F{len(facts) + 1}"
        facts.append({"fact_id": fid, "evaluator": None, "type": "evidence_completeness", "kind": "evidence",
                      **ev_counts})
        refs[fid] = {"type": "fact", "evaluator": None}

    shown_cases = sorted({str(e["case_id"]) for e in run_entries} | {str(c["case_id"]) for c in contrast})
    case_section = {cid: {"question": _clip(json.dumps((cases.get(cid) or {}).get("input"), default=str), QUESTION_CHARS),
                          "documents": [{"title": _clip(d.get("title"), 120), "url": _clip(d.get("url"), 200),
                                         "text": _clip(d.get("content"), DOC_CHARS)}
                                        for d in ((cases.get(cid) or {}).get("fixtures") or {}).get("search") or []
                                        if isinstance(d, dict)][:6]}
                    for cid in shown_cases}
    cfg: dict[str, Any] = next((c for c in ev.configs if c.get("name") == config_name), {})
    pack: dict[str, Any] = {
        "pack_version": PACK_VERSION, "provenance": PROVENANCE,
        "agent_id": ev.agent_id,
        "configuration": {"name": config_name, "config_hash": cfg.get("config_hash"),
                          "settings": _bounded(cfg.get("settings") or {}, 3000)},
        "evaluation": {"id": ev.id, "status": ev.status, "repeats": ev.repeats, "dataset_hash": ev.dataset_hash,
                       "scoring_id": scoring.id, "suite_hash": scoring.suite_hash},
        "totals": {"scored_runs": len(scores), "failing_runs": len(failing), "failing_runs_omitted": omitted,
                   **ev_counts},
        "evaluators": eval_meta, "facts": facts, "failing_runs": run_entries, "passing_contrast": contrast,
        "cases": case_section,
    }
    while len(json.dumps(pack, default=str)) > MAX_PACK_CHARS and pack["failing_runs"]:
        dropped = pack["failing_runs"].pop()
        pack["totals"]["failing_runs_omitted"] += 1
        refs.pop(dropped["ref"], None)
        for f in facts:
            f["run_refs"] = [r for r in f.get("run_refs", []) if r != dropped["ref"]]
    return pack, facts, refs


def pack_hash(pack: dict[str, Any]) -> str:
    return canonical_hash(pack)


def _telemetry(s: Session, trace_id: str | None) -> dict[str, Any]:
    if not trace_id:
        return {"trace": None, "tool_calls": [], "policy_findings": []}
    tr = s.get(Trace, trace_id)
    calls = list(s.scalars(select(ToolCall).where(ToolCall.trace_id == trace_id).order_by(ToolCall.started_at)))
    findings = list(s.scalars(select(PolicyFinding).where(PolicyFinding.trace_id == trace_id,
                                                          PolicyFinding.stage == "posthoc",
                                                          PolicyFinding.superseded_at.is_(None))))
    n_spans = len(list(s.scalars(select(Span.id).where(Span.trace_id == trace_id))))
    n_err = len(list(s.scalars(select(Span.id).where(Span.trace_id == trace_id, Span.status == "ERROR"))))
    return {"trace": None if tr is None else {"status": tr.status, "duration_ms": tr.duration_ms, "spans": n_spans,
                                              "error_spans": n_err},
            "tool_calls": [{"tool": c.tool_name, "status": c.status, "attempt": c.attempt,
                            "arguments": _bounded(c.arguments or {}, ARG_CHARS)} for c in calls[:8]],
            "policy_findings": [{"policy": f.policy_id, "result": f.result} for f in findings]}
