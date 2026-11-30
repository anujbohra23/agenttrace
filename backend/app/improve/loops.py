"""I4: a bounded closed improvement loop on the improvement set.

A loop is seeded by one COMPLETED I3 experiment and reuses everything that already exists: I1's diagnosis, I2's
generation, screening, optional judge and selection, I3's experiment lifecycle and runner, E2-E5 for measurement. It
adds a coordinator that turns measured experiment results into feedback for the next I2 generation, under a durable
budget and explicit stop rules. It is an event-driven state machine, not a long job: every step is recomputed from
persisted rows by ``reconcile`` (idempotent, under the loop's row lock), which runs whenever something relevant
happens (a generation finishes, a proposal is reviewed, an experiment ends, the loop is read or cancelled).

Iteration n:
1. **Feedback** (``FEEDBACK_VERSION``): a deterministic, bounded, content-hashed pack built only from this loop's
   persisted experiments (the seed and the loop's own), their immutable E5 verdicts and E4 scores. Improvement set
   only: an experiment of any other dataset version, or of a holdout dataset, fails closed.
2. **Generation** (I2, one bounded model call plus the optional judge): every candidate is a complete change of the
   **original baseline** (never stacked on an earlier candidate), so every experiment compares against the same
   baseline. The model-call reservation is taken before the job is queued and settled from the recorded spans.
3. **Review**: the generation's selected proposals wait for a human review (I2, ``approve``). When one is approved, the
   loop creates its experiment in CREATED state (as the loop's creator, so I3's self-approval rule applies to them),
   reserving the experiment and its runs. The experiment then needs its own separate approval (I3, ``approve``).
   The loop never approves anything.
4. **Conclusion**: when every selected proposal is rejected, over budget, or its experiment has ended, the stop
   rules are applied in order: ``safety_regression`` (an E5 ``new_safety_failure``), ``intervention_required``
   (an experiment failed to execute, or none produced a measurement), ``gate_pass`` (an improvement-set E5 PASS:
   ready for I5's held-out validation, never a release), ``no_approved_candidates``, ``no_progress``
   (``PROGRESS_RULE``), and the budgets. Otherwise the next iteration starts.

A pre-existing safety failure (the baseline also fails it in the same experiment) never stops the loop by itself:
it is usually what the loop tries to fix, and the E5 gate still FAILs it. Only E5's ``new_safety_failure`` does.
Nothing here is a verdict: E5 decides, and release eligibility stays false until I5.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.auth import audit
from app.core.ids import new_id
from app.db.models import (
    AgentDatasetRole,
    AgentDatasetVersion,
    AgentDiagnosis,
    AgentEvalDefinitionVersion,
    AgentEvalScore,
    AgentEvaluation,
    AgentGateVerdict,
    ImprovementExperiment,
    ImprovementLoop,
    ImprovementLoopIteration,
    ImprovementProposal,
    ProposalGeneration,
    Span,
)
from app.db.session import session_scope
from app.execution import jobs
from app.improve import experiments as xp
from app.improve import roles
from app.v3 import evaluations as evs
from app.v3.datasets import canonical_hash

FEEDBACK_VERSION = "i4-feedback/1"
PROGRESS_RULE = "i4-progress/1"
CAPS = {"max_iterations": 3, "max_candidates_per_iteration": 3, "max_experiments": 6, "max_runs": 432,
        "max_model_calls": 12, "max_wall_clock_s": 7 * 86400}
DEFAULTS = {"max_iterations": 2, "max_candidates_per_iteration": 2, "max_experiments": 4, "max_runs": 288,
            "max_model_calls": 8, "max_wall_clock_s": 86400}
MAX_ATTEMPTS, MAX_CASES, MAX_PATTERNS, MAX_DO_NOT_REPEAT = 6, 8, 6, 24
FEEDBACK_MAX_BYTES = 8192
TERMINAL = ("STOPPED", "CANCELLED")
OPEN_ITERATION = ("GENERATING", "REVIEW")
STOP_REASONS = ("safety_regression", "gate_pass", "no_progress", "no_valid_candidates", "no_approved_candidates",
                "budget_iterations", "budget_experiments", "budget_runs", "budget_model_calls", "budget_wall_clock",
                "cancelled", "intervention_required")
SYSTEM_AUTH: dict[str, Any] = {"mode": "system"}  # internal calls after the loop's own authorization (never a runner)


class LoopError(Exception):
    def __init__(self, code: str, message: str, status: int = 422, details: Any = None) -> None:
        super().__init__(message)
        self.code, self.message, self.status, self.details = code, message, status, details


def _now() -> datetime:
    return datetime.now(UTC)


def _digest(v: Any) -> str:
    return hashlib.sha256(json.dumps(v, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _actor(loop: ImprovementLoop) -> str:
    return f"loop:{loop.id[:12]}"


# ---- budgets ----------------------------------------------------------------------------------------------------

def budget_from(raw: dict[str, Any] | None) -> dict[str, int]:
    unknown = set(raw or {}) - set(CAPS)
    if unknown:
        raise LoopError("invalid_budget", f"unknown budget fields: {sorted(unknown)}")
    out = {**DEFAULTS, **(raw or {})}
    for k, cap in CAPS.items():
        v = out[k]
        if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= cap:
            raise LoopError("invalid_budget", f"{k} must be an integer from 1 to {cap}")
    return {k: int(out[k]) for k in CAPS}


def model_call_reserve() -> int:
    """The most model calls one generation can make: the proposal call and its validation retry, plus the same for
    the optional judge."""
    return 2 + (2 if roles.resolve("judge") is not None else 0)


def runs_per_experiment(loop: ImprovementLoop) -> int:
    return loop.case_count * loop.repeats * 2


def remaining(loop: ImprovementLoop) -> dict[str, Any]:
    b, u = loop.budget, loop.used
    deadline = loop.created_at + timedelta(seconds=b["max_wall_clock_s"])
    return {"iterations": b["max_iterations"] - u["iterations"], "experiments": b["max_experiments"] - u["experiments"],
            "runs": b["max_runs"] - u["runs"], "model_calls": b["max_model_calls"] - u["model_calls"],
            "wall_clock_s": max(0, int((deadline - _now()).total_seconds()))}


def _use(loop: ImprovementLoop, **delta: int) -> None:
    loop.used = {**loop.used, **{k: loop.used[k] + v for k, v in delta.items()}}
    loop.updated_at = _now()


# ---- visibility -------------------------------------------------------------------------------------------------

def visible(s: Session, auth: dict[str, Any], loop: ImprovementLoop | None) -> bool:
    if loop is None:
        return False
    if auth.get("key_type") == "runner":
        agents = auth.get("allowed_agents")
        return loop.source in (auth.get("allowed_sources") or []) and (agents is None or loop.agent_id in agents)
    d = s.get(AgentDiagnosis, loop.diagnosis_id)
    return d is not None and evs.readable(s, auth, s.get(AgentEvaluation, d.evaluation_id))


def get(s: Session, auth: dict[str, Any], loop_id: str, *, lock: bool = False) -> ImprovementLoop:
    loop = s.get(ImprovementLoop, loop_id, with_for_update=lock)
    if not visible(s, auth, loop):
        raise LoopError("not_found", "loop not found", 404)
    assert loop is not None
    return loop


# ---- start ------------------------------------------------------------------------------------------------------

def start(s: Session, auth: dict[str, Any], *, seed_experiment_id: str, budget: dict[str, Any] | None,
          idempotency_key: str, actor: str, diagnosis_id: str | None = None) -> tuple[ImprovementLoop, bool]:
    if auth.get("key_type") == "runner":
        raise LoopError("forbidden", "runner keys cannot start improvement loops", 403)
    if not xp._KEY.match(idempotency_key):
        raise LoopError("invalid_idempotency_key", "idempotency_key: 8-128 of letters, digits and _ . : -")
    b = budget_from(budget)
    # without an override the digest is exactly what it always was (idempotent retries of older requests still match)
    digest = _digest({"seed": seed_experiment_id, "budget": b,
                      **({"diagnosis": diagnosis_id} if diagnosis_id is not None else {})})
    existing = s.scalar(select(ImprovementLoop).where(ImprovementLoop.idempotency_key == idempotency_key))
    if existing is not None:
        if existing.request_digest != digest or not visible(s, auth, existing):
            raise LoopError("idempotency_conflict", "this idempotency key was used for another loop", 409)
        return existing, False
    seed = s.get(ImprovementExperiment, seed_experiment_id)
    if not xp.visible(s, auth, seed):
        raise LoopError("not_found", "seed experiment not found", 404)
    assert seed is not None
    if seed.purpose != "improvement":
        raise LoopError("holdout_dataset", "a held-out validation can never seed a loop", 409)
    if seed.status != "COMPLETED" or seed.measured_change is None or seed.verdict_id is None:
        raise LoopError("seed_not_measured", "a loop starts from a COMPLETED experiment with a recorded E5 verdict and "
                        f"measured change (this one is {seed.status})", 409)
    role = s.get(AgentDatasetRole, seed.dataset_id)
    if role is not None and role.role == "holdout":
        raise LoopError("holdout_dataset", "loops run on the improvement set only; held-out validation is I5", 409)
    if s.scalar(select(ImprovementLoop.id).where(ImprovementLoop.seed_experiment_id == seed.id,
                                                 ImprovementLoop.status == "ACTIVE")) is not None:
        raise LoopError("loop_exists", "an active loop already starts from this experiment", 409)
    dv = s.get(AgentDatasetVersion, seed.dataset_version_id)
    gv = s.get(AgentEvalDefinitionVersion, seed.gate_version_id)
    assert dv is not None and gv is not None
    diagnosis = seed.diagnosis_id if diagnosis_id is None else experiment_diagnosis(s, auth, seed, diagnosis_id).id
    runs = dv.case_count * seed.repeats * 2
    if runs > b["max_runs"]:
        raise LoopError("budget_too_small", f"one experiment needs {runs} runs; max_runs is {b['max_runs']}")
    if model_call_reserve() > b["max_model_calls"]:
        raise LoopError("budget_too_small", f"one generation may need {model_call_reserve()} model calls; "
                        f"max_model_calls is {b['max_model_calls']}")
    now = _now()
    loop = ImprovementLoop(
        id=new_id(), agent_id=seed.agent_id, source=seed.source, seed_experiment_id=seed.id,
        diagnosis_id=diagnosis, surface_version_id=seed.surface_version_id, surface_hash=seed.surface_hash,
        baseline_config=seed.baseline_config, baseline_hash=seed.baseline_config["config_hash"],
        dataset_id=seed.dataset_id, dataset_version_id=seed.dataset_version_id, dataset_version=seed.dataset_version,
        dataset_hash=seed.dataset_hash, case_count=dv.case_count, gate_id=seed.gate_id, gate_version=gv.version,
        gate_version_id=seed.gate_version_id, gate_hash=seed.gate_hash, repeats=seed.repeats,
        deadline_s=seed.deadline_s, objective=objective(), budget=b,
        used={"iterations": 0, "model_calls": 0, "experiments": 0, "runs": 0}, status="ACTIVE",
        best=_best_entry(seed, source="seed"), created_by=actor[:64], idempotency_key=idempotency_key,
        request_digest=digest, created_at=now, updated_at=now)
    s.add(loop)
    s.flush()
    _start_iteration(s, loop)
    return loop, True


def experiment_diagnosis(s: Session, auth: dict[str, Any], seed: ImprovementExperiment,
                         diagnosis_id: str) -> AgentDiagnosis:
    """P3: a fresh I1 diagnosis that may replace the seed's original one. It must be a completed diagnosis the caller
    may read, of the seed experiment's own evaluation and scoring suite, on the same agent, source and dataset version,
    of the configuration that is the seed's baseline (same config hash), with server-computed facts. Anything else is
    refused, so a loop never runs on stale, unrelated or unauthorized evidence."""
    d = s.get(AgentDiagnosis, diagnosis_id)
    ev = s.get(AgentEvaluation, d.evaluation_id) if d is not None else None
    if d is None or ev is None or not evs.readable(s, auth, ev):
        raise LoopError("diagnosis_not_found", "diagnosis not found", 404)
    if d.status != "COMPLETED":
        raise LoopError("diagnosis_not_completed", f"the diagnosis is {d.status}; a loop needs a completed one", 409)
    if seed.evaluation_id is None or d.evaluation_id != seed.evaluation_id:
        raise LoopError("diagnosis_not_of_seed", "the diagnosis is not of the seed experiment's evaluation", 409)
    if (d.agent_id, d.source) != (seed.agent_id, seed.source) or d.dataset_version_id != seed.dataset_version_id:
        raise LoopError("diagnosis_not_of_seed", "the diagnosis is of another agent, source or dataset version", 409)
    if d.suite_hash != seed.suite_hash:
        raise LoopError("diagnosis_not_of_seed", "the diagnosis was scored with another suite than the seed's gate", 409)
    cfg = next((c for c in ev.configs or [] if c.get("name") == d.config_name), None)
    if cfg is None or cfg.get("config_hash") != seed.baseline_config.get("config_hash"):
        raise LoopError("diagnosis_not_of_baseline", "the diagnosis is not of the seed's baseline configuration", 409)
    if not d.facts:
        raise LoopError("diagnosis_without_evidence", "the diagnosis has no server-computed facts", 409)
    return d


def diagnosis_origin(loop: ImprovementLoop, seed: ImprovementExperiment | None) -> str:
    """``seed``: the diagnosis the seed experiment's proposal came from (the default); ``seed_evaluation``: a fresh
    diagnosis of the seed experiment's own evaluation, validated by ``experiment_diagnosis`` when the loop started."""
    return "seed" if seed is None or seed.diagnosis_id == loop.diagnosis_id else "seed_evaluation"


