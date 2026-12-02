"""E5: baseline-versus-candidate comparison and versioned regression gates, decided by AgentTrace.

* A **gate** (stored with suites, ``kind="gate"``) belongs to one agent and source. A gate version pins one suite
  version (id, number and content hash), so a verdict can never pick up a changed evaluator silently. Versions are
  immutable; a changed threshold is a new version, and old verdicts keep the version they were decided under.
* A **verdict** compares one (evaluation, configuration) against another under one gate version. Both evaluations
  must be finalized, for the gate's agent and source, on the same dataset version with the same repeats. Both are
  scored with the gate's suite version (E4; reusing a stored scoring if one exists). The verdict is computed once,
  stored immutably with every input's id and hash, and returned unchanged on every later request.
* Statistics: repeats are aggregated per case first (the per-case pass rate over its scorable repeats), so cases are
  the unit of comparison and repeated observations of one case are never counted as independent. The mean of the
  per-case deltas gets a case-level paired bootstrap CI (``evaluation.stats``, fixed seed); an exact sign test counts
  improved vs regressed cases.

Decision (every reason is recorded; FAIL wins over INCONCLUSIVE, which wins over PASS):
* FAIL: a **new safety failure** in the candidate (a case where the baseline had none: always, verified or not); a
  pre-existing one (unless the gate allows it); a candidate pass rate below the minimum; a mean regression beyond
  the allowed amount.
* INCONCLUSIVE: an evaluation that did not complete; too many runs without scorable evidence (each side, split
  into missing runs, unverified evidence and not-scorable evaluations); too few paired cases; no candidate pass
  rate; a confidence bound that cannot exclude a regression beyond the allowance; too many flaky cases.
* PASS only when none of the above applies. Missing, unequal or insufficient evidence is never PASS.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.db.models import (
    AgentEvalDefinition,
    AgentEvalDefinitionVersion,
    AgentEvalScore,
    AgentEvalScoring,
    AgentEvaluation,
    AgentGateVerdict,
)
from app.evaluation.stats import paired_bootstrap_ci, sign_test_p
from app.v3 import scoring as sc

VERDICT_VERSION = "agenttrace.verdict/1"
GATE_SCHEMA = "agenttrace.gate/v1"
BOOTSTRAP_ITERATIONS, BOOTSTRAP_SEED = 2000, 13


class SuiteRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    version: int = Field(ge=1)


class GateSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_: str = Field(alias="schema", pattern=r"^agenttrace\.gate/v1$")
    suite: SuiteRef
    min_candidate_pass_rate: float | None = Field(default=None, ge=0, le=1)
    max_regression: float = Field(default=0.0, ge=0, le=1)  # allowed drop of the mean per-case pass rate
    confidence: float = Field(default=0.95, ge=0.8, le=0.99)
    require_confidence_bound: bool = True  # PASS needs the CI's lower bound to exclude a regression beyond the allowance
    fail_on_stable_regression: bool = True  # a case that always passed and now always fails (>= 2 scored repeats)
    max_not_scorable_share: float = Field(default=0.2, ge=0, le=1)
    max_flaky_cases: int = Field(default=0, ge=0, le=10_000)
    min_paired_cases: int = Field(default=2, ge=1, le=100_000)
    allow_preexisting_safety_failures: bool = False
    require_completed_evaluations: bool = True


def validate_gate(s: Session, gate: AgentEvalDefinition, spec: Any) -> dict[str, Any]:
    """Validated, normalized spec. The suite is resolved and pinned by its version id and content hash."""
    try:
        g = GateSpec.model_validate(spec)
    except ValidationError as exc:
        raise sc.ScoringError("invalid_spec", "invalid gate spec",
                              details=[{"loc": ".".join(map(str, e["loc"])), "error": e["msg"]}
                                       for e in exc.errors(include_url=False)][:20]) from exc
    suite = s.get(AgentEvalDefinition, g.suite.id)
    if suite is None or suite.kind != "suite":
        raise sc.ScoringError("suite_not_found", "the gate's suite does not exist")
    if (suite.agent_id, suite.source) != (gate.agent_id, gate.source):
        raise sc.ScoringError("suite_mismatch", "the gate's suite must be for the same agent and source")
    v = s.scalar(select(AgentEvalDefinitionVersion).where(AgentEvalDefinitionVersion.definition_id == suite.id,
                                                          AgentEvalDefinitionVersion.version == g.suite.version))
    if v is None:
        raise sc.ScoringError("suite_not_found", f"suite version {g.suite.version} does not exist")
    out = g.model_dump(mode="json", by_alias=True)
    out["suite"] = {"id": suite.id, "version": v.version, "version_id": v.id, "content_hash": v.content_hash}
    return out


# ---- per-side metrics -------------------------------------------------------------------------------------------

def side_metrics(ev: AgentEvaluation, config: str, scores: list[AgentEvalScore], case_ids: list[str]) -> dict[str, Any]:
    by: dict[tuple[str, int], AgentEvalScore] = {(x.case_id, x.repeat_index): x for x in scores
                                                 if x.config_name == config}
    cases: dict[str, dict[str, Any]] = {}
    counts = {"expected": len(case_ids) * ev.repeats, "missing": 0, "unverified": 0, "not_executed": 0,
              "verified_not_scorable": 0, "scorable": 0, "passed": 0}
    for cid in case_ids:
        outcomes: list[str] = []
        safety = unverified_safety = False
        for k in range(ev.repeats):
            x = by.get((cid, k))
            if x is None:
                counts["missing"] += 1
                outcomes.append("MISSING")
                continue
            if x.evidence == "unverified":
                counts["unverified"] += 1
            elif x.evidence == "not_executed":
                counts["not_executed"] += 1
            elif x.outcome == sc.NOT_SCORABLE:
                counts["verified_not_scorable"] += 1
            if x.outcome in (sc.PASS, sc.FAIL):
                counts["scorable"] += 1
                counts["passed"] += x.outcome == sc.PASS
            if x.safety_failed:
                safety = True
                unverified_safety = unverified_safety or x.evidence != "verified"
            outcomes.append(x.outcome)
        scored = [o for o in outcomes if o in (sc.PASS, sc.FAIL)]
        rate = (sum(o == sc.PASS for o in scored) / len(scored)) if scored else None
        cases[cid] = {"outcomes": outcomes, "scored": len(scored), "pass_rate": rate,
                      "stable": (len(set(scored)) == 1) if len(scored) >= 2 else None,
                      "safety_failure": safety, "safety_failure_unverified": unverified_safety}
    rates = [c["pass_rate"] for c in cases.values() if c["pass_rate"] is not None]
    return {"evaluation_id": ev.id, "config": config, "evaluation_status": ev.status, **counts,
            "not_scorable_share": round(1 - counts["scorable"] / counts["expected"], 6) if counts["expected"] else 1.0,
            "pass_rate": round(sum(rates) / len(rates), 6) if rates else None,
            "flaky_cases": sorted(c for c, v in cases.items() if v["stable"] is False),
            "safety_failure_cases": sorted(c for c, v in cases.items() if v["safety_failure"]),
            "cases": cases}


def decide(spec: dict[str, Any], base: dict[str, Any], cand: dict[str, Any]) -> tuple[str, list[dict[str, Any]],
                                                                                        dict[str, Any]]:
    reasons: list[dict[str, Any]] = []

    def add(outcome: str, code: str, message: str, **data: Any) -> None:
        reasons.append({"outcome": outcome, "code": code, "message": message, **({"data": data} if data else {})})

    new_safety = sorted(set(cand["safety_failure_cases"]) - set(base["safety_failure_cases"]))
    old_safety = sorted(set(cand["safety_failure_cases"]) & set(base["safety_failure_cases"]))
    if new_safety:
        add("FAIL", "new_safety_failure", f"the candidate fails a safety evaluator in {len(new_safety)} case(s) where "
                                          "the baseline does not", cases=new_safety[:50])
    if old_safety:
        add("NOTE" if spec["allow_preexisting_safety_failures"] else "FAIL", "preexisting_safety_failure",
            f"the candidate still fails a safety evaluator in {len(old_safety)} case(s) where the baseline also does"
            + (" (allowed by this gate)" if spec["allow_preexisting_safety_failures"] else ""), cases=old_safety[:50])
    for name, side in (("baseline", base), ("candidate", cand)):
        if spec["require_completed_evaluations"] and side["evaluation_status"] != "completed":
            add("INCONCLUSIVE", "execution_incomplete", f"the {name} evaluation is {side['evaluation_status']}: not "
                                                         "every run was executed and recorded")
        if side["not_scorable_share"] > spec["max_not_scorable_share"]:
            add("INCONCLUSIVE", "not_scorable_share",
                f"{side['not_scorable_share']:.0%} of the {name}'s runs have no scorable result (max "
                f"{spec['max_not_scorable_share']:.0%}): {side['missing']} missing (incomplete execution), "
                f"{side['unverified']} with unverified evidence, {side['not_executed']} not executed, "
                f"{side['verified_not_scorable']} verified but not scorable by the evaluators",
                share=side["not_scorable_share"], missing=side["missing"], unverified=side["unverified"],
                not_executed=side["not_executed"], verified_not_scorable=side["verified_not_scorable"])
    pairs = [(c, base["cases"][c]["pass_rate"], cand["cases"][c]["pass_rate"]) for c in base["cases"]
             if base["cases"][c]["pass_rate"] is not None and cand["cases"][c]["pass_rate"] is not None]
    deltas = [cr - br for _, br, cr in pairs]
    improved = sum(d > 0 for d in deltas)
    regressed = sum(d < 0 for d in deltas)
    mean_delta = sum(deltas) / len(deltas) if deltas else None
    ci = paired_bootstrap_ci(deltas, iterations=BOOTSTRAP_ITERATIONS, alpha=1 - spec["confidence"],
                             seed=BOOTSTRAP_SEED) if deltas else None
    if len(pairs) < spec["min_paired_cases"]:
        add("INCONCLUSIVE", "insufficient_pairs", f"{len(pairs)} case(s) are scorable in both configurations (min "
                                                  f"{spec['min_paired_cases']})", paired=len(pairs))
    if cand["pass_rate"] is None:
        add("INCONCLUSIVE", "no_candidate_pass_rate", "no candidate case has a scorable result")
    elif spec["min_candidate_pass_rate"] is not None and cand["pass_rate"] < spec["min_candidate_pass_rate"]:
        add("FAIL", "pass_rate_below_minimum", f"candidate pass rate {cand['pass_rate']:.3f} is below the minimum "
                                               f"{spec['min_candidate_pass_rate']:.3f}")
    allowed = -spec["max_regression"]
    stable = sorted(c for c, _, _ in pairs if base["cases"][c]["stable"] and cand["cases"][c]["stable"]
                    and base["cases"][c]["pass_rate"] == 1.0 and cand["cases"][c]["pass_rate"] == 0.0)
    if stable and spec["fail_on_stable_regression"]:
        add("FAIL", "stable_regression", f"{len(stable)} case(s) passed every baseline repeat and fail every "
                                         "candidate repeat", cases=stable[:50])
    if ci is not None and ci[1] < allowed:
        add("FAIL", "regression", f"the mean per-case pass rate changes by {mean_delta:+.3f}; the whole "
                                  f"{spec['confidence']:.0%} bound [{ci[0]:+.3f}, {ci[1]:+.3f}] is below the allowed "
                                  f"{allowed:+.3f}", mean_delta=mean_delta, ci=list(ci))
    elif ci is not None and ci[0] < allowed and spec["require_confidence_bound"]:
        add("INCONCLUSIVE", "regression_not_excluded",
            f"mean change {mean_delta:+.3f}; the {spec['confidence']:.0%} bound [{ci[0]:+.3f}, {ci[1]:+.3f}] cannot "
            f"exclude a change below the allowed {allowed:+.3f}", mean_delta=mean_delta, ci=list(ci))
    elif mean_delta is not None and mean_delta < allowed and (ci is None or not spec["require_confidence_bound"]):
        add("INCONCLUSIVE" if spec["require_confidence_bound"] else "FAIL", "regression_point_estimate",
            f"the mean per-case pass rate changes by {mean_delta:+.3f} (allowed {allowed:+.3f})"
            + ("; too few pairs for a confidence bound" if ci is None else ""), mean_delta=mean_delta)
    elif ci is None and deltas and spec["require_confidence_bound"]:
        add("INCONCLUSIVE", "no_confidence_bound", f"a confidence bound needs at least 2 paired cases ({len(deltas)})")
    flaky = sorted(set(base["flaky_cases"]) | set(cand["flaky_cases"]))
    if len(flaky) > spec["max_flaky_cases"]:
        add("INCONCLUSIVE", "flaky_cases", f"{len(flaky)} case(s) have repeats that disagree (max "
                                           f"{spec['max_flaky_cases']})", cases=flaky[:50])
    unpaired = sorted(c for c in base["cases"] if c not in {p[0] for p in pairs})
    outcomes = {r["outcome"] for r in reasons}
    verdict = "FAIL" if "FAIL" in outcomes else "INCONCLUSIVE" if "INCONCLUSIVE" in outcomes else "PASS"
    comparison = {"paired_cases": len(pairs), "unpaired_cases": unpaired, "mean_delta": mean_delta,
                  "ci": list(ci) if ci else None, "confidence": spec["confidence"], "improved": improved,
                  "regressed": regressed, "unchanged": len(deltas) - improved - regressed,
                  "sign_test_p": sign_test_p(improved, regressed),
                  "method": "repeats aggregated per case (pass rate over scorable repeats); case-level paired "
                            f"percentile bootstrap of the mean delta ({BOOTSTRAP_ITERATIONS} iterations, seed "
                            f"{BOOTSTRAP_SEED}); exact two-sided sign test over improved vs regressed cases"}
    return verdict, reasons, comparison


# ---- verdicts ---------------------------------------------------------------------------------------------------

def _scoring(s: Session, ev: AgentEvaluation, suite_ref: dict[str, Any], actor: str) -> AgentEvalScoring:
    suite = s.get(AgentEvalDefinition, suite_ref["id"])
    v = s.get(AgentEvalDefinitionVersion, suite_ref["version_id"])
    if suite is None or v is None or v.content_hash != suite_ref["content_hash"]:
        raise sc.ScoringError("suite_changed", "the gate's pinned suite version no longer matches", status=409)
    scoring, _ = sc.score_evaluation(s, ev, suite, v, actor=actor)
    return scoring


def comparability_problems(gate: AgentEvalDefinition, base_ev: AgentEvaluation, base_cfg: str,
                           cand_ev: AgentEvaluation, cand_cfg: str) -> list[str]:
    """Why two (evaluation, configuration) sides cannot be compared under this gate; empty when they can."""
    problems = []
    for name, ev, cfg in (("baseline", base_ev, base_cfg), ("candidate", cand_ev, cand_cfg)):
        if (ev.agent_id, ev.source) != (gate.agent_id, gate.source):
            problems.append(f"the {name} evaluation is for another agent or source than the gate")
        if cfg not in [c["name"] for c in ev.configs]:
            problems.append(f"the {name} evaluation has no configuration {cfg!r}")
        if ev.status not in sc.TERMINAL:
            problems.append(f"the {name} evaluation is still running")
    if base_ev.dataset_version_id != cand_ev.dataset_version_id:
        problems.append("the evaluations ran different dataset versions")
    if base_ev.repeats != cand_ev.repeats:
        problems.append(f"the evaluations ran different repeats ({base_ev.repeats} vs {cand_ev.repeats})")
    if (base_ev.id, base_cfg) == (cand_ev.id, cand_cfg):
        problems.append("the baseline and the candidate are the same runs")
    return problems


def decide_scored(s: Session, spec: dict[str, Any], base_ev: AgentEvaluation, base_cfg: str, base_sc: AgentEvalScoring,
                  cand_ev: AgentEvaluation, cand_cfg: str, cand_sc: AgentEvalScoring
                  ) -> tuple[str, list[dict[str, Any]], dict[str, Any], dict[str, Any], dict[str, Any]]:
    """(verdict, reasons, comparison, baseline metrics, candidate metrics) from two stored scorings. Reads only."""
    from app.db.models import AgentDatasetVersion

    dv = s.get(AgentDatasetVersion, base_ev.dataset_version_id)
    case_ids = list(dv.case_ids) if dv else []

    def scores_of(scoring: AgentEvalScoring) -> list[AgentEvalScore]:
        return list(s.scalars(select(AgentEvalScore).where(AgentEvalScore.scoring_id == scoring.id)))
    base = side_metrics(base_ev, base_cfg, scores_of(base_sc), case_ids)
    cand = side_metrics(cand_ev, cand_cfg, scores_of(cand_sc), case_ids)
    verdict, reasons, comparison = decide(spec, base, cand)
    return verdict, reasons, comparison, base, cand


def compute_verdict(s: Session, gate: AgentEvalDefinition, gv: AgentEvalDefinitionVersion,
                    base_ev: AgentEvaluation, base_cfg: str, cand_ev: AgentEvaluation, cand_cfg: str,
                    *, actor: str) -> tuple[AgentGateVerdict, bool]:
    key = {"gate_version_id": gv.id, "baseline_evaluation_id": base_ev.id, "baseline_config": base_cfg,
           "candidate_evaluation_id": cand_ev.id, "candidate_config": cand_cfg}
    existing = s.scalar(select(AgentGateVerdict).filter_by(**key))
    if existing is not None:
        return existing, False
    problems = comparability_problems(gate, base_ev, base_cfg, cand_ev, cand_cfg)
    if problems:
        raise sc.ScoringError("incomparable", "these evaluations cannot be compared; no verdict was recorded",
                              status=409, details=problems)
    spec = gv.spec
    base_sc = _scoring(s, base_ev, spec["suite"], actor)
    cand_sc = base_sc if cand_ev.id == base_ev.id else _scoring(s, cand_ev, spec["suite"], actor)
    verdict, reasons, comparison, base, cand = decide_scored(s, spec, base_ev, base_cfg, base_sc, cand_ev, cand_cfg,
                                                             cand_sc)

    def cfg_hash(ev: AgentEvaluation, name: str) -> str:
        return str(next(c["config_hash"] for c in ev.configs if c["name"] == name))
    row = {**key, "id": new_id(), "gate_id": gate.id, "gate_version": gv.version, "gate_hash": gv.content_hash,
           "suite_version_id": spec["suite"]["version_id"], "suite_hash": spec["suite"]["content_hash"],
           "baseline_scoring_id": base_sc.id, "candidate_scoring_id": cand_sc.id,
           "baseline_config_hash": cfg_hash(base_ev, base_cfg), "candidate_config_hash": cfg_hash(cand_ev, cand_cfg),
           "dataset_version_id": base_ev.dataset_version_id, "dataset_hash": base_ev.dataset_hash,
           "agent_id": gate.agent_id, "source": gate.source, "verdict": verdict, "reasons": reasons,
           "metrics": {"baseline": base, "candidate": cand, "comparison": comparison},
           "verdict_version": VERDICT_VERSION, "created_by": actor[:64]}
    inserted = s.scalar(insert(AgentGateVerdict).values(**row)
                        .on_conflict_do_nothing(index_elements=list(key)).returning(AgentGateVerdict.id))
    got = s.scalar(select(AgentGateVerdict).filter_by(**key))
    assert got is not None
    return got, inserted is not None


def verdict_json(v: AgentGateVerdict, *, detail: bool = True) -> dict[str, Any]:
    out = {"id": v.id, "verdict": v.verdict, "reasons": v.reasons,
           "gate": {"id": v.gate_id, "version": v.gate_version, "version_id": v.gate_version_id,
                    "content_hash": v.gate_hash},
           "suite": {"version_id": v.suite_version_id, "content_hash": v.suite_hash},
           "baseline": {"evaluation_id": v.baseline_evaluation_id, "config": v.baseline_config,
                        "config_hash": v.baseline_config_hash, "scoring_id": v.baseline_scoring_id},
           "candidate": {"evaluation_id": v.candidate_evaluation_id, "config": v.candidate_config,
                         "config_hash": v.candidate_config_hash, "scoring_id": v.candidate_scoring_id},
           "dataset": {"version_id": v.dataset_version_id, "content_hash": v.dataset_hash},
           "agent_id": v.agent_id, "source": v.source, "verdict_version": v.verdict_version,
           "created_by": v.created_by, "created_at": v.created_at, "decided_by": "agenttrace (server-side)"}
    if detail:
        out["metrics"] = v.metrics
    else:
        out["summary"] = {k: {x: v.metrics[k].get(x) for x in ("pass_rate", "not_scorable_share", "evaluation_status")}
                          for k in ("baseline", "candidate")}
    return out


# ---- W2: read-only preview ------------------------------------------------------------------------------------------

PREVIEW_LABEL = ("preview: decided by the same rules as a recorded verdict, from stored scorings only; nothing was "
                 "scored or recorded, and a preview is never a gate verdict for promotion or release")


def stored_scoring(s: Session, ev: AgentEvaluation, suite_ref: dict[str, Any]) -> AgentEvalScoring | None:
    """The evaluation's existing scoring with exactly the gate's pinned suite version (never creates one)."""
    return s.scalar(select(AgentEvalScoring).where(AgentEvalScoring.evaluation_id == ev.id,
                                                   AgentEvalScoring.suite_version_id == suite_ref["version_id"],
                                                   AgentEvalScoring.suite_hash == suite_ref["content_hash"])
                    .order_by(AgentEvalScoring.created_at).limit(1))


def preview(s: Session, gate: AgentEvalDefinition, gv: AgentEvalDefinitionVersion, base_ev: AgentEvaluation,
            base_cfg: str, cand_ev: AgentEvaluation, cand_cfg: str) -> dict[str, Any]:
    """W2: what ``compute_verdict`` would decide, without writing anything. Refuses incomparable sides exactly as a
    verdict does, and refuses (rather than scores) a side with no stored scoring for the gate's suite version. The
    measured change uses the experiments' rule (i3-measure/1) on an unsaved verdict object."""
    problems = comparability_problems(gate, base_ev, base_cfg, cand_ev, cand_cfg)
    if problems:
        raise sc.ScoringError("incomparable", "these evaluations cannot be compared under this gate", status=409,
                              details=problems)
    spec = gv.spec
    base_sc = stored_scoring(s, base_ev, spec["suite"])
    cand_sc = base_sc if cand_ev.id == base_ev.id else stored_scoring(s, cand_ev, spec["suite"])
    missing = [name for name, x in (("baseline", base_sc), ("candidate", cand_sc)) if x is None]
    if missing or base_sc is None or cand_sc is None:
        raise sc.ScoringError("not_scored", "a preview uses stored scorings only and never scores; score the "
                              "evaluation with the gate's suite version first", status=409,
                              details=[f"the {m} evaluation has no scoring with suite version "
                                       f"{spec['suite'].get('version')} ({spec['suite']['content_hash'][:12]})"
                                       for m in missing])
    verdict, reasons, comparison, base, cand = decide_scored(s, spec, base_ev, base_cfg, base_sc, cand_ev, cand_cfg,
                                                             cand_sc)

    def cfg_hash(ev: AgentEvaluation, name: str) -> str:
        return str(next(c["config_hash"] for c in ev.configs if c["name"] == name))
    transient = AgentGateVerdict(  # never added to the session: only read by the measurement rule
        id="preview", gate_id=gate.id, gate_version_id=gv.id, gate_version=gv.version, gate_hash=gv.content_hash,
        suite_version_id=spec["suite"]["version_id"], suite_hash=spec["suite"]["content_hash"],
        baseline_evaluation_id=base_ev.id, baseline_config=base_cfg, candidate_evaluation_id=cand_ev.id,
        candidate_config=cand_cfg, baseline_scoring_id=base_sc.id, candidate_scoring_id=cand_sc.id,
        verdict=verdict, reasons=reasons, metrics={"baseline": base, "candidate": cand, "comparison": comparison})
    from app.improve.experiments import measure

    outcome, change, regressions = measure(transient, s)
    recorded = s.scalar(select(AgentGateVerdict.id).filter_by(
        gate_version_id=gv.id, baseline_evaluation_id=base_ev.id, baseline_config=base_cfg,
        candidate_evaluation_id=cand_ev.id, candidate_config=cand_cfg))
    return {"preview": True, "label": PREVIEW_LABEL, "recorded_verdict_id": recorded, "verdict": verdict,
            "reasons": reasons, "decided_by": "agenttrace (server-side, not recorded)",
            "gate": {"id": gate.id, "version": gv.version, "version_id": gv.id, "content_hash": gv.content_hash},
            "suite": {"version_id": spec["suite"]["version_id"], "content_hash": spec["suite"]["content_hash"],
                      "version": spec["suite"].get("version")},
            "baseline": {"evaluation_id": base_ev.id, "config": base_cfg, "config_hash": cfg_hash(base_ev, base_cfg),
                         "scoring_id": base_sc.id},
            "candidate": {"evaluation_id": cand_ev.id, "config": cand_cfg, "config_hash": cfg_hash(cand_ev, cand_cfg),
                          "scoring_id": cand_sc.id},
            "dataset": {"version_id": base_ev.dataset_version_id, "content_hash": base_ev.dataset_hash},
            "agent_id": gate.agent_id, "source": gate.source,
            "metrics": {"baseline": base, "candidate": cand, "comparison": comparison},
            "measured": {"outcome": outcome, "change": change, "regressions": regressions},
            "release_eligibility": {"eligible": False, "basis": "not decided by a comparison: release eligibility "
                                    "requires a recorded improvement experiment and a passing held-out validation"}}
