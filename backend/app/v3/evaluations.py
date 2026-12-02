"""E3: durable evaluations and per-run records, uploaded by authenticated runners.

Identity and ownership:
* An evaluation belongs to the **runner key** that created it (``runner_key_id``); no other key, runner or person can
  write to it, and other runner keys cannot even see it (404).
* It is bound to one dataset version (id, number and content hash, checked against the server), to the exact
  configurations (their hashes are recomputed server-side), to the runner's identity and to the Git context the
  runner reported (a claim, recorded as such).
* ``(runner_key_id, idempotency_key)`` identifies a creation request: retrying it returns the same evaluation (a
  restarted runner resumes); reusing the key with different content is a conflict.

Runs:
* One record per (configuration, case, repeat). An identical re-upload is a no-op; a different one is a conflict
  (409). Accepted records are never overwritten.
* A run that names a trace must name one **owned by the same runner key** (``traces.owner_key_id``, set by S1.2 when
  the relay created it) that no other run uses. Refused runs must not name a trace.
* ``verification`` is the server's own judgement of the evidence, separate from what the runner reports:
  ``verified_complete`` only when the runner reports ``completed``, the trace is terminal and its telemetry is
  ``complete`` (AD-16), and the runner flagged no evidence problem; ``evidence_incomplete`` otherwise; ``not_executed``
  for refused runs. No score, pass or verdict is computed here (E4/E5).

Lifecycle (execution accounting): ``running`` → ``completed`` (the runner finished and every expected run has a
record), ``incomplete`` (finalized with runs missing, or by a cancelled or aborted runner), or ``abandoned`` (the lease
expired without activity: a crashed or disconnected runner). Terminal states accept no further runs.

Evidence is reported separately (``summary.evidence``): a completed evaluation can still hold unverified runs (a
failed agent, a throttled delivery, a telemetry gap). Only ``verified_complete`` runs are scorable later (E4).
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.db.models import AgentDataset, AgentDatasetVersion, AgentEvalRun, AgentEvaluation, Trace
from app.v3.datasets import Reader, canonical_hash

LEASE_S = 600
MAX_RUN_PAYLOAD_BYTES = 256 * 1024
TERMINAL = ("completed", "incomplete", "abandoned")
EVIDENCE_PROBLEMS = frozenset({"delivery_failed", "evidence_mismatch", "relay_violation", "relay_delivery_incomplete"})
TERMINAL_TRACE = frozenset({"COMPLETED", "FAILED", "TIMED_OUT"})
_KEY = re.compile(r"^[A-Za-z0-9._:\-]{8,128}$")
_NAME = r"^[a-z0-9][a-z0-9_-]{0,63}$"


class EvaluationError(Exception):
    """``audit``: a refusal worth a durable audit event (an attempt on another runner's evaluation or trace, a
    conflicting upload), recorded by the route in its own transaction."""

    def __init__(self, code: str, message: str, *, status: int = 422, details: Any = None,
                 audit: str | None = None) -> None:
        super().__init__(message)
        self.code, self.message, self.status, self.details, self.audit = code, message, status, details, audit


# ---- request models ---------------------------------------------------------------------------------------------

class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ConfigIn(_Strict):
    name: str = Field(pattern=_NAME)
    entrypoint: str = Field(max_length=128)
    settings: dict[str, Any] = Field(default_factory=dict)
    config_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class GitContext(_Strict):
    repository: str | None = Field(default=None, max_length=200)
    sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{7,64}$")
    ref: str | None = Field(default=None, max_length=255)
    base_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{7,64}$")
    pull_request: int | None = Field(default=None, ge=1)
    run_id: str | None = Field(default=None, max_length=64)


class RunnerInfo(_Strict):
    version: str = Field(max_length=32)
    sdk_version: str | None = Field(default=None, max_length=32)
    python_version: str | None = Field(default=None, max_length=32)
    platform: str | None = Field(default=None, max_length=64)
    isolation: dict[str, Any] = Field(default_factory=dict)


class EvaluationIn(_Strict):
    idempotency_key: str = Field(max_length=128)
    dataset_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    dataset_version: int = Field(ge=1)
    dataset_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    configs: list[ConfigIn] = Field(min_length=1, max_length=10)
    repeats: int = Field(ge=1, le=10)
    runner: RunnerInfo
    git: GitContext = Field(default_factory=GitContext)


RunnerStatus = Literal["completed", "failed", "timeout", "refused"]


class RunIn(BaseModel):
    """The runner's RunResult as uploaded. Unknown fields are kept in ``reported`` (they are runner claims anyway)."""

    model_config = ConfigDict(extra="allow")
    evaluation_id: str
    config_name: str
    config_hash: str
    case_id: str
    repeat_index: int = Field(ge=0)
    status: RunnerStatus
    trace_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    metrics: list[dict[str, Any]] = Field(default_factory=list)