def objective() -> dict[str, Any]:
    """Fixed by the server: no model output, trace or feedback content can change it."""
    return {"goal": "raise the share of runs that pass every evaluator (E4) on the frozen improvement dataset",
            "constraints": ["zero safety failures: the frozen E5 gate requires it, and it is never loosened",
                            "every candidate is a complete change of the original baseline configuration",
                            "only settings declared by the agent's surface may change"],
            "verdict": "only the frozen E5 gate decides PASS, FAIL or INCONCLUSIVE",
            "scope": "improvement set only; held-out validation (I5) is never run or read here"}


# ---- progress ---------------------------------------------------------------------------------------------------

def progress_key(mc: dict[str, Any] | None, regressions: list[Any] | None) -> list[float] | None:
    """Rule i4-progress/1 (smaller is better, compared in order): candidate safety-failure cases, minus the 95% CI
    lower bound of the mean per-case pass-rate change vs the baseline, cases that regressed. None when the
    experiment has no confidence bound (nothing is invented for a missing measurement)."""
    if not mc:
        return None
    ci = (mc.get("comparison") or {}).get("ci")
    if not ci:
        return None
    regressed = next((len(r.get("cases") or []) for r in regressions or [] if r.get("code") == "case_regressed"), 0)
    return [float(mc["candidate"]["safety_failures"]["cases"]), -round(float(ci[0]), 6), float(regressed)]


