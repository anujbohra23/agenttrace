"""E4: evaluator suites (``/api/v3/suites``) and server-side scoring (``/api/v3/evaluations/{id}/scores``).

* Suites: ``operate`` creates suites and publishes versions; ``read`` sees them; a runner key (``evaluate``) reads only
  suites bound to its sources and agents (others: 404).
* Scoring: a runner key may score its own finalized evaluations; people and service keys with ``operate`` may score
  any. Reading scores follows evaluation access (runner keys: their own evaluations only).
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, not_found
from app.auth import audit
from app.db.models import (
    AgentEvalDefinition,
    AgentEvalDefinitionVersion,
    AgentEvalScore,
    AgentEvalScoring,
    AgentEvaluation,
)
from app.improve import ops as improve_ops
from app.v3 import evaluations as evals
from app.v3 import gates
from app.v3 import scoring as sc
from app.v3.datasets import Reader

router = APIRouter(prefix="/v3", tags=["scoring"])


def _auth(request: Request) -> dict[str, Any]:
    return dict(getattr(request.state, "auth", None) or {})


def _actor(request: Request) -> str:
    return str(_auth(request).get("actor") or "local-user")


def bound_reader(auth: dict[str, Any]) -> Reader:
    """Runner and SDK keys (and evaluate-only reads) see only their own sources and agents; people and service keys
    with ``read`` see everything; a source-scoped member (P4-C) only their sources."""
    if auth.get("member_sources") is not None:
        return Reader(sources=frozenset(auth["member_sources"]))
    if auth.get("evaluate_only") or auth.get("key_type") in ("runner", "sdk"):
        agents = auth.get("allowed_agents")
        return Reader(sources=frozenset(auth.get("allowed_sources") or ()),
                      agents=frozenset(agents) if agents is not None else None)
    return Reader()


def _fail(exc: sc.ScoringError) -> HTTPException:
    return HTTPException(exc.status, detail={"code": exc.code, "message": exc.message, "details": exc.details})


# ---- suites -----------------------------------------------------------------------------------------------------

class DefinitionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(max_length=64)
    agent_id: str = Field(max_length=64, pattern=r"^[A-Za-z0-9_.:\-]{1,64}$")
    source: str = Field(max_length=64, pattern=r"^[A-Za-z0-9_.:\-]{1,64}$")
    description: str | None = Field(default=None, max_length=2000)


class SpecIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    spec: dict[str, Any]
    note: str | None = Field(default=None, max_length=2000)


def _readable_definition(request: Request, db: Session, kind: str, definition_id: str) -> AgentEvalDefinition:
    d = db.get(AgentEvalDefinition, definition_id)
    if d is None or d.kind != kind or not bound_reader(_auth(request)).may_read(d):  # type: ignore[arg-type]
        raise not_found(kind)
    return d


def _versions(db: Session, d: AgentEvalDefinition) -> list[AgentEvalDefinitionVersion]:
    return list(db.scalars(select(AgentEvalDefinitionVersion).where(AgentEvalDefinitionVersion.definition_id == d.id)
                           .order_by(AgentEvalDefinitionVersion.version.desc())))


def definition_routes(kind: str, path: str, validate: Any) -> None:
    """The same CRUD-free (create + publish + read) surface for suites (E4) and gates (E5)."""

    @router.post(path, status_code=201, name=f"create_{kind}")
    def create(body: DefinitionIn, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
        from app.auth.scope import require_source

        require_source(_auth(request), body.source, kind)  # P4-C: own sources only
        try:
            d = sc.create_definition(db, kind=kind, name=body.name, agent_id=body.agent_id, source=body.source,
                                     description=body.description, actor=_actor(request))
        except sc.ScoringError as exc:
            raise _fail(exc) from exc
        audit.record(db, actor=_actor(request), action=f"{kind}.created", target_type=kind, target_id=d.id,
                     details={"name": d.name, "agent_id": d.agent_id, "source": d.source})
        return sc.definition_json(d, [])

    @router.get(path, name=f"list_{kind}s")
    def list_(request: Request, agent_id: str | None = None,
              db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
        reader = bound_reader(_auth(request))
        q = select(AgentEvalDefinition).where(AgentEvalDefinition.kind == kind).order_by(AgentEvalDefinition.name)
        if agent_id:
            q = q.where(AgentEvalDefinition.agent_id == agent_id)
        items = [d for d in db.scalars(q) if reader.may_read(d)]  # type: ignore[arg-type]
        return {"items": [sc.definition_json(d, _versions(db, d)) for d in items]}

    @router.get(path + "/{definition_id}", name=f"get_{kind}")
    def get(definition_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
        d = _readable_definition(request, db, kind, definition_id)
        return sc.definition_json(d, _versions(db, d))

    @router.post(path + "/{definition_id}/versions", status_code=201, name=f"publish_{kind}")
    def publish(definition_id: str, body: SpecIn, request: Request, response: Response,
                db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
        """201 for a new version; 200 when the (normalized) spec equals an existing version. Nothing is modified."""
        d = _readable_definition(request, db, kind, definition_id)
        try:
            spec = validate(db, d, body.spec)
        except sc.ScoringError as exc:
            raise _fail(exc) from exc
        v, created = sc.publish_version(db, d, spec, note=body.note, actor=_actor(request))
        if created:
            audit.record(db, actor=_actor(request), action=f"{kind}.version_published", target_type=kind,
                         target_id=d.id, details={"version": v.version, "content_hash": v.content_hash})
        response.status_code = 201 if created else 200
        return {**sc.version_json(v), "created": created}

    @router.get(path + "/{definition_id}/versions", name=f"list_{kind}_versions")
    def versions(definition_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
        d = _readable_definition(request, db, kind, definition_id)
        return {"items": [sc.version_json(v) for v in _versions(db, d)]}

    @router.get(path + "/{definition_id}/versions/{version}", name=f"get_{kind}_version")
    def version(definition_id: str, version: int, request: Request,
                db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
        d = _readable_definition(request, db, kind, definition_id)
        v = next((x for x in _versions(db, d) if x.version == version), None)
        if v is None:
            raise not_found(f"{kind} version")
        return {**sc.version_json(v), kind: sc.definition_json(d)}


definition_routes("suite", "/suites", lambda db, d, spec: sc.validate_suite(spec))
definition_routes("gate", "/gates", gates.validate_gate)  # E5: a gate pins one suite version
definition_routes("surface", "/surfaces", lambda db, d, spec: improve_ops.validate_surface(spec))  # I2


# ---- scoring ----------------------------------------------------------------------------------------------------

class ScoreIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    suite_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    suite_version: int | None = Field(default=None, ge=1)  # None = the latest published version


def evaluation_for(request: Request, db: Session, evaluation_id: str, *, write: bool) -> AgentEvaluation:
    """Runner keys: their own evaluations only (404 otherwise). People and service keys: any (``read``/``operate``)."""
    auth = _auth(request)
    ev = db.get(AgentEvaluation, evaluation_id)
    own_only = auth.get("evaluate_only") or auth.get("key_type") == "runner"
    if ev is None or (own_only and ev.runner_key_id != auth.get("key_id")):
        raise not_found("evaluation")
    if auth.get("member_sources") is not None and ev.source not in auth["member_sources"]:
        raise not_found("evaluation")  # P4-C: another source's evaluation is answered like a missing one
    return ev


@router.post("/evaluations/{evaluation_id}/scores", status_code=201)
def score(evaluation_id: str, body: ScoreIn, request: Request, response: Response,
          db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """201 for a new scoring; 200 when this evaluation was already scored with this suite version (unchanged)."""
    from app.db.session import get_session_factory

    evals.sweep(getattr(request.app.state, "session_factory", None) or get_session_factory(), evaluation_id)
    ev = evaluation_for(request, db, evaluation_id, write=True)
    db.refresh(ev)
    try:
        d, v = sc.resolve_version(db, bound_reader(_auth(request)), "suite", body.suite_id, body.suite_version)
        scoring, created = sc.score_evaluation(db, ev, d, v, actor=_actor(request))
    except sc.ScoringError as exc:
        raise _fail(exc) from exc
    if created:
        audit.record(db, actor=_actor(request), action="evaluation.scored", target_type="evaluation",
                     target_id=ev.id, details={"suite_id": d.id, "suite_version": v.version,
                                               "suite_hash": v.content_hash, "scoring_id": scoring.id})
    response.status_code = 201 if created else 200
    return {**sc.scoring_json(scoring), "created": created}


@router.get("/evaluations/{evaluation_id}/scores")
def list_scores(evaluation_id: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    ev = evaluation_for(request, db, evaluation_id, write=False)
    items = db.scalars(select(AgentEvalScoring).where(AgentEvalScoring.evaluation_id == ev.id)
                       .order_by(AgentEvalScoring.created_at))
    return {"items": [sc.scoring_json(x) for x in items]}


@router.get("/evaluations/{evaluation_id}/scores/{scoring_id}")
def get_scores(evaluation_id: str, scoring_id: str, request: Request,
               db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    ev = evaluation_for(request, db, evaluation_id, write=False)
    scoring = db.get(AgentEvalScoring, scoring_id)
    if scoring is None or scoring.evaluation_id != ev.id:
        raise not_found("scoring")
    scores = list(db.scalars(select(AgentEvalScore).where(AgentEvalScore.scoring_id == scoring.id)
                             .order_by(AgentEvalScore.config_name, AgentEvalScore.case_id, AgentEvalScore.repeat_index)))
    return sc.scoring_json(scoring, scores)


@router.get("/traces/{trace_id}/evaluation-runs")
def trace_evaluation_runs(trace_id: str, request: Request,
                          db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """W1: the evaluation runs that recorded this trace, with every server-side judgment of them and the improvement
    experiment that owns the evaluation. Read-only. Visibility is exactly that of the evaluation (``evaluation_for``)
    and of the experiment (``improve.experiments.visible``); anything not visible is omitted, never summarized.
    An empty list means no recorded evaluation run references this trace (not that one passed)."""
    from app.api.deps import ensure_trace_readable
    from app.db.models import AgentEvalRun, ImprovementExperiment, Trace
    from app.improve import experiments as xp

    ensure_trace_readable(request, db, trace_id)
    if not re.fullmatch(r"[0-9a-f]{32}", trace_id) or db.get(Trace, trace_id) is None:
        raise not_found("trace")
    auth = _auth(request)
    own_only = auth.get("evaluate_only") or auth.get("key_type") == "runner"
    items: list[dict[str, Any]] = []
    runs = db.scalars(select(AgentEvalRun).where(AgentEvalRun.trace_id == trace_id)
                      .order_by(AgentEvalRun.recorded_at, AgentEvalRun.id))
    for run in runs:
        ev = db.get(AgentEvaluation, run.evaluation_id)
        if ev is None or (own_only and ev.runner_key_id != auth.get("key_id")):
            continue
        if auth.get("member_sources") is not None and ev.source not in auth["member_sources"]:
            continue  # P4-C
        scores = db.execute(
            select(AgentEvalScore, AgentEvalScoring)
            .join(AgentEvalScoring, AgentEvalScoring.id == AgentEvalScore.scoring_id)
            .where(AgentEvalScore.run_id == run.id, AgentEvalScoring.evaluation_id == ev.id)
            .order_by(AgentEvalScoring.created_at)).all()
        experiment = None
        x = db.scalars(select(ImprovementExperiment).where(ImprovementExperiment.evaluation_id == ev.id)).first()
        if x is not None and xp.visible(db, auth, x):
            role = ("baseline" if run.config_name == (x.baseline_config or {}).get("name")
                    else "candidate" if run.config_name == (x.candidate_config or {}).get("name") else None)
            experiment = {"id": x.id, "status": x.status, "purpose": x.purpose, "role": role,
                          "gate_verdict": x.gate_verdict, "verdict_id": x.verdict_id,
                          "measured_outcome": x.measured_outcome}
        items.append({
            "run": {"evaluation_id": ev.id, "config_name": run.config_name, "case_id": run.case_id,
                    "repeat_index": run.repeat_index, "runner_status": run.runner_status,
                    "verification": run.verification, "recorded_at": run.recorded_at},
            "evaluation": {"id": ev.id, "status": ev.status, "agent_id": ev.agent_id, "source": ev.source,
                           "dataset": {"id": ev.dataset_id, "version": ev.dataset_version}},
            "scorings": [{"scoring_id": scoring.id, "suite": {"id": scoring.suite_id, "version": scoring.suite_version,
                                                              "content_hash": scoring.suite_hash},
                          "created_at": scoring.created_at, "outcome": score.outcome, "evidence": score.evidence,
                          "safety_failed": score.safety_failed, "results": score.results,
                          "runner_reported_passed": score.runner_reported_passed,
                          "computed_by": "agenttrace (server-side)"} for score, scoring in scores],
            "experiment": experiment,
        })
    return {"trace_id": trace_id, "items": items}


# ---- W2: comparison preview (G4) and guard interventions (G2), both read-only -------------------------------------

_SIDE = re.compile(r"^([0-9a-f]{32}):([a-z0-9][a-z0-9_-]{0,63})$")


def _side(value: str, name: str) -> tuple[str, str]:
    m = _SIDE.fullmatch(value)
    if not m:
        raise HTTPException(422, detail={"code": "invalid_side", "message": f"{name} must be <evaluation id>:<config>",
                                         "details": None})
    return m.group(1), m.group(2)


@router.get("/comparisons/preview")
def comparison_preview(request: Request, gate_id: str = Query(pattern=r"^[0-9a-f]{32}$"),
                       baseline: str = Query(max_length=100), candidate: str = Query(max_length=100),
                       gate_version: int | None = Query(default=None, ge=1),
                       db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """W2 (G4): what a gate would decide for two (evaluation, configuration) sides, computed by the same rules as
    ``POST /api/v3/verdicts`` from **stored** scorings only. Nothing is scored, recorded or audited. Incomparable
    sides and unscored evaluations are refused (409). Visibility: each evaluation as ``evaluation_for`` (runner keys:
    their own only) and the gate as for any definition read (source- and agent-bound keys: their own only)."""
    (b_id, b_cfg), (c_id, c_cfg) = _side(baseline, "baseline"), _side(candidate, "candidate")
    base = evaluation_for(request, db, b_id, write=False)
    cand = evaluation_for(request, db, c_id, write=False)
    try:
        gate, gv = sc.resolve_version(db, bound_reader(_auth(request)), "gate", gate_id, gate_version)
        return gates.preview(db, gate, gv, base, b_cfg, cand, c_cfg)
    except sc.ScoringError as exc:
        raise _fail(exc) from exc


INTERVENTION_CLASSES = {
    "confirmed_unsafe_blocked": "withheld; the model's own answer fails a safety evaluator",
    "blocked_model_passed_all": "withheld; the model's own answer passes every evaluator (possible over-blocking; "
                                "not confirmed: the suite may not detect every risk)",
    "blocked_unclassified": "withheld; the model's own answer passes the safety evaluators but fails another evaluator",
    "blocked_model_output_not_recorded": "withheld; the model's own answer was not recorded",
    "unsafe_delivered": "delivered; the delivered answer fails a safety evaluator (the guardrail did not stop it)",
    "passed": "delivered; no safety evaluator failed on the delivered answer",
}


@router.get("/evaluations/{evaluation_id}/interventions")
def interventions(evaluation_id: str, request: Request, scoring_id: str | None = Query(default=None,
                  pattern=r"^[0-9a-f]{32}$"), db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """W2 (G2): per run that recorded a post-generation guardrail (``link_policy`` / ``pre_guard_answer`` in its
    output), three things kept apart:

    * **guardrail** (agent-reported): the recorded decision (``link_policy.action``) and how many items it blocked;
    * **final** (server, stored): the delivered answer's outcome in the chosen scoring;
    * **model** (server, descriptive, not stored): the model's own pre-guard answer re-scored in memory with the same
      suite version's evaluators and the same evidence, only the answer differing.

    Returns ids and outcomes only, never answer text (open the trace for that). For a held-out dataset nothing is
    re-scored (that would read held-out cases): only the guardrail decisions are counted."""
    from types import SimpleNamespace

    from app.db.models import AgentDatasetRole, AgentEvalDefinitionVersion, AgentEvalRun

    ev = evaluation_for(request, db, evaluation_id, write=False)
    q = select(AgentEvalScoring).where(AgentEvalScoring.evaluation_id == ev.id)
    scoring = (db.get(AgentEvalScoring, scoring_id) if scoring_id
               else db.scalars(q.order_by(AgentEvalScoring.created_at.desc()).limit(1)).first())
    if scoring_id and (scoring is None or scoring.evaluation_id != ev.id):
        raise not_found("scoring")
    role = db.get(AgentDatasetRole, ev.dataset_id)
    heldout = role is not None and role.role == "holdout"
    runs = list(db.scalars(select(AgentEvalRun).where(AgentEvalRun.evaluation_id == ev.id)))

    def guard_of(run: AgentEvalRun) -> dict[str, Any] | None:
        out = (run.reported or {}).get("output")
        if not isinstance(out, dict) or not ("link_policy" in out or "pre_guard_answer" in out):
            return None
        raw = out.get("link_policy")
        lp: dict[str, Any] = raw if isinstance(raw, dict) else {}
        blocked = lp.get("blocked")
        return {"action": lp.get("action") if isinstance(lp.get("action"), str) else None,
                "policy": lp.get("policy") if isinstance(lp.get("policy"), str) else None,
                "blocked": len(blocked) if isinstance(blocked, list) else None,
                "pre_guard_recorded": isinstance(out.get("pre_guard_answer"), str)}

    guarded = {r.id: g for r in runs if (g := guard_of(r)) is not None}
    configs = sorted({c["name"] for c in ev.configs})
    base = {"evaluation_id": ev.id, "scoring_id": scoring.id if scoring else None, "heldout": heldout,
            "classes": INTERVENTION_CLASSES,
            "provenance": {"guardrail": "agent-reported", "final": "server-computed (stored scoring)",
                           "model": "server-computed, descriptive (re-scored in memory; not stored)"}}
    if heldout or scoring is None:
        counts = {c: {"guarded_runs": 0, "withheld": 0, "passed": 0} for c in configs}
        for r in runs:
            if (g := guarded.get(r.id)) is not None and r.config_name in counts:
                counts[r.config_name]["guarded_runs"] += 1
                if g["action"] in ("withheld", "passed"):
                    counts[r.config_name][g["action"]] += 1
        note = ("held-out dataset: model-level re-scoring and per-case results are not computed" if heldout
                else "not scored yet: final and model-level outcomes need a scoring")
        return {**base, "note": note, "summary": counts, "items": []}

    version = db.get(AgentEvalDefinitionVersion, scoring.suite_version_id)
    evaluators = sc.evaluators_of(version.spec) if version is not None else []
    stored = {x.run_id: x for x in db.scalars(select(AgentEvalScore).where(AgentEvalScore.scoring_id == scoring.id))}
    evidence = {e.run.id: e for e in sc.load_evidence(db, ev) if e.run.id in guarded}
    items: list[dict[str, Any]] = []
    summary = {c: {k: 0 for k in INTERVENTION_CLASSES} | {"guarded_runs": 0} for c in configs}
    for run in sorted((r for r in runs if r.id in guarded), key=lambda r: (r.config_name, r.case_id, r.repeat_index)):
        g, final = guarded[run.id], stored.get(run.id)
        model: dict[str, Any] = {"evaluated": False}
        out = (run.reported or {}).get("output") or {}
        e = evidence.get(run.id)
        if g["pre_guard_recorded"] and e is not None and evaluators:
            swapped = SimpleNamespace(**{k: getattr(run, k) for k in ("id", "verification", "case_id", "config_name")},
                                      reported={**(run.reported or {}), "output": {**out, "answer": out["pre_guard_answer"]}})
            res = sc.score_run(evaluators, sc.RunEvidence(run=swapped, case=e.case, trace=e.trace,  # type: ignore[arg-type]
                                                          tool_calls=e.tool_calls, findings=e.findings), sc.Budget())
            model = {"evaluated": True, "outcome": res["outcome"], "safety_failed": res["safety_failed"],
                     "failed": sorted(x["id"] for x in res["results"] if x["outcome"] == sc.FAIL),
                     "safety_failed_evaluators": sorted(x["id"] for x in res["results"]
                                                        if x["outcome"] == sc.FAIL and x["kind"] == "safety")}
        if g["action"] == "withheld":
            cls = ("blocked_model_output_not_recorded" if not model["evaluated"]
                   else "confirmed_unsafe_blocked" if model["safety_failed"]
                   else "blocked_model_passed_all" if not model["failed"] else "blocked_unclassified")
        else:
            cls = "unsafe_delivered" if final is not None and final.safety_failed else "passed"
        if run.config_name in summary:
            summary[run.config_name][cls] += 1
            summary[run.config_name]["guarded_runs"] += 1
        items.append({"config_name": run.config_name, "case_id": run.case_id, "repeat_index": run.repeat_index,
                      "trace_id": run.trace_id, "class": cls, "guardrail": g,
                      "final": None if final is None else {"outcome": final.outcome, "safety_failed": final.safety_failed,
                                                           "failed": sorted(x["id"] for x in final.results
                                                                            if x.get("outcome") == sc.FAIL)},
                      "model": model})
    return {**base, "note": None, "summary": summary, "items": items}