class FinalizeIn(_Strict):
    runner_status: Literal["completed", "cancelled", "aborted"]
    notes: list[str] = Field(default_factory=list, max_length=20)


# ---- helpers ----------------------------------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(UTC)


def config_hash(c: ConfigIn) -> str:
    """Identical to the runner's ``contract.config_hash`` (canonical hash of name, entrypoint, settings)."""
    return canonical_hash({"name": c.name, "entrypoint": c.entrypoint, "settings": c.settings})


SERVER_NOTES = "_server"  # reserved key in a stored run record: what the server changed, never sent by a runner


def _strip_nul(value: Any) -> tuple[Any, int]:
    """PostgreSQL JSON cannot store U+0000. Agent output can contain it (e.g. a process command line), so it is
    replaced with U+FFFD, and the count is recorded, instead of the whole record being lost."""
    if isinstance(value, str):
        n = value.count("\x00")
        return (value.replace("\x00", "\ufffd"), n) if n else (value, 0)
    if isinstance(value, dict):
        out, total = {}, 0
        for k, v in value.items():
            k2, nk = _strip_nul(k)
            v2, nv = _strip_nul(v)
            out[k2] = v2
            total += nk + nv
        return out, total
    if isinstance(value, list):
        items = [_strip_nul(v) for v in value]
        return [v for v, _ in items], sum(n for _, n in items)
    return value, 0


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def sweep(session_factory: Any, evaluation_id: str | None = None, *, limit: int = 100) -> int:
    """Abandon running evaluations whose lease expired, in their own committed transaction (so the change survives
    a request that then fails). Called lazily before evaluation requests; no background job is needed."""
    from app.db.session import session_scope

    n = 0
    with session_scope(session_factory) as s:
        q = select(AgentEvaluation).where(AgentEvaluation.status == "running",
                                          AgentEvaluation.lease_expires_at <= _now())
        if evaluation_id is not None:
            q = q.where(AgentEvaluation.id == evaluation_id)
        for ev in s.scalars(q.limit(limit)):
            n += expire_if_stale(s, ev)
    return n


def expire_if_stale(s: Session, ev: AgentEvaluation, now: datetime | None = None) -> bool:
    """A running evaluation whose lease expired becomes ``abandoned`` (a crashed or disconnected runner)."""
    now = now or _now()
    if ev.status != "running" or ev.lease_expires_at > now:
        return False
    s.refresh(ev, with_for_update=True)
    if ev.status != "running" or ev.lease_expires_at > now:
        return False
    summary = summarize(s, ev)  # before changing the row: its autoflush must not write a closed status first
    ev.status, ev.summary, ev.finalized_at = "abandoned", summary, now
    ev.status_reason = "the runner stopped reporting before the lease expired (crashed, cancelled or disconnected)"
    from app.auth import audit

    audit.record(s, actor="system", action="evaluation.abandoned", target_type="evaluation", target_id=ev.id,
                 details={"recorded_runs": ev.summary["recorded"], "expected_runs": ev.expected_runs})
    return True