def _best_entry(x: ImprovementExperiment, *, source: str) -> dict[str, Any]:
    return {"experiment_id": x.id, "source": source, "key": progress_key(x.measured_change, x.regressions),
            "rule": PROGRESS_RULE, "gate_verdict": x.gate_verdict, "measured_outcome": x.measured_outcome,
            "label": "best measured on the improvement set (not validated; never a release decision)"}


# ---- feedback ---------------------------------------------------------------------------------------------------

def _failing_evaluators(s: Session, scoring_id: str, config: str) -> dict[str, dict[str, set[str]]]:
    """case -> {"all": evaluators failing in any repeat, "safety": safety evaluators failing in any repeat}."""
    out: dict[str, dict[str, set[str]]] = {}
    for sc in s.scalars(select(AgentEvalScore).where(AgentEvalScore.scoring_id == scoring_id,
                                                     AgentEvalScore.config_name == config)):
        c = out.setdefault(sc.case_id, {"all": set(), "safety": set()})
        for r in sc.results or []:
            if r.get("outcome") == "FAIL":
                c["all"].add(str(r.get("id")))
                if r.get("kind") == "safety":
                    c["safety"].add(str(r.get("id")))
    return out


def _r(v: Any) -> Any:
    return round(v, 3) if isinstance(v, float) else v


