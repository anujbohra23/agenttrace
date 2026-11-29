"""P1: onboarding status for one external agent and source: where a developer is in the path from "nothing" to
"first evaluation, diagnosis and improvement", computed from records that already exist.

Read-only and aggregate. It reports what AgentTrace has *received* (a registration, traces, datasets, evaluations,
scorings, verdicts, diagnoses) and never anything secret: no key material, no key ids, no case contents. Each step
says whether it is done and, if not, what the developer does next in their own environment (AgentTrace runs none
of their code). Held-out datasets are reported as such and never suggested for a first evaluation.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import (
    AgentDataset,
    AgentDatasetRole,
    AgentDatasetVersion,
    AgentDiagnosis,
    AgentEvalDefinition,
    AgentEvalScoring,
    AgentEvaluation,
    AgentGateVerdict,
    AgentRegistration,
    ImprovementExperiment,
    ProposalGeneration,
    Trace,
)

ID = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,63}$")


def _iso(v: Any) -> Any:
    return v.isoformat() if hasattr(v, "isoformat") else v


def status(s: Session, agent_id: str, source: str) -> dict[str, Any]:
    reg = s.get(AgentRegistration, agent_id)
    registered = reg is not None and reg.integration == "sdk"
    owner_ok = registered and reg is not None and reg.owner_source in (None, source)

    traces = select(Trace).where(Trace.agent_id == agent_id, Trace.source == source)
    n_traces = int(s.scalar(select(func.count()).select_from(traces.subquery())) or 0)
    by_env = dict(s.execute(select(Trace.environment, func.count()).where(
        Trace.agent_id == agent_id, Trace.source == source).group_by(Trace.environment)).all())
    last = s.scalar(traces.order_by(Trace.started_at.desc()).limit(1))

    datasets = []
    for d in s.scalars(select(AgentDataset).where(AgentDataset.agent_id == agent_id, AgentDataset.source == source)
                       .order_by(AgentDataset.created_at)):
        latest = s.scalar(select(AgentDatasetVersion).where(AgentDatasetVersion.dataset_id == d.id)
                          .order_by(AgentDatasetVersion.version.desc()).limit(1))
        role = s.get(AgentDatasetRole, d.id)
        datasets.append({"id": d.id, "name": d.name, "role": role.role if role else "improvement",
                         "latest_version": latest.version if latest else None,
                         "cases": latest.case_count if latest else 0})
    improvement_sets = [d for d in datasets if d["role"] != "holdout" and d["latest_version"]]

    evs = list(s.scalars(select(AgentEvaluation).where(AgentEvaluation.agent_id == agent_id,
                                                       AgentEvaluation.source == source)
                         .order_by(AgentEvaluation.created_at.desc()).limit(20)))
    ev_ids = [e.id for e in evs]
    finished = [e for e in evs if e.status in ("completed", "incomplete")]
    scorings = list(s.scalars(select(AgentEvalScoring).where(AgentEvalScoring.evaluation_id.in_(ev_ids)))) \
        if ev_ids else []
    verdicts = int(s.scalar(select(func.count()).select_from(AgentGateVerdict).where(
        AgentGateVerdict.baseline_evaluation_id.in_(ev_ids))) or 0) if ev_ids else 0
    suites = [d.id for d in s.scalars(select(AgentEvalDefinition).where(
        AgentEvalDefinition.agent_id == agent_id, AgentEvalDefinition.source == source,
        AgentEvalDefinition.kind == "suite"))]
    diag = s.scalar(select(AgentDiagnosis).where(AgentDiagnosis.agent_id == agent_id, AgentDiagnosis.source == source)
                    .order_by(AgentDiagnosis.created_at.desc()).limit(1))
    gens = int(s.scalar(select(func.count()).select_from(ProposalGeneration).where(
        ProposalGeneration.agent_id == agent_id, ProposalGeneration.source == source)) or 0)
    exps = int(s.scalar(select(func.count()).select_from(ImprovementExperiment).where(
        ImprovementExperiment.agent_id == agent_id, ImprovementExperiment.source == source)) or 0)

    def step(key: str, done: bool, title: str, detail: str, next_: str | None, link: str | None = None) -> dict[str, Any]:
        return {"key": key, "done": done, "title": title, "detail": detail, "next": None if done else next_,
                "link": link}
    latest_ev = evs[0] if evs else None
    steps = [
        step("register", registered and owner_ok, "Agent registered",
             (f"registered by the SDK as {reg.display_name!r} (sdk {reg.sdk_version or '?'})" if registered and reg
              else "no SDK registration yet") + ("" if owner_ok or reg is None else
                                                 f"; it belongs to source {reg.owner_source!r}, not {source!r}"),
             "run an integration example once: the SDK registers the agent with its source-bound key"),
        step("trace", n_traces > 0, "Trace received",
             f"{n_traces} trace(s) from this source" + (f"; last {last.status.lower()} {_iso(last.started_at)}"
                                                         if last else ""),
             "send a test trace from your environment (the example's --send-test-trace)",
             f"/runs/{last.id}" if last else None),
        step("dataset", bool(improvement_sets), "Evaluation dataset",
             f"{len(improvement_sets)} improvement dataset(s)" + (
                 f", {sum(1 for d in datasets if d['role'] == 'holdout')} held-out (never used for a first evaluation)"
                 if any(d["role"] == "holdout" for d in datasets) else ""),
             "create a dataset for this agent and source and upload a JSONL version", "/datasets"),
        step("evaluation", bool(finished), "First evaluation",
             (f"{len(evs)} evaluation(s); latest {latest_ev.status}" if latest_ev else "no evaluation yet"),
             "run your agent on the dataset with agenttrace-runner and a runner key (in your environment)",
             f"/agent-evaluations/{latest_ev.id}" if latest_ev else None),
        step("score", bool(scorings) and bool(suites), "Scored", f"{len(scorings)} scoring(s), {len(suites)} suite(s), "
             f"{verdicts} gate verdict(s)", "define a suite (what passing means) and score the evaluation",
             f"/agent-evaluations/{latest_ev.id}" if latest_ev else None),
        step("diagnose", diag is not None, "Diagnosis",
             f"latest diagnosis {diag.status.lower()}" if diag else "no diagnosis yet",
             "request a diagnosis of a scored evaluation (evidence-grounded; model hypotheses are labelled)",
             f"/agent-evaluations/diagnoses/{diag.id}" if diag else None),
        step("improve", gens > 0 or exps > 0, "Improvement",
             f"{gens} proposal generation(s), {exps} experiment(s)",
             "from a diagnosis, generate candidate changes; each needs human approvals before anything runs",
             f"/agent-evaluations/diagnoses/{diag.id}" if diag else None),
    ]
    nxt = next((x for x in steps if not x["done"]), None)
    return {"agent_id": agent_id, "source": source, "steps": steps, "next_step": nxt["key"] if nxt else None,
            "registration": None if reg is None else {
                "display_name": reg.display_name, "integration": reg.integration, "framework": reg.framework,
                "owner_source": reg.owner_source, "sdk_version": reg.sdk_version,
                "effective_level": reg.effective_level},
            "traces": {"count": n_traces, "by_environment": {str(k or "unknown"): int(v) for k, v in by_env.items()},
                       "last": None if last is None else {"id": last.id, "status": last.status,
                                                          "started_at": _iso(last.started_at),
                                                          "environment": last.environment,
                                                          "telemetry_status": last.telemetry_status}},
            "datasets": datasets,
            "evaluations": [{"id": e.id, "status": e.status, "dataset_id": e.dataset_id,
                             "created_at": _iso(e.created_at)} for e in evs[:5]],
            "labels": {"secrets": "no key material is ever shown here; a key's secret is shown once, when created",
                       "execution": "AgentTrace runs none of your code: the SDK and the runner run in your environment"}}