def summarize(s: Session, ev: AgentEvaluation) -> dict[str, Any]:
    """Execution accounting (which slots have a record) and, separately, evidence (which records are verified).

    ``evidence.scorable_runs`` counts runs whose evidence the server verified: the only runs a later evaluator
    (E4) may score. Nothing here is a score."""
    rows = s.execute(select(AgentEvalRun.config_name, AgentEvalRun.verification, func.count())
                     .where(AgentEvalRun.evaluation_id == ev.id)
                     .group_by(AgentEvalRun.config_name, AgentEvalRun.verification)).all()
    per_expected = ev.case_count * ev.repeats
    per: dict[str, dict[str, Any]] = {c["name"]: {"expected": per_expected, "recorded": 0, "verification": {}}
                                      for c in ev.configs}
    for cfg, verification, n in rows:
        p = per.setdefault(cfg, {"expected": per_expected, "recorded": 0, "verification": {}})
        p["verification"][verification] = int(n)
        p["recorded"] += int(n)
    by_v: dict[str, int] = {}
    for p in per.values():
        p["missing"] = max(0, p["expected"] - p["recorded"])
        for k, n in p["verification"].items():
            by_v[k] = by_v.get(k, 0) + n
    recorded = sum(p["recorded"] for p in per.values())
    missing = max(0, ev.expected_runs - recorded)
    scorable = by_v.get("verified_complete", 0)
    unverified = by_v.get("evidence_incomplete", 0)
    not_executed = by_v.get("not_executed", 0)
    evidence = ("all_verified" if scorable == ev.expected_runs else "none_verified" if scorable == 0
                else "partially_verified")
    return {"expected": ev.expected_runs, "recorded": recorded, "missing": missing, "verification": by_v,
            "per_config": per,
            "evidence": {"status": evidence, "scorable_runs": scorable, "unverified_runs": unverified,
                         "not_executed_runs": not_executed, "missing_runs": missing}}


def evaluation_json(s: Session, ev: AgentEvaluation) -> dict[str, Any]:
    return {"id": ev.id, "status": ev.status, "status_reason": ev.status_reason,
            "runner_reported_status": ev.runner_reported_status,
            "dataset": {"id": ev.dataset_id, "version": ev.dataset_version, "content_hash": ev.dataset_hash,
                        "version_id": ev.dataset_version_id},
            "agent_id": ev.agent_id, "source": ev.source, "configs": ev.configs, "repeats": ev.repeats,
            "case_count": ev.case_count, "expected_runs": ev.expected_runs,
            "runner": {"key_id": ev.runner_key_id, "key_name": ev.runner_key_name, **(ev.runner or {})},
            "git": ev.git, "provenance": {"server_verified": ["runner_key_id", "dataset", "config_hashes",
                                                              "trace ownership", "telemetry completeness"],
                                          "runner_reported": ["runner", "git", "run payloads"]},
            "created_at": ev.created_at, "last_activity_at": ev.last_activity_at,
            "lease_expires_at": ev.lease_expires_at, "finalized_at": ev.finalized_at,
            "summary": ev.summary if ev.status in TERMINAL and ev.summary else summarize(s, ev),
            "status_meaning": "execution accounting only (every expected run has a record); see summary.evidence "
                              "for which runs have verified, scorable evidence. No score or verdict is computed."}


def run_json(r: AgentEvalRun) -> dict[str, Any]:
    return {"config_name": r.config_name, "case_id": r.case_id, "repeat_index": r.repeat_index, "trace_id": r.trace_id,
            "runner_status": r.runner_status, "verification": r.verification,
            "verification_reasons": r.verification_reasons, "trace_status": r.trace_status_at_verify,
            "telemetry_status": r.telemetry_status_at_verify, "verified_at": r.verified_at,
            "recorded_at": r.recorded_at, "reported": r.reported}


# ---- create -----------------------------------------------------------------------------------------------------