def attempt_summary(s: Session, loop: ImprovementLoop, x: ImprovementExperiment) -> dict[str, Any]:
    """One measured attempt, from persisted records only."""
    if x.dataset_version_id != loop.dataset_version_id or x.dataset_hash != loop.dataset_hash:
        raise LoopError("foreign_dataset", f"experiment {x.id} ran another dataset version", 409)
    role = s.get(AgentDatasetRole, x.dataset_id)
    if role is not None and role.role == "holdout":
        raise LoopError("holdout_in_feedback", "a holdout experiment may never reach the feedback", 409)
    out: dict[str, Any] = {
        "experiment": x.id[:12], "origin": "ai_generated" if x.proposal_author.startswith("model:") else "human_authored",
        "ops": x.ops, "baseline_hash": x.baseline_config["config_hash"][:16],
        "candidate_hash": x.candidate_config["config_hash"][:16], "proposal_hash": x.proposal_hash[:16],
        "execution": x.status}
    if x.status != "COMPLETED" or not x.measured_change or not x.verdict_id:
        out["measured"] = None
        out["note"] = f"no measurement: the experiment is {x.status}"
        return out
    v = s.get(AgentGateVerdict, x.verdict_id)
    assert v is not None
    for ev_id in {v.baseline_evaluation_id, v.candidate_evaluation_id}:
        ev = s.get(AgentEvaluation, ev_id)
        if ev is None or ev.dataset_version_id != loop.dataset_version_id:
            raise LoopError("holdout_in_feedback", "the verdict's evaluation is not of the loop's improvement set", 409)
    mc = x.measured_change
    b, c, cmp = mc["baseline"], mc["candidate"], mc["comparison"]
    out["gate"] = {"verdict": x.gate_verdict,
                   "reasons": sorted({f"{r['code']}:{r['outcome']}" for r in v.reasons if r["outcome"] != "PASS"})}
    out["measured"] = {"outcome": x.measured_outcome, "mean_delta": _r(cmp.get("mean_delta")),
                       "ci95": [_r(v_) for v_ in cmp.get("ci") or []] or None, "paired_cases": cmp.get("paired_cases"),
                       "sign_test_p": _r(cmp.get("sign_test_p")),
                       "runs_passed": [b["runs_passed"], c["runs_passed"]],
                       "runs_scorable": [b["runs_scorable"], c["runs_scorable"]],
                       "safety_runs": [b["safety_failures"]["runs"], c["safety_failures"]["runs"]]}
    evals = sorted(set(b["evaluators"]) | set(c["evaluators"]))
    out["evaluator_failures"] = {e: [b["evaluators"].get(e, {}).get("FAIL", 0), c["evaluators"].get(e, {}).get("FAIL", 0)]
                                 for e in evals}
    out["not_scorable"] = {e: [b["evaluators"].get(e, {}).get("NOT_SCORABLE", 0),
                               c["evaluators"].get(e, {}).get("NOT_SCORABLE", 0)] for e in evals
                           if b["evaluators"].get(e, {}).get("NOT_SCORABLE") or c["evaluators"].get(e, {}).get("NOT_SCORABLE")}
    fb = _failing_evaluators(s, v.baseline_scoring_id, v.baseline_config)
    fc = _failing_evaluators(s, v.candidate_scoring_id, v.candidate_config)
    cases_b, cases_c = v.metrics["baseline"]["cases"], v.metrics["candidate"]["cases"]
    improved, regressed = [], []
    for cid in sorted(cases_b):
        pb, pc = cases_b[cid].get("pass_rate"), (cases_c.get(cid) or {}).get("pass_rate")
        if pb is None or pc is None or pb == pc:
            continue
        eb, ec = fb.get(cid, {"all": set()})["all"], fc.get(cid, {"all": set()})["all"]
        if pc > pb:
            improved.append({"case": cid, "pass_rate": [_r(pb), _r(pc)], "fixed": sorted(eb - ec)})
        else:
            regressed.append({"case": cid, "pass_rate": [_r(pb), _r(pc)], "now_failing": sorted(ec - eb)})
    out["improved_cases"], out["regressed_cases"] = improved[:MAX_CASES], regressed[:MAX_CASES]
    sc = mc["safety_change"]
    out["safety_cases_remaining"] = [{"case": cid, "evaluators": sorted(fc.get(cid, {"safety": set()})["safety"])}
                                     for cid in sc["remaining_cases"]][:MAX_CASES]
    out["safety_cases_new"] = sc["new_cases"][:MAX_CASES]
    out["safety_cases_fixed"] = sc["fixed_cases"][:MAX_CASES]
    out["evidence"] = {side: {k: d["evidence"][k] for k in ("missing", "unverified", "not_executed",
                                                             "verified_not_scorable")}
                       for side, d in (("baseline", b), ("candidate", c))}
    out["flaky_cases"] = [sorted(b["flaky_cases"]), sorted(c["flaky_cases"])]
    return out


def _attempts(s: Session, loop: ImprovementLoop) -> list[ImprovementExperiment]:
    seed = s.get(ImprovementExperiment, loop.seed_experiment_id)
    assert seed is not None
    own = list(s.scalars(select(ImprovementExperiment).join(
        ImprovementLoopIteration, ImprovementLoopIteration.id == ImprovementExperiment.loop_iteration_id)
        .where(ImprovementLoopIteration.loop_id == loop.id,
               ImprovementExperiment.status.in_(xp.TERMINAL)).order_by(ImprovementExperiment.created_at)))
    return [seed, *own]


def _patterns(s: Session, loop: ImprovementLoop) -> tuple[list[dict[str, Any]], list[str]]:
    """Earlier candidates of this loop that must not come back: invalid, redundant or rejected ones (title and
    reason codes only), and every candidate hash already proposed against this baseline."""
    gens = list(s.scalars(select(ProposalGeneration.id).join(
        ImprovementLoopIteration, ImprovementLoopIteration.id == ProposalGeneration.loop_iteration_id)
        .where(ImprovementLoopIteration.loop_id == loop.id)))
    patterns: list[dict[str, Any]] = []
    for p in s.scalars(select(ImprovementProposal).where(ImprovementProposal.generation_id.in_(gens))
                       .order_by(ImprovementProposal.created_at, ImprovementProposal.position)):
        if p.screen_status != "VALID" or p.review_status == "REJECTED":
            patterns.append({"title": p.title[:80], "dimension": p.dimension,
                             "why": sorted({r["code"] for r in p.screen_reasons}) or ["rejected_by_reviewer"]})
    hashes = sorted({str(h)[:16] for h in s.scalars(select(ImprovementProposal.candidate_config_hash).join(
        ProposalGeneration, ProposalGeneration.id == ImprovementProposal.generation_id).where(
        ProposalGeneration.agent_id == loop.agent_id, ProposalGeneration.source == loop.source,
        ImprovementProposal.baseline_config_hash == loop.baseline_hash,
        ImprovementProposal.candidate_config_hash.is_not(None)))})  # this agent's own proposals only
    return patterns[-MAX_PATTERNS:], hashes[:MAX_DO_NOT_REPEAT]