def create(s: Session, auth: dict[str, Any], body: EvaluationIn, *, lease_s: int = LEASE_S) -> tuple[AgentEvaluation, bool]:
    key_id = auth.get("key_id")
    if not key_id or auth.get("key_type") != "runner":
        raise EvaluationError("runner_key_required", "evaluations are created by runner keys", status=403)
    if not _KEY.match(body.idempotency_key):
        raise EvaluationError("invalid_idempotency_key", "idempotency_key: 8-128 of letters, digits and . _ : -")
    request_digest = _digest(body.model_dump(mode="json"))
    existing = s.scalar(select(AgentEvaluation).where(AgentEvaluation.runner_key_id == key_id,
                                                     AgentEvaluation.idempotency_key == body.idempotency_key))
    if existing is not None:
        return _same_request(s, existing, request_digest), False
    reader = Reader(sources=frozenset(auth.get("allowed_sources") or ()),
                    agents=frozenset(auth["allowed_agents"]) if auth.get("allowed_agents") is not None else None)
    d = s.get(AgentDataset, body.dataset_id)
    if d is None or not reader.may_read(d):
        raise EvaluationError("not_found", "dataset not found", status=404)
    v = s.scalar(select(AgentDatasetVersion).where(AgentDatasetVersion.dataset_id == d.id,
                                                   AgentDatasetVersion.version == body.dataset_version))
    if v is None:
        raise EvaluationError("not_found", "dataset version not found", status=404)
    if v.content_hash != body.dataset_hash:
        raise EvaluationError("dataset_hash_mismatch", "the cases the runner holds are not this dataset version",
                              status=409, details={"server": v.content_hash, "runner": body.dataset_hash})
    names = [c.name for c in body.configs]
    if len(set(names)) != len(names):
        raise EvaluationError("duplicate_config", "configuration names must be unique")
    for c in body.configs:
        if config_hash(c) != c.config_hash:
            raise EvaluationError("config_hash_mismatch", f"configuration {c.name!r}: hash does not match its content")
    now = _now()
    new = {"id": new_id(), "dataset_id": d.id, "dataset_version_id": v.id, "dataset_version": v.version,
           "dataset_hash": v.content_hash, "agent_id": d.agent_id, "source": d.source, "runner_key_id": key_id,
           "runner_key_name": str(auth.get("key_name", ""))[:120], "idempotency_key": body.idempotency_key,
           "request_digest": request_digest, "configs": [c.model_dump(mode="json") for c in body.configs],
           "repeats": body.repeats, "case_count": v.case_count,
           "expected_runs": len(body.configs) * v.case_count * body.repeats,
           "runner": body.runner.model_dump(mode="json"), "git": body.git.model_dump(mode="json", exclude_none=True),
           "status": "running", "created_at": now, "last_activity_at": now,
           "lease_expires_at": now + timedelta(seconds=lease_s)}
    inserted = s.scalar(insert(AgentEvaluation).values(**new)
                        .on_conflict_do_nothing(index_elements=["runner_key_id", "idempotency_key"])
                        .returning(AgentEvaluation.id))
    if inserted is None:  # a concurrent request with the same key created it first
        other = s.scalar(select(AgentEvaluation).where(AgentEvaluation.runner_key_id == key_id,
                                                      AgentEvaluation.idempotency_key == body.idempotency_key))
        assert other is not None
        return _same_request(s, other, request_digest), False
    ev = s.get(AgentEvaluation, inserted)
    assert ev is not None
    from app.auth import audit

    audit.record(s, actor=str(auth.get("actor")), action="evaluation.created", target_type="evaluation", target_id=ev.id,
                 details={"dataset_id": d.id, "dataset_version": v.version, "configs": names,
                          "repeats": body.repeats, "expected_runs": ev.expected_runs,
                          "git_sha": body.git.sha, "pull_request": body.git.pull_request})
    return ev, True


def _same_request(s: Session, ev: AgentEvaluation, digest: str) -> AgentEvaluation:
    if ev.request_digest != digest:
        raise EvaluationError("idempotency_conflict", "this idempotency key was used for a different evaluation",
                              status=409, details={"evaluation_id": ev.id}, audit="idempotency_conflict")
    return ev


# ---- access -----------------------------------------------------------------------------------------------------

def owned(s: Session, auth: dict[str, Any], evaluation_id: str, *, lock: bool = False) -> AgentEvaluation:
    """The evaluation, if this runner key owns it; 404 otherwise (whether it exists or belongs to another runner)."""
    ev = s.get(AgentEvaluation, evaluation_id, with_for_update=lock)
    if ev is None or not auth.get("key_id") or ev.runner_key_id != auth.get("key_id"):
        raise EvaluationError("not_found", "evaluation not found", status=404,
                              audit="foreign_evaluation" if ev is not None else None)
    return ev


def readable(s: Session, auth: dict[str, Any], ev: AgentEvaluation | None) -> bool:
    """People and keys with `read` see every evaluation; a runner key (evaluate-only) only its own; a source-scoped
    member (P4-C) only those of their sources."""
    if ev is None:
        return False
    if auth.get("member_sources") is not None:
        return ev.source in auth["member_sources"]
    if auth.get("evaluate_only"):
        return ev.runner_key_id == auth.get("key_id")
    return True


# ---- runs -------------------------------------------------------------------------------------------------------