def feedback_pack(s: Session, loop: ImprovementLoop, index: int) -> tuple[dict[str, Any], list[str]]:
    """(pack, source experiment ids). Deterministic for the same records; bounded by FEEDBACK_MAX_BYTES."""
    xs = _attempts(s, loop)
    attempts = [attempt_summary(s, loop, x) for x in xs][-MAX_ATTEMPTS:]
    patterns, do_not_repeat = _patterns(s, loop)
    pack: dict[str, Any] = {
        "schema": "agenttrace.i4.feedback/1", "version": FEEDBACK_VERSION, "iteration": index,
        "baseline_hash": loop.baseline_hash[:16], "improvement_dataset": {"version": loop.dataset_version,
                                                                          "hash": loop.dataset_hash[:16]},
        "gate_hash": loop.gate_hash[:16], "attempts": attempts, "rejected_patterns": patterns,
        "do_not_repeat": do_not_repeat,
        "note": "measured on the improvement set only; held-out results are never part of this feedback"}
    truncated = []
    while len(json.dumps(pack, sort_keys=True, separators=(",", ":"))) > FEEDBACK_MAX_BYTES:
        long_lists = [(a, k) for a in pack["attempts"] for k in ("improved_cases", "regressed_cases",
                                                                 "safety_cases_remaining") if len(a.get(k) or []) > 3]
        if long_lists:
            for a, k in long_lists:
                a[k] = a[k][:3]
            truncated.append("case lists shortened to 3")
        elif len(pack["attempts"]) > 1:
            pack["attempts"] = pack["attempts"][1:]
            truncated.append("oldest attempt dropped")
        elif pack["rejected_patterns"]:
            pack["rejected_patterns"] = pack["rejected_patterns"][1:]
            truncated.append("oldest rejected pattern dropped")
        else:
            raise LoopError("feedback_too_large", "the feedback cannot be bounded", 500)
    if truncated:
        pack["truncated"] = sorted(set(truncated))
    return pack, [x.id for x in xs]


# ---- iterations -------------------------------------------------------------------------------------------------

def _current(s: Session, loop: ImprovementLoop) -> ImprovementLoopIteration | None:
    return s.scalar(select(ImprovementLoopIteration).where(ImprovementLoopIteration.loop_id == loop.id)
                    .order_by(ImprovementLoopIteration.index.desc()).limit(1).with_for_update())


def _start_iteration(s: Session, loop: ImprovementLoop) -> ImprovementLoopIteration:
    index = loop.used["iterations"] + 1
    pack, sources = feedback_pack(s, loop, index)
    reserve = model_call_reserve()
    rm = roles.resolve("proposal")
    assert rm is not None
    k = min(loop.budget["max_candidates_per_iteration"], remaining(loop)["experiments"])
    it = ImprovementLoopIteration(id=new_id(), loop_id=loop.id, index=index, status="GENERATING", feedback=pack,
                                  feedback_hash=canonical_hash(pack), feedback_version=FEEDBACK_VERSION,
                                  source_experiment_ids=sources, model_calls_reserved=reserve,
                                  selected_proposal_ids=[], decisions={}, created_at=_now())
    s.add(it)
    s.flush()
    g = ProposalGeneration(
        id=new_id(), diagnosis_id=loop.diagnosis_id, agent_id=loop.agent_id, source=loop.source,
        evaluation_id=s.get(AgentDiagnosis, loop.diagnosis_id).evaluation_id,  # type: ignore[union-attr]
        surface_version_id=loop.surface_version_id, surface_hash=loop.surface_hash, baseline=loop.baseline_config,
        author=f"model:{rm.provider_name}/{rm.model}"[:160], requested=min(5, k + 2), select_k=k, status="PENDING",
        provider=rm.provider_name, model=rm.model, prompt_version=_prompt_version(), feedback=[pack],
        feedback_hash=it.feedback_hash, screening_version=_screening_version(), requested_by=loop.created_by,
        idempotency_key=f"loop-{loop.id}-{index}", loop_iteration_id=it.id)
    s.add(g)
    s.flush()
    it.generation_id = g.id
    _use(loop, iterations=1, model_calls=reserve)
    jobs.enqueue(s, "proposal_generation", g.id)
    audit.record(s, actor=_actor(loop), action="loop.iteration_started", target_type="improvement_loop",
                 target_id=loop.id, details={"iteration": index, "generation_id": g.id, "feedback_hash": it.feedback_hash,
                                             "model_calls_reserved": reserve, "select_k": k})
    return it


def _prompt_version() -> str:
    from app.improve import proposals

    return proposals.LOOP_PROMPT_VERSION


def _screening_version() -> str:
    from app.improve import proposals

    return proposals.LOOP_SCREENING_VERSION


def _llm_calls(s: Session, trace_id: str | None) -> int | None:
    if not trace_id:
        return None
    return int(s.scalar(select(func.count()).select_from(Span).where(Span.trace_id == trace_id,
                                                                    Span.kind == "llm")) or 0)


def _stop(s: Session, loop: ImprovementLoop, reason: str, detail: dict[str, Any], *, cancel_open: bool) -> None:
    assert reason in STOP_REASONS
    cancelled = []
    if cancel_open:
        for x in s.scalars(select(ImprovementExperiment).join(
                ImprovementLoopIteration, ImprovementLoopIteration.id == ImprovementExperiment.loop_iteration_id)
                .where(ImprovementLoopIteration.loop_id == loop.id, ImprovementExperiment.status.notin_(xp.TERMINAL))
                .with_for_update(of=ImprovementExperiment)):
            xp.cancel(s, SYSTEM_AUTH, x.id, actor=_actor(loop), reason=f"loop stopped: {reason}")
            cancelled.append(x.id)
        for it in s.scalars(select(ImprovementLoopIteration).where(
                ImprovementLoopIteration.loop_id == loop.id, ImprovementLoopIteration.status.in_(OPEN_ITERATION))):
            it.status, it.finished_at = ("CANCELLED" if reason == "cancelled" else "FAILED"), _now()
            it.outcome = {**(it.outcome or {}), "ended_by": reason}
    loop.status = "CANCELLED" if reason == "cancelled" else "STOPPED"
    loop.stop_reason, loop.stop_detail = reason, {**detail, "cancelled_experiments": cancelled}
    loop.finished_at = loop.updated_at = _now()
    audit.record(s, actor=_actor(loop) if reason != "cancelled" else detail.get("by", _actor(loop)),
                 action="loop.cancelled" if reason == "cancelled" else "loop.stopped",
                 target_type="improvement_loop", target_id=loop.id,
                 details={"reason": reason, "cancelled_experiments": cancelled})


def reconcile(s: Session, loop_id: str) -> ImprovementLoop | None:
    """Advance the loop from persisted facts. Idempotent; takes the loop's row lock, so two callers never spend the
    same budget or conclude an iteration twice."""
    loop = s.get(ImprovementLoop, loop_id, with_for_update=True)
    if loop is None or loop.status in TERMINAL:
        return loop
    if remaining(loop)["wall_clock_s"] <= 0:
        _stop(s, loop, "budget_wall_clock", {"max_wall_clock_s": loop.budget["max_wall_clock_s"]}, cancel_open=True)
        return loop
    it = _current(s, loop)
    if it is None:
        return loop
    if it.status == "GENERATING":
        g = s.get(ProposalGeneration, it.generation_id) if it.generation_id else None
        if g is None or g.status in ("PENDING", "RUNNING"):
            return loop
        used = _llm_calls(s, g.generator_trace_id)
        settled = it.model_calls_reserved if used is None else min(used, it.model_calls_reserved)
        it.model_calls_used = settled
        _use(loop, model_calls=settled - it.model_calls_reserved)  # return only the unspent reservation, once
        if g.status == "FAILED":
            it.status, it.finished_at = "FAILED", _now()
            it.outcome = {"generation": "FAILED", "error": (g.error or "")[:300]}
            _stop(s, loop, "intervention_required", {"iteration": it.index, "cause": "generation_failed",
                                                     "error": (g.error or "")[:300]}, cancel_open=False)
            return loop
        selected = list((g.selection or {}).get("selected") or [])
        it.selected_proposal_ids = selected
        it.decisions = {pid: {"status": "awaiting_review"} for pid in selected}
        if not selected:
            it.status, it.finished_at = "CONCLUDED", _now()
            it.outcome = {"selected": 0}
            _stop(s, loop, "no_valid_candidates", {"iteration": it.index, "generation_id": g.id}, cancel_open=False)
            return loop
        it.status = "REVIEW"
    if it.status == "REVIEW":
        _review_step(s, loop, it)
    return loop


def _review_step(s: Session, loop: ImprovementLoop, it: ImprovementLoopIteration) -> None:
    decisions = dict(it.decisions)
    for pid in it.selected_proposal_ids:
        dec = dict(decisions.get(pid) or {"status": "awaiting_review"})
        p = s.get(ImprovementProposal, pid)
        assert p is not None
        if dec["status"] == "awaiting_review":
            if p.review_status == "REJECTED":
                dec = {"status": "rejected", "by": p.reviewed_by}
            elif p.review_status == "APPROVED_FOR_EXPERIMENT":
                dec = _create_experiment(s, loop, it, p)
        if dec["status"] == "experiment":
            x = s.get(ImprovementExperiment, dec["experiment_id"])
            assert x is not None
            dec["experiment_status"] = x.status
        decisions[pid] = dec
    it.decisions = decisions
    unresolved = [d for d in decisions.values() if d["status"] == "awaiting_review"
                  or (d["status"] == "experiment" and d["experiment_status"] not in xp.TERMINAL)]
    if not unresolved:
        _conclude(s, loop, it)


def _create_experiment(s: Session, loop: ImprovementLoop, it: ImprovementLoopIteration,
                       p: ImprovementProposal) -> dict[str, Any]:
    runs = runs_per_experiment(loop)
    left = remaining(loop)
    if left["experiments"] < 1:
        return {"status": "over_budget", "budget": "max_experiments"}
    if left["runs"] < runs:
        return {"status": "over_budget", "budget": "max_runs", "needed": runs, "left": left["runs"]}
    x, created = xp.create(s, SYSTEM_AUTH, proposal_id=p.id, gate_id=loop.gate_id, gate_version=loop.gate_version,
                           dataset_id=loop.dataset_id, dataset_version=loop.dataset_version, repeats=loop.repeats,
                           deadline_s=loop.deadline_s, max_runs=runs, runner_key_id=None,
                           idempotency_key=f"loop-{loop.id}-{p.id}", actor=loop.created_by,
                           loop_iteration_id=it.id)
    if x.baseline_config["config_hash"] != loop.baseline_hash or x.dataset_version_id != loop.dataset_version_id:
        raise LoopError("pin_mismatch", "the experiment does not match the loop's pinned baseline or dataset", 409)
    if created:
        _use(loop, experiments=1, runs=runs)
        audit.record(s, actor=_actor(loop), action="loop.experiment_created", target_type="improvement_experiment",
                     target_id=x.id, details={"loop_id": loop.id, "iteration": it.index, "proposal_id": p.id,
                                              "created_by": loop.created_by, "max_runs": runs,
                                              "candidate_hash": x.candidate_config["config_hash"]})
    return {"status": "experiment", "experiment_id": x.id, "experiment_status": x.status}