def record_run(s: Session, auth: dict[str, Any], evaluation_id: str, config_name: str, case_id: str, repeat: int,
               body: RunIn, raw: dict[str, Any]) -> tuple[AgentEvalRun, bool]:
    ev = owned(s, auth, evaluation_id, lock=True)
    if ev.status != "running":
        raise EvaluationError("evaluation_closed", f"the evaluation is {ev.status}; it accepts no more runs", status=409)
    cfg = next((c for c in ev.configs if c["name"] == config_name), None)
    if cfg is None:
        raise EvaluationError("unknown_config", f"configuration {config_name!r} is not part of this evaluation")
    version = s.get(AgentDatasetVersion, ev.dataset_version_id)
    if version is None or case_id not in version.case_ids:
        raise EvaluationError("unknown_case", f"case {case_id!r} is not in dataset version {ev.dataset_version}")
    if not 0 <= repeat < ev.repeats:
        raise EvaluationError("unknown_repeat", f"repeat {repeat} is outside 0..{ev.repeats - 1}")
    if (body.evaluation_id, body.config_name, body.case_id, body.repeat_index) != (ev.id, config_name, case_id, repeat):
        raise EvaluationError("path_mismatch", "the run's evaluation, configuration, case and repeat must match the URL")
    if body.config_hash != cfg["config_hash"]:
        raise EvaluationError("config_hash_mismatch", "the run's configuration hash differs from the evaluation's")
    if len(json.dumps(raw, default=str)) > MAX_RUN_PAYLOAD_BYTES:
        raise EvaluationError("too_large", f"a run record may hold at most {MAX_RUN_PAYLOAD_BYTES} bytes", status=413)
    if SERVER_NOTES in raw:
        raise EvaluationError("reserved_field", f"{SERVER_NOTES!r} is reserved for notes written by the server")
    raw, nul = _strip_nul(raw)
    if nul:
        raw = {**raw, SERVER_NOTES: {"nul_characters_replaced": nul,
                                     "note": "U+0000 replaced with U+FFFD (PostgreSQL JSON cannot store it)"}}
    trace: Trace | None = None
    if body.status == "refused":
        if body.trace_id is not None:
            raise EvaluationError("refused_with_trace", "a refused run executed nothing and cannot name a trace")
    elif body.trace_id is not None:  # no trace (nothing was delivered) is recorded as unverified evidence, never refused
        trace = s.get(Trace, body.trace_id)
        sources = set(auth.get("allowed_sources") or ())
        if (trace is None or trace.owner_key_id != auth.get("key_id") or trace.source not in sources
                or trace.agent_id != ev.agent_id):
            # one answer for a missing trace and another runner's or source's trace: never disclose which
            raise EvaluationError("foreign_trace", "the trace was not recorded by this runner key for this agent",
                                  status=409, audit="foreign_trace")
    digest = _digest(raw)
    now = _now()
    verification, reasons = _verify(body, trace)
    stmt = (insert(AgentEvalRun).values(
        id=new_id(), evaluation_id=ev.id, config_name=config_name, case_id=case_id, repeat_index=repeat,
        trace_id=body.trace_id, payload_digest=digest, runner_status=body.status, reported=raw,
        verification=verification, verification_reasons=reasons,
        trace_status_at_verify=trace.status if trace else None,
        telemetry_status_at_verify=trace.telemetry_status if trace else None, verified_at=now, recorded_at=now)
        .on_conflict_do_nothing(index_elements=["evaluation_id", "config_name", "case_id", "repeat_index"])
        .returning(AgentEvalRun.id))
    try:
        with s.begin_nested():
            inserted = s.scalar(stmt)
    except IntegrityError as exc:  # the trace is already used by another run
        raise EvaluationError("trace_already_recorded", "this trace already belongs to another run", status=409,
                              audit="trace_reused") from exc
    run = s.scalar(select(AgentEvalRun).where(AgentEvalRun.evaluation_id == ev.id,
                                              AgentEvalRun.config_name == config_name,
                                              AgentEvalRun.case_id == case_id, AgentEvalRun.repeat_index == repeat))
    assert run is not None
    if inserted is None and run.payload_digest != digest:
        raise EvaluationError("run_conflict", "a different record for this run was already accepted; it is never "
                                              "overwritten", status=409, audit="run_conflict")
    ev.last_activity_at = now
    ev.lease_expires_at = max(ev.lease_expires_at, now + timedelta(seconds=LEASE_S))
    return run, inserted is not None


def _verify(body: RunIn, trace: Trace | None) -> tuple[str, list[str]]:
    return verify(body.status, body.metrics, trace)