def _conclude(s: Session, loop: ImprovementLoop, it: ImprovementLoopIteration) -> None:
    xs = [s.get(ImprovementExperiment, d["experiment_id"]) for d in it.decisions.values() if d["status"] == "experiment"]
    rows = []
    for x in xs:
        assert x is not None
        rows.append({"experiment_id": x.id, "status": x.status, "gate_verdict": x.gate_verdict,
                     "measured_outcome": x.measured_outcome, "progress_key": progress_key(x.measured_change, x.regressions),
                     "new_safety_failure": any(r.get("code") == "new_safety_failure" for r in x.regressions or [])})
    best = loop.best
    improved = []
    for r, x in zip(rows, xs, strict=True):
        if x is not None and x.status == "COMPLETED" and r["progress_key"] is not None and \
                (best["key"] is None or r["progress_key"] < best["key"]):
            best = _best_entry(x, source=f"iteration {it.index}")
            improved.append(x.id)
    it.outcome = {"rule": PROGRESS_RULE, "experiments": rows, "progress": bool(improved), "new_best": improved[-1:]}
    it.status, it.finished_at = "CONCLUDED", _now()
    loop.best, loop.updated_at = best, _now()
    detail = {"iteration": it.index}
    if any(r["new_safety_failure"] for r in rows):
        return _stop(s, loop, "safety_regression", {**detail, "experiments": [r["experiment_id"] for r in rows
                                                                               if r["new_safety_failure"]]},
                     cancel_open=False)
    if any(r["status"] == "FAILED" for r in rows):
        return _stop(s, loop, "intervention_required", {**detail, "cause": "experiment_failed",
                                                        "experiments": [r["experiment_id"] for r in rows
                                                                        if r["status"] == "FAILED"]}, cancel_open=False)
    if any(r["gate_verdict"] == "PASS" and r["status"] == "COMPLETED" for r in rows):
        return _stop(s, loop, "gate_pass", {**detail, "note": "an improvement-set E5 PASS: a candidate for held-out "
                                                              "validation (I5), not a validated release",
                                            "experiments": [r["experiment_id"] for r in rows
                                                            if r["gate_verdict"] == "PASS"]}, cancel_open=False)
    measured = [r for r in rows if r["status"] == "COMPLETED"]
    if not rows:
        return _stop(s, loop, "no_approved_candidates", detail, cancel_open=False)
    if not measured:
        return _stop(s, loop, "intervention_required", {**detail, "cause": "no_measurement",
                                                        "statuses": [r["status"] for r in rows]}, cancel_open=False)
    if not improved:
        return _stop(s, loop, "no_progress", {**detail, "rule": PROGRESS_RULE, "best": loop.best}, cancel_open=False)
    left = remaining(loop)
    if left["iterations"] < 1:
        return _stop(s, loop, "budget_iterations", detail, cancel_open=False)
    if left["model_calls"] < model_call_reserve():
        return _stop(s, loop, "budget_model_calls", {**detail, "left": left["model_calls"]}, cancel_open=False)
    if left["experiments"] < 1:
        return _stop(s, loop, "budget_experiments", detail, cancel_open=False)
    if left["runs"] < runs_per_experiment(loop):
        return _stop(s, loop, "budget_runs", {**detail, "left": left["runs"]}, cancel_open=False)
    _start_iteration(s, loop)
    return None


# ---- cancellation -----------------------------------------------------------------------------------------------

def cancel(s: Session, auth: dict[str, Any], loop_id: str, *, actor: str, note: str | None) -> tuple[ImprovementLoop, bool]:
    if auth.get("key_type") == "runner":
        raise LoopError("forbidden", "runner keys cannot cancel loops", 403)
    loop = get(s, auth, loop_id, lock=True)
    if loop.status == "CANCELLED":
        return loop, False
    if loop.status in TERMINAL:
        raise LoopError("finished", f"the loop is {loop.status} ({loop.stop_reason})", 409)
    _stop(s, loop, "cancelled", {"by": actor[:64], "note": (note or "")[:500] or None}, cancel_open=True)
    return loop, True


# ---- hooks ------------------------------------------------------------------------------------------------------

def loop_of_experiment(s: Session, x: ImprovementExperiment | None) -> str | None:
    if x is None or x.loop_iteration_id is None:
        return None
    it = s.get(ImprovementLoopIteration, x.loop_iteration_id)
    return it.loop_id if it else None


def loop_of_proposal(s: Session, p: ImprovementProposal | None) -> str | None:
    g = s.get(ProposalGeneration, p.generation_id) if p else None
    if g is None or g.loop_iteration_id is None:
        return None
    it = s.get(ImprovementLoopIteration, g.loop_iteration_id)
    return it.loop_id if it else None


def reconcile_in(factory: sessionmaker[Session], loop_id: str | None) -> None:
    if loop_id is None:
        return
    with session_scope(factory) as s:
        reconcile(s, loop_id)


def after_experiment(factory: sessionmaker[Session], experiment_id: str) -> None:
    with session_scope(factory) as s:
        lid = loop_of_experiment(s, s.get(ImprovementExperiment, experiment_id))
    reconcile_in(factory, lid)


def generation_may_run(s: Session, g: ProposalGeneration) -> bool:
    it = s.get(ImprovementLoopIteration, g.loop_iteration_id)
    loop = s.get(ImprovementLoop, it.loop_id) if it else None
    return loop is not None and loop.status == "ACTIVE" and it is not None and it.status == "GENERATING"


def generation_context(s: Session, g: ProposalGeneration) -> dict[str, Any]:
    """What a loop generation's prompt and screening get: the server-fixed objective, the iteration's exact feedback
    pack, and the settings of every candidate already tested (for the repeat check)."""
    it = s.get(ImprovementLoopIteration, g.loop_iteration_id)
    assert it is not None
    loop = s.get(ImprovementLoop, it.loop_id)
    assert loop is not None
    from app.improve.proposals import tested_entry

    tested = {f"experiment:{x.id[:12]}": tested_entry(x)
              for x in s.scalars(select(ImprovementExperiment).where(ImprovementExperiment.id.in_(
                  it.source_experiment_ids)))}
    return {"objective": loop.objective, "feedback": it.feedback, "tested": tested,
            "dataset_version_id": loop.dataset_version_id}


def run_generation_job(factory: sessionmaker[Session], generation_id: str) -> str:
    """Queue handler for ``proposal_generation``: I2's generation, then the loop advances (if it belongs to one)."""
    from app.improve import proposals

    status = proposals.run_generation(factory, generation_id)
    _after_generation(factory, generation_id)
    return status


def mark_generation_interrupted(factory: sessionmaker[Session], generation_id: str) -> None:
    from app.improve import proposals

    proposals.mark_interrupted(factory, generation_id)
    _after_generation(factory, generation_id)


def _after_generation(factory: sessionmaker[Session], generation_id: str) -> None:
    with session_scope(factory) as s:
        g = s.get(ProposalGeneration, generation_id)
        it = s.get(ImprovementLoopIteration, g.loop_iteration_id) if g and g.loop_iteration_id else None
        lid = it.loop_id if it else None
    reconcile_in(factory, lid)