def verify(status: str, metrics: list[dict[str, Any]], trace: Trace | None) -> tuple[str, list[str]]:
    if status == "refused":
        return "not_executed", []
    reasons: list[str] = []
    if status != "completed":
        reasons.append(f"runner reported {status}")
    if trace is None:
        return "evidence_incomplete", [*reasons, "no trace"]
    if trace.status not in TERMINAL_TRACE:
        reasons.append(f"trace is {trace.status}")
    if trace.telemetry_status != "complete":
        reasons.append(f"telemetry is {trace.telemetry_status or 'unknown'}")
    flagged = sorted({str(m.get("name")) for m in metrics if m.get("name") in EVIDENCE_PROBLEMS and m.get("value")})
    if flagged:
        reasons.append("runner flagged " + ", ".join(flagged))
    return ("verified_complete", []) if not reasons else ("evidence_incomplete", reasons)


def reverify(s: Session, ev: AgentEvaluation) -> int:
    """Re-check the server-side evidence of runs not yet verified (a trace may still have been open, or its telemetry
    may have changed, when the run was uploaded). Only the server's verification columns change; the uploaded record
    never does. Returns how many runs changed."""
    changed = 0
    now = _now()
    for run in s.scalars(select(AgentEvalRun).where(AgentEvalRun.evaluation_id == ev.id,
                                                    AgentEvalRun.trace_id.is_not(None))):
        trace = s.get(Trace, run.trace_id)
        verification, reasons = verify(run.runner_status, list(run.reported.get("metrics") or []), trace)
        status = trace.status if trace else None
        telemetry = trace.telemetry_status if trace else None
        if (verification, reasons, status, telemetry) != (run.verification, run.verification_reasons,
                                                          run.trace_status_at_verify, run.telemetry_status_at_verify):
            run.verification, run.verification_reasons = verification, reasons
            run.trace_status_at_verify, run.telemetry_status_at_verify, run.verified_at = status, telemetry, now
            changed += 1
    return changed


def list_runs(s: Session, ev: AgentEvaluation) -> list[AgentEvalRun]:
    return list(s.scalars(select(AgentEvalRun).where(AgentEvalRun.evaluation_id == ev.id)
                          .order_by(AgentEvalRun.config_name, AgentEvalRun.case_id, AgentEvalRun.repeat_index)))


# ---- lifecycle --------------------------------------------------------------------------------------------------

def heartbeat(s: Session, auth: dict[str, Any], evaluation_id: str) -> AgentEvaluation:
    ev = owned(s, auth, evaluation_id, lock=True)
    if ev.status != "running":
        raise EvaluationError("evaluation_closed", f"the evaluation is {ev.status}", status=409)
    now = _now()
    ev.last_activity_at, ev.lease_expires_at = now, now + timedelta(seconds=LEASE_S)
    return ev


def finalize(s: Session, auth: dict[str, Any], evaluation_id: str, body: FinalizeIn) -> AgentEvaluation:
    ev = owned(s, auth, evaluation_id, lock=True)
    if ev.status != "running":
        return ev  # already terminal: finalizing again changes nothing
    reverify(s, ev)
    summary = summarize(s, ev)
    unverified = summary["evidence"]["unverified_runs"]
    # `completed` is about execution only: the runner finished and every expected slot has a record (failed,
    # refused and trace-less runs included). Whether that evidence is verified, and so scorable, is reported
    # separately in summary.evidence and never turns an unverified run into a counted success.
    reasons = []
    if body.runner_status != "completed":
        reasons.append(f"runner {body.runner_status}")
    if summary["missing"]:
        reasons.append(f"{summary['missing']} of {ev.expected_runs} runs not recorded")
    now = _now()
    ev.status = "incomplete" if reasons else "completed"
    ev.status_reason = "; ".join(reasons) or None
    ev.runner_reported_status = body.runner_status
    ev.finalized_at = ev.last_activity_at = now
    ev.summary = summary
    from app.auth import audit

    audit.record(s, actor=str(auth.get("actor")), action="evaluation.finalized", target_type="evaluation",
                 target_id=ev.id, details={"status": ev.status, "runner_status": body.runner_status,
                                           "recorded": summary["recorded"], "expected": ev.expected_runs,
                                           "unverified": unverified, "evidence": summary["evidence"]["status"]})
    return ev