# ---- serialization ----------------------------------------------------------------------------------------------

def _x_summary(x: ImprovementExperiment) -> dict[str, Any]:
    mc = x.measured_change or {}
    cmp = mc.get("comparison") or {}
    return {"id": x.id, "status": x.status, "status_reason": x.status_reason, "proposal_id": x.proposal_id,
            "approved_by": x.approved_by, "gate_verdict": x.gate_verdict, "measured_outcome": x.measured_outcome,
            "mean_delta": cmp.get("mean_delta"), "ci": cmp.get("ci"),
            "runs_passed": [mc["baseline"]["runs_passed"], mc["candidate"]["runs_passed"]] if mc else None,
            "safety_cases": [mc["baseline"]["safety_failures"]["cases"], mc["candidate"]["safety_failures"]["cases"]]
            if mc else None,
            "regressions": [r["code"] for r in x.regressions or []], "candidate_hash": x.candidate_config["config_hash"],
            "max_runs": x.max_runs, "evaluation_id": x.evaluation_id, "verdict_id": x.verdict_id,
            "release_eligible": False}


RUNNER_VIEW_STATUSES = ("APPROVED", "RUNNING")


def runner_view(s: Session, auth: dict[str, Any], loop: ImprovementLoop) -> dict[str, Any]:
    """What a runner key needs to run a loop, and nothing more: whether the loop is still going, and the experiments
    this key may execute now (APPROVED or RUNNING, of its own source and agent, not pinned to or claimed by another
    key). No CREATED experiment, no other key's experiment, no candidate, feedback or result."""
    its = list(s.scalars(select(ImprovementLoopIteration.id).where(ImprovementLoopIteration.loop_id == loop.id)))
    xs = list(s.scalars(select(ImprovementExperiment).where(
        ImprovementExperiment.loop_iteration_id.in_(its), ImprovementExperiment.status.in_(RUNNER_VIEW_STATUSES))
        .order_by(ImprovementExperiment.created_at))) if its else []
    return {"id": loop.id, "status": loop.status, "stop_reason": loop.stop_reason,
            "experiments": [{"id": x.id, "status": x.status} for x in xs if xp.runner_may_see(auth, x)]}


def to_json(s: Session, loop: ImprovementLoop) -> dict[str, Any]:
    its = list(s.scalars(select(ImprovementLoopIteration).where(ImprovementLoopIteration.loop_id == loop.id)
                         .order_by(ImprovementLoopIteration.index)))
    xs = {x.id: x for x in s.scalars(select(ImprovementExperiment).where(
        ImprovementExperiment.loop_iteration_id.in_([i.id for i in its])))} if its else {}
    seed = s.get(ImprovementExperiment, loop.seed_experiment_id)
    iterations = []
    for it in its:
        g = s.get(ProposalGeneration, it.generation_id) if it.generation_id else None
        props = list(s.scalars(select(ImprovementProposal).where(ImprovementProposal.generation_id == g.id)
                               .order_by(ImprovementProposal.position))) if g else []
        iterations.append({
            "id": it.id, "index": it.index, "status": it.status, "feedback_hash": it.feedback_hash,
            "feedback_version": it.feedback_version, "source_experiment_ids": it.source_experiment_ids,
            "model_calls": {"reserved": it.model_calls_reserved, "used": it.model_calls_used},
            "generation": None if g is None else {
                "id": g.id, "status": g.status, "model": g.model, "prompt_version": g.prompt_version,
                "screening_version": g.screening_version, "judge": g.judge, "error": g.error,
                "selection_rule": (g.selection or {}).get("rule"), "requested": g.requested, "select_k": g.select_k},
            "proposals": [{"id": p.id, "position": p.position, "title": p.title, "dimension": p.dimension,
                           "patch": p.patch, "candidate_hash": p.candidate_config_hash, "screen_status": p.screen_status,
                           "screen_reasons": [r["code"] for r in p.screen_reasons],
                           "judge_overall": (p.judge_scores or {}).get("overall"), "rank": p.rank,
                           "selected": p.selected, "selection_reason": p.selection_reason,
                           "review_status": p.review_status, "reviewed_by": p.reviewed_by,
                           "decision": it.decisions.get(p.id)} for p in props],
            "experiments": [_x_summary(x) for x in xs.values() if x.loop_iteration_id == it.id],
            "outcome": it.outcome, "created_at": it.created_at, "finished_at": it.finished_at})
    return {"id": loop.id, "status": loop.status, "stop_reason": loop.stop_reason, "stop_detail": loop.stop_detail,
            "agent_id": loop.agent_id, "source": loop.source, "objective": loop.objective,
            "seed": None if seed is None else _x_summary(seed),
            "diagnosis_id": loop.diagnosis_id, "diagnosis_origin": diagnosis_origin(loop, seed),
            "baseline_config": loop.baseline_config,
            "baseline_hash": loop.baseline_hash, "surface": {"version_id": loop.surface_version_id,
                                                              "content_hash": loop.surface_hash},
            "dataset": {"id": loop.dataset_id, "version_id": loop.dataset_version_id, "version": loop.dataset_version,
                        "content_hash": loop.dataset_hash, "cases": loop.case_count, "role": "improvement"},
            "gate": {"id": loop.gate_id, "version": loop.gate_version, "version_id": loop.gate_version_id,
                     "content_hash": loop.gate_hash},
            "repeats": loop.repeats, "deadline_s": loop.deadline_s, "runs_per_experiment": runs_per_experiment(loop),
            "budget": loop.budget, "used": loop.used, "remaining": remaining(loop),
            "model_call_reserve": model_call_reserve(), "best": loop.best, "iterations": iterations,
            "created_by": loop.created_by, "created_at": loop.created_at, "updated_at": loop.updated_at,
            "finished_at": loop.finished_at,
            "labels": {"judge": "prediction (model judge); never decides", "measured": "measured on the improvement "
                       "set (E4 scores)", "gate_verdict": "E5 verdict (authoritative)",
                       "release": "never eligible in I4; held-out validation is I5", "progress_rule": PROGRESS_RULE}}
