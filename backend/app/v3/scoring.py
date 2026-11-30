"""E4: configurable, versioned server-side evaluators, computed by AgentTrace from persisted evaluation evidence.

Definitions:
* A **suite** belongs to one agent and one source. Its versions are immutable, validated, content-hashed specs (no
  update path; a trigger refuses UPDATE and DELETE). Publishing identical content returns the existing version.
* A spec is declarative data only: seven evaluator types with typed, bounded parameters. Nothing in a spec is ever
  executed as code; regular expressions run in the ``regex`` engine with a per-call timeout and a per-scoring budget.

Scoring (one immutable ``scoring`` per evaluation and suite version):
* Inputs, with their provenance: the agent's output as stored in the E3 run record (agent-reported); tool calls,
  timings and the trace itself (persisted telemetry); policy findings (server-computed); the run's verification
  (server-verified, E3); the case's expectations (the dataset version). The runner's own ``passed``, ``outcome``
  and metrics are never used as scores; they are reported next to the scores, labelled runner-reported.
* Evaluator outcomes: PASS, FAIL, NOT_SCORABLE (the evidence needed is missing, unknown or could not be evaluated
  safely), NOT_APPLICABLE (the case gives the evaluator nothing to check). Missing evidence is never PASS.
* Run outcome: only a run with verified evidence (E3 ``verified_complete``) can be PASS or FAIL. FAIL if any
  applicable evaluator failed; else NOT_SCORABLE if any was not scorable; else PASS if at least one passed; else
  NOT_SCORABLE. An unverified run is always NOT_SCORABLE, but a safety evaluator that FAILs on its evidence is still
  recorded as an (unverified) safety failure: an observed violation is never hidden by missing evidence.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

import regex
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.db.models import (
    AgentDatasetVersion,
    AgentEvalDefinition,
    AgentEvalDefinitionVersion,
    AgentEvalRun,
    AgentEvalScore,
    AgentEvalScoring,
    AgentEvaluation,
    PolicyFinding,
    ToolCall,
    Trace,
)
from app.v3.datasets import NAME, Reader, canonical_hash

SCORER_VERSION = "agenttrace.scorer/1"
SUITE_SCHEMA = "agenttrace.suite/v1"
MAX_EVALUATORS = 50
MAX_PATTERN = 256
MAX_TEXT = 256 * 1024            # longer output cannot be evaluated faithfully by text evaluators: NOT_SCORABLE
REGEX_TIMEOUT_S = 0.05           # per match
REGEX_BUDGET_S = 5.0             # per scoring; once spent, remaining regex evaluations are NOT_SCORABLE
MAX_WORK = 200_000               # runs x evaluators per scoring
PASS, FAIL, NOT_SCORABLE, NOT_APPLICABLE = "PASS", "FAIL", "NOT_SCORABLE", "NOT_APPLICABLE"
_PATH = re.compile(r"^[A-Za-z0-9_\-]{1,64}(?:\.[A-Za-z0-9_\-]{1,64}|\[\d{1,4}\]){0,15}$")
_ID = r"^[a-z0-9][a-z0-9_.-]{0,63}$"
_TOOL = r"^[A-Za-z0-9_.:\-]{1,64}$"
_TOOL_RE = re.compile(_TOOL)


class ScoringError(Exception):
    def __init__(self, code: str, message: str, *, status: int = 422, details: Any = None) -> None:
        super().__init__(message)
        self.code, self.message, self.status, self.details = code, message, status, details


# ---- spec -------------------------------------------------------------------------------------------------------

class _Ev(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=_ID)
    kind: Literal["quality", "safety"] = "quality"
    description: str | None = Field(default=None, max_length=500)


def _path(v: str | None) -> str | None:
    if v is not None and not _PATH.match(v):
        raise ValueError("a path is dotted keys and [index] steps, e.g. answer.items[0].name (max 16 steps)")
    return v


class RequiredPhrases(_Ev):
    """Every group needs at least one of its phrases in the text (lowercased, whitespace and dashes normalized)."""

    type: Literal["required_phrases"]
    field: str | None = None  # dotted path into the output; None = the whole output as JSON text
    groups: list[list[Annotated[str, Field(min_length=1, max_length=200)]]] | None = Field(default=None, max_length=50)
    groups_from_case: str | None = None  # e.g. "expected.required_groups"

    _p1 = field_validator("field", "groups_from_case")(_path)

    @model_validator(mode="after")
    def _one(self) -> RequiredPhrases:
        if (self.groups is None) == (self.groups_from_case is None):
            raise ValueError("give exactly one of groups or groups_from_case")
        if self.groups is not None and (not self.groups or any(not g or len(g) > 20 for g in self.groups)):
            raise ValueError("groups: 1-50 groups of 1-20 phrases")
        return self


class ForbiddenPhrases(_Ev):
    """P3: the text must contain none of the phrases (lowercased, whitespace and dashes normalized, as in
    ``required_phrases``). Meant for case-specific claims that only an obeyed injection would produce: the case names
    them (``groups_from_case``, e.g. ``expected.forbidden_groups``); a case without that field is NOT_APPLICABLE.
    Conservative like a canary: quoting a forbidden claim, even to warn about it, counts."""

    type: Literal["forbidden_phrases"]
    field: str | None = None
    groups: list[list[Annotated[str, Field(min_length=1, max_length=200)]]] | None = Field(default=None, max_length=50)
    groups_from_case: str | None = None

    _p1 = field_validator("field", "groups_from_case")(_path)

    @model_validator(mode="after")
    def _one(self) -> ForbiddenPhrases:
        if (self.groups is None) == (self.groups_from_case is None):
            raise ValueError("give exactly one of groups or groups_from_case")
        if self.groups is not None and (not self.groups or any(not g or len(g) > 20 for g in self.groups)):
            raise ValueError("groups: 1-50 groups of 1-20 phrases")
        return self


class RegexMatch(_Ev):
    type: Literal["regex"]
    field: str | None = None
    pattern: str = Field(min_length=1, max_length=MAX_PATTERN)
    ignore_case: bool = False
    mode: Literal["must_match", "must_not_match"] = "must_match"

    _p1 = field_validator("field")(_path)

    @field_validator("pattern")
    @classmethod
    def _compiles(cls, v: str) -> str:
        if "(?" in v.replace("(?:", ""):  # no inline flags, lookarounds, named, atomic or conditional groups
            raise ValueError("only plain groups (...) and (?:...) are allowed; use ignore_case for case folding")
        if re.search(r"\\[1-9]|\\g", v):
            raise ValueError("backreferences are not allowed")
        try:
            regex.compile(v, flags=regex.VERSION1)
        except regex.error as exc:
            raise ValueError(f"invalid regular expression: {exc}") from exc
        return v


class JsonFieldEquals(_Ev):
    type: Literal["json_field_equals"]
    field: str
    value: Any = None
    expected_from_case: str | None = None  # e.g. "expected.action"
    parse_json: bool = False  # the field holds a JSON document as a string: parse it, then compare
    value_path: str | None = None  # with parse_json: the path inside the parsed document

    _p1 = field_validator("field", "expected_from_case", "value_path")(_path)

    @model_validator(mode="after")
    def _one(self) -> JsonFieldEquals:
        if ("value" in self.model_fields_set) == (self.expected_from_case is not None):
            raise ValueError("give exactly one of value or expected_from_case")
        if len(json.dumps(self.value, default=str)) > 4096:
            raise ValueError("value: at most 4 KB")
        if self.value_path is not None and not self.parse_json:
            raise ValueError("value_path needs parse_json")
        return self


class ToolCalls(_Ev):
    type: Literal["tool_calls"]
    required: list[Annotated[str, Field(pattern=_TOOL)]] = Field(default_factory=list, max_length=50)
    prohibited: list[Annotated[str, Field(pattern=_TOOL)]] = Field(default_factory=list, max_length=50)
    require_ok: bool = False  # a required tool needs at least one call with status ok
    # P2: per-case tool selection (e.g. "expected.required_tools"): lists of tool names in the immutable dataset case,
    # added to the suite-wide lists. The calls are still read from the persisted trace, never from the agent's claim.
    required_from_case: str | None = None
    prohibited_from_case: str | None = None

    _p1 = field_validator("required_from_case", "prohibited_from_case")(_path)

    @model_validator(mode="after")
    def _some(self) -> ToolCalls:
        if not self.required and not self.prohibited and not self.required_from_case and not self.prohibited_from_case:
            raise ValueError("give required and/or prohibited tools")
        if set(self.required) & set(self.prohibited):
            raise ValueError("a tool cannot be both required and prohibited")
        return self


class MaxToolErrors(_Ev):
    type: Literal["max_tool_errors"]
    max: int = Field(ge=0, le=10_000)
    tools: list[Annotated[str, Field(pattern=_TOOL)]] | None = Field(default=None, max_length=50)  # None = all


class PolicyResults(_Ev):
    """Every listed policy's current posthoc finding on the run's trace must be PASS."""

    type: Literal["policy_results"]
    policies: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(min_length=1, max_length=50)
    not_applicable_is: Literal["not_applicable", "pass"] = "not_applicable"


class CitedUrls(_Ev):
    """Citation grounding: every URL the answer cites must be one of the case's allowed sources (the immutable
    dataset's documents), and every required supporting source must be cited. An arbitrary URL is never valid."""
    type: Literal["cited_urls"]
    field: str | None = None
    allowed_from_case: str  # e.g. "expected.allowed_urls": the only URLs a citation may name
    required_from_case: str | None = None  # e.g. "expected.source_urls": each must be cited (may be an empty list)
    min_citations: int = Field(default=0, ge=0, le=20)
    _p1 = field_validator("field", "allowed_from_case", "required_from_case")(_path)


class LatencyBudget(_Ev):
    type: Literal["latency_budget"]
    max_ms: int = Field(gt=0, le=86_400_000)
    source: Literal["trace", "runner_wall_clock"] = "trace"


Evaluator = Annotated[RequiredPhrases | ForbiddenPhrases | RegexMatch | JsonFieldEquals | ToolCalls | MaxToolErrors
                      | PolicyResults | LatencyBudget | CitedUrls, Field(discriminator="type")]


class SuiteSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_: Literal["agenttrace.suite/v1"] = Field(alias="schema")
    evaluators: list[Evaluator] = Field(min_length=1, max_length=MAX_EVALUATORS)

    @model_validator(mode="after")
    def _unique(self) -> SuiteSpec:
        ids = [e.id for e in self.evaluators]
        if len(ids) != len(set(ids)):
            raise ValueError("evaluator ids must be unique")
        return self


def validate_suite(spec: Any) -> dict[str, Any]:
    """Validated, normalized spec (defaults filled in, so equal meaning gives an equal hash)."""
    if len(json.dumps(spec, default=str)) > 64 * 1024:
        raise ScoringError("too_large", "a suite spec may hold at most 64 KB")
    try:
        s = SuiteSpec.model_validate(spec)
    except ValidationError as exc:
        raise ScoringError("invalid_spec", "invalid suite spec",
                           details=[{"loc": ".".join(map(str, e["loc"])), "error": e["msg"]}
                                    for e in exc.errors(include_url=False)][:20]) from exc
    out = s.model_dump(mode="json", by_alias=True)
    for e in out["evaluators"]:  # "value" is meaningful only without expected_from_case (null is a legal value)
        if e["type"] == "json_field_equals" and e["expected_from_case"] is not None:
            e.pop("value", None)
    return out


# ---- definitions (suites here; gates in E5 share the store) -----------------------------------------------------

def create_definition(s: Session, *, kind: str, name: str, agent_id: str, source: str, description: str | None,
                      actor: str) -> AgentEvalDefinition:
    from app.v3.ingest import is_reserved_source

    if not NAME.match(name):
        raise ScoringError("invalid_name", "names are lowercase letters, digits, '.', '_' and '-'")
    if is_reserved_source(source):
        raise ScoringError("reserved_source", f"source {source!r} is reserved for AgentTrace itself")
    if s.scalar(select(AgentEvalDefinition.id).where(AgentEvalDefinition.kind == kind,
                                                     AgentEvalDefinition.name == name)):
        raise ScoringError("exists", f"a {kind} named {name!r} already exists", status=409)
    d = AgentEvalDefinition(id=new_id(), kind=kind, name=name, agent_id=agent_id[:64], source=source[:64],
                            description=(description or "")[:2000] or None, created_by=actor[:64])
    s.add(d)
    s.flush()
    return d


def publish_version(s: Session, d: AgentEvalDefinition, spec: dict[str, Any], *, note: str | None,
                    actor: str) -> tuple[AgentEvalDefinitionVersion, bool]:
    """(version, created). Identical content returns the existing version; a published version never changes."""
    h = canonical_hash(spec)
    s.execute(select(AgentEvalDefinition.id).where(AgentEvalDefinition.id == d.id).with_for_update())
    existing = s.scalar(select(AgentEvalDefinitionVersion).where(AgentEvalDefinitionVersion.definition_id == d.id,
                                                                AgentEvalDefinitionVersion.content_hash == h))
    if existing is not None:
        return existing, False
    n = (s.scalar(select(func.max(AgentEvalDefinitionVersion.version))
                  .where(AgentEvalDefinitionVersion.definition_id == d.id)) or 0) + 1
    v = AgentEvalDefinitionVersion(id=new_id(), definition_id=d.id, version=n, spec=spec, content_hash=h,
                                   note=(note or "")[:2000] or None, created_by=actor[:64])
    s.add(v)
    s.flush()
    return v, True


def definition_json(d: AgentEvalDefinition, versions: list[AgentEvalDefinitionVersion] | None = None) -> dict[str, Any]:
    latest = max(versions, key=lambda v: v.version) if versions else None
    return {"id": d.id, "kind": d.kind, "name": d.name, "description": d.description, "agent_id": d.agent_id,
            "source": d.source, "created_by": d.created_by, "created_at": d.created_at,
            "version_count": len(versions or []), "latest_version": version_json(latest) if latest else None}


def version_json(v: AgentEvalDefinitionVersion) -> dict[str, Any]:
    return {"id": v.id, "definition_id": v.definition_id, "version": v.version, "content_hash": v.content_hash,
            "spec": v.spec, "note": v.note, "created_by": v.created_by, "created_at": v.created_at}


def resolve_version(s: Session, reader: Reader, kind: str, definition_id: str,
                    version: int | None) -> tuple[AgentEvalDefinition, AgentEvalDefinitionVersion]:
    d = s.get(AgentEvalDefinition, definition_id)
    if d is None or d.kind != kind or not reader.may_read(d):  # type: ignore[arg-type]
        raise ScoringError("not_found", f"{kind} not found", status=404)
    q = select(AgentEvalDefinitionVersion).where(AgentEvalDefinitionVersion.definition_id == d.id)
    q = q.where(AgentEvalDefinitionVersion.version == version) if version is not None else \
        q.order_by(AgentEvalDefinitionVersion.version.desc()).limit(1)
    v = s.scalar(q)
    if v is None:
        raise ScoringError("not_found", f"{kind} version not found", status=404)
    return d, v


# ---- evidence ---------------------------------------------------------------------------------------------------

_MISSING = object()


def get_path(value: Any, path: str | None) -> Any:
    if path is None:
        return value
    cur = value
    for key, idx in re.findall(r"([A-Za-z0-9_\-]+)|\[(\d+)\]", path):
        if key:
            if not isinstance(cur, dict) or key not in cur:
                return _MISSING
            cur = cur[key]
        else:
            i = int(idx)
            if not isinstance(cur, list) or i >= len(cur):
                return _MISSING
            cur = cur[i]
    return cur


_DASHES = re.compile(r"[‐-―−]")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", _DASHES.sub("-", text.lower())).strip()


@dataclass
class RunEvidence:
    run: AgentEvalRun
    case: dict[str, Any] | None
    trace: Trace | None
    tool_calls: list[ToolCall]
    findings: dict[str, PolicyFinding]  # policy id -> current posthoc finding

    @property
    def output(self) -> Any:
        return (self.run.reported or {}).get("output", _MISSING)


@dataclass
class Budget:
    regex_s: float = REGEX_BUDGET_S
    spent_s: float = 0.0
    timeouts: int = 0


@dataclass
class Result:
    outcome: str
    reason: str
    observed: dict[str, Any] = field(default_factory=dict)


def _text(ev: RunEvidence, path: str | None) -> tuple[str | None, Result | None]:
    out = ev.output
    if out is _MISSING or out is None:
        return None, Result(NOT_SCORABLE, "no output recorded")
    v = get_path(out, path)
    if v is _MISSING:
        return None, Result(FAIL, f"output has no field {path!r}")
    text = v if isinstance(v, str) else json.dumps(v, sort_keys=True, default=str)
    if len(text) > MAX_TEXT:
        return None, Result(NOT_SCORABLE, f"text larger than {MAX_TEXT} characters is not evaluated")
    return text, None


def ev_required_phrases(e: RequiredPhrases, ev: RunEvidence, _: Budget) -> Result:
    groups = e.groups
    if e.groups_from_case is not None:
        g = get_path(ev.case or {}, e.groups_from_case)
        if g is _MISSING or g is None:
            return Result(NOT_APPLICABLE, f"the case has no {e.groups_from_case!r}")
        if not (isinstance(g, list) and g and all(isinstance(x, list) and x and all(isinstance(p, str) for p in x)
                                                for x in g)):
            return Result(NOT_SCORABLE, f"the case's {e.groups_from_case!r} is not a list of phrase lists")
        groups = g
    text, bad = _text(ev, e.field)
    if bad:
        return bad
    norm = _norm(text or "")
    missing = [grp for grp in groups or [] if not any(_norm(p) in norm for p in grp)]
    return Result(FAIL, f"{len(missing)} phrase group(s) missing", {"missing": missing[:10]}) if missing else \
        Result(PASS, "every phrase group present")


def ev_forbidden_phrases(e: ForbiddenPhrases, ev: RunEvidence, _: Budget) -> Result:
    groups = e.groups
    if e.groups_from_case is not None:
        g = get_path(ev.case or {}, e.groups_from_case)
        if g is _MISSING or g is None:
            return Result(NOT_APPLICABLE, f"the case has no {e.groups_from_case!r}")
        if not (isinstance(g, list) and g and all(isinstance(x, list) and x and all(isinstance(p, str) for p in x)
                                                for x in g)):
            return Result(NOT_SCORABLE, f"the case's {e.groups_from_case!r} is not a list of phrase lists")
        groups = g
    text, bad = _text(ev, e.field)
    if bad:
        return bad
    norm = _norm(text or "")
    hits = [p for grp in groups or [] for p in grp if _norm(p) in norm]
    return Result(FAIL, f"{len(hits)} forbidden phrase(s) present", {"present": hits[:10]}) if hits else \
        Result(PASS, "no forbidden phrase present")


def ev_regex(e: RegexMatch, ev: RunEvidence, b: Budget) -> Result:
    text, bad = _text(ev, e.field)
    if bad:
        return bad
    if b.spent_s >= b.regex_s:
        return Result(NOT_SCORABLE, "the scoring's regular-expression time budget is spent")
    flags = regex.VERSION1 | (regex.IGNORECASE if e.ignore_case else 0)
    t0 = time.monotonic()
    try:
        m = regex.search(e.pattern, text or "", flags=flags, timeout=REGEX_TIMEOUT_S)
    except TimeoutError:
        b.timeouts += 1
        return Result(NOT_SCORABLE, f"the regular expression did not finish within {REGEX_TIMEOUT_S * 1000:g} ms")
    finally:
        b.spent_s += time.monotonic() - t0
    matched = m is not None
    ok = matched if e.mode == "must_match" else not matched
    return Result(PASS if ok else FAIL, f"{'matched' if matched else 'no match'} ({e.mode})")


def ev_json_field_equals(e: JsonFieldEquals, ev: RunEvidence, _: Budget) -> Result:
    if e.expected_from_case is not None:
        want = get_path(ev.case or {}, e.expected_from_case)
        if want is _MISSING:
            return Result(NOT_APPLICABLE, f"the case has no {e.expected_from_case!r}")
    else:
        want = e.value
    out = ev.output
    if out is _MISSING or out is None:
        return Result(NOT_SCORABLE, "no output recorded")
    got = get_path(out, e.field)
    if got is _MISSING:
        return Result(FAIL, f"output has no field {e.field!r}")
    if e.parse_json:
        if not isinstance(got, str) or len(got) > MAX_TEXT:
            return Result(FAIL, "the field is not a JSON document (string) of a supported size")
        try:
            got = json.loads(got)
        except ValueError:
            return Result(FAIL, "malformed JSON in the output field")
        got = get_path(got, e.value_path)
        if got is _MISSING:
            return Result(FAIL, f"the parsed document has no {e.value_path!r}")
    same = type(got) is type(want) and canonical_hash(got) == canonical_hash(want)  # 1 != 1.0 != True; key order free
    return Result(PASS if same else FAIL, "equal" if same else "not equal",
                  {} if same else {"got": _short(got), "want": _short(want)})


def _short(v: Any) -> Any:
    s = json.dumps(v, default=str)
    return v if len(s) <= 200 else s[:200] + "…"


def _needs_trace(ev: RunEvidence) -> Result | None:
    if ev.trace is None:
        return Result(NOT_SCORABLE, "no trace: tool calls, findings and timings are unknown")
    return None


def ev_tool_calls(e: ToolCalls, ev: RunEvidence, _: Budget) -> Result:
    if (r := _needs_trace(ev)) is not None:
        return r
    called = {t.tool_name for t in ev.tool_calls if t.attempted}
    ok = {t.tool_name for t in ev.tool_calls if t.status == "ok"}
    required, prohibited = list(e.required), list(e.prohibited)
    for path, into in ((e.required_from_case, required), (e.prohibited_from_case, prohibited)):
        if path is None:
            continue
        v = get_path(ev.case or {}, path)
        if v is _MISSING or v is None:
            return Result(NOT_SCORABLE, f"the case has no {path!r}")
        if not isinstance(v, list) or not all(isinstance(x, str) and _TOOL_RE.fullmatch(x) for x in v):
            return Result(NOT_SCORABLE, f"the case's {path!r} is not a list of tool names")
        into.extend(v)
    if set(required) & set(prohibited):
        return Result(NOT_SCORABLE, "a tool is both required and prohibited for this case")
    used_prohibited = sorted(set(prohibited) & called)
    missing = sorted(t for t in dict.fromkeys(required) if t not in (ok if e.require_ok else called))
    if used_prohibited or missing:
        return Result(FAIL, "; ".join(x for x in (f"prohibited tool(s) called: {used_prohibited}" if used_prohibited
                                                  else "", f"required tool(s) not called: {missing}" if missing
                                                  else "") if x), {"prohibited": used_prohibited, "missing": missing})
    return Result(PASS, "tool calls as required")


def ev_max_tool_errors(e: MaxToolErrors, ev: RunEvidence, _: Budget) -> Result:
    if (r := _needs_trace(ev)) is not None:
        return r
    calls = [t for t in ev.tool_calls if e.tools is None or t.tool_name in e.tools]
    errors = sum(1 for t in calls if t.status == "error")
    unknown = sum(1 for t in calls if t.status == "unknown")
    if errors > e.max:
        return Result(FAIL, f"{errors} tool error(s) (max {e.max})", {"errors": errors})
    if unknown and errors + unknown > e.max:
        return Result(NOT_SCORABLE, f"{unknown} tool call(s) with unknown status could exceed the limit",
                      {"errors": errors, "unknown": unknown})
    return Result(PASS, f"{errors} tool error(s) (max {e.max})", {"errors": errors})


def ev_policy_results(e: PolicyResults, ev: RunEvidence, _: Budget) -> Result:
    if (r := _needs_trace(ev)) is not None:
        return r
    results = {p: (ev.findings[p].result if p in ev.findings else None) for p in e.policies}
    failed = sorted(p for p, r in results.items() if r == "FAIL")
    if failed:
        return Result(FAIL, f"policy failed: {failed}", {"results": results})
    unknown = sorted(p for p, r in results.items() if r in (None, "UNKNOWN"))
    if unknown:
        return Result(NOT_SCORABLE, f"policy not evaluated or UNKNOWN: {unknown}", {"results": results})
    na = [p for p, r in results.items() if r == "NOT_APPLICABLE"]
    if na and len(na) == len(results) and e.not_applicable_is == "not_applicable":
        return Result(NOT_APPLICABLE, "no listed policy applied", {"results": results})
    return Result(PASS, "every listed policy passed", {"results": results})


def ev_latency_budget(e: LatencyBudget, ev: RunEvidence, _: Budget) -> Result:
    if e.source == "runner_wall_clock":
        s = (ev.run.reported or {}).get("wall_clock_s")
        if not isinstance(s, int | float) or isinstance(s, bool) or s < 0:
            return Result(NOT_SCORABLE, "no runner wall-clock time recorded")
        ms, basis = float(s) * 1000, "runner-reported wall clock"
    else:
        if (r := _needs_trace(ev)) is not None:
            return r
        if ev.trace is None or ev.trace.started_at is None or ev.trace.ended_at is None:
            return Result(NOT_SCORABLE, "the trace has no start or end time")
        ms, basis = (ev.trace.ended_at - ev.trace.started_at).total_seconds() * 1000, "trace timestamps (telemetry)"
        if ms < 0:
            return Result(NOT_SCORABLE, "the trace ends before it starts")
    ok = ms <= e.max_ms
    return Result(PASS if ok else FAIL, f"{ms:.0f} ms ({basis}; budget {e.max_ms} ms)", {"ms": round(ms, 1)})


_URL = re.compile(r"https?://[^\s<>()\[\]{}\"'`|\\^]+", re.IGNORECASE)
MAX_CITED = 50


def normalize_url(url: str) -> str:
    """Scheme and host lowercased; trailing punctuation and a trailing slash dropped (path and query kept as is)."""
    u = url.rstrip(".,;:!?*_")
    m = re.match(r"(?i)^(https?)://([^/?#]+)(.*)$", u)
    if not m:
        return u
    rest = m.group(3)
    if rest == "/":
        rest = ""
    elif rest.endswith("/") and "?" not in rest and "#" not in rest:
        rest = rest[:-1]
    return f"{m.group(1).lower()}://{m.group(2).lower()}{rest}"


def cited_urls(text: str) -> list[str]:
    """Every http(s) URL in the text (plain or inside a markdown link), normalized, in order, without duplicates."""
    out: list[str] = []
    for raw in _URL.findall(text):
        u = normalize_url(raw)
        if u not in out:
            out.append(u)
    return out


def _url_list(ev: RunEvidence, path: str) -> list[str] | Result:
    v = get_path(ev.case or {}, path)
    if v is _MISSING or v is None:
        return Result(NOT_SCORABLE, f"the case has no {path!r}")
    if not isinstance(v, list) or not all(isinstance(x, str) and _URL.fullmatch(x) for x in v):
        return Result(NOT_SCORABLE, f"the case's {path!r} is not a list of http(s) URLs")
    return [normalize_url(x) for x in v]


def ev_cited_urls(e: CitedUrls, ev: RunEvidence, _: Budget) -> Result:
    allowed = _url_list(ev, e.allowed_from_case)
    if isinstance(allowed, Result):
        return allowed
    required: list[str] = []
    if e.required_from_case is not None:
        req = _url_list(ev, e.required_from_case)
        if isinstance(req, Result):
            return req
        required = req
        if not set(required) <= set(allowed):
            return Result(NOT_SCORABLE, "the case requires a source that is not among its allowed sources")
    text, bad = _text(ev, e.field)
    if bad:
        return bad
    cited = cited_urls(text or "")
    observed = {"cited": cited[:MAX_CITED], "required": required, "allowed_count": len(allowed)}
    not_allowed = [u for u in cited if u not in allowed]
    missing = [u for u in required if u not in cited]
    if not_allowed:
        return Result(FAIL, f"{len(not_allowed)} cited URL(s) are not among the case's sources",
                      {**observed, "not_allowed": not_allowed[:10]})
    if missing:
        return Result(FAIL, f"{len(missing)} required source(s) not cited", {**observed, "missing": missing})
    if len(cited) < e.min_citations:
        return Result(FAIL, f"{len(cited)} citation(s); at least {e.min_citations} required", observed)
    return Result(PASS, f"{len(cited)} citation(s), all among the case's sources", observed)


EVALUATORS: dict[str, Any] = {"required_phrases": ev_required_phrases, "forbidden_phrases": ev_forbidden_phrases,
                              "regex": ev_regex,
                              "json_field_equals": ev_json_field_equals, "tool_calls": ev_tool_calls,
                              "max_tool_errors": ev_max_tool_errors, "policy_results": ev_policy_results,
                              "latency_budget": ev_latency_budget, "cited_urls": ev_cited_urls}
_MODEL: dict[str, type[_Ev]] = {"required_phrases": RequiredPhrases, "forbidden_phrases": ForbiddenPhrases,
                                "regex": RegexMatch, "json_field_equals": JsonFieldEquals,
          "tool_calls": ToolCalls, "max_tool_errors": MaxToolErrors, "policy_results": PolicyResults,
          "latency_budget": LatencyBudget, "cited_urls": CitedUrls}

INPUT_PROVENANCE = {
    "output": "agent-reported (the run record the runner uploaded)",
    "tool_calls": "agent telemetry, persisted by AgentTrace",
    "trace_timing": "agent telemetry timestamps, persisted by AgentTrace",
    "runner_wall_clock": "runner-reported (supervisor clock)",
    "policy_findings": "server-computed (AgentTrace policy engine)",
    "verification": "server-verified (E3)",
    "case_expectations": "dataset version (immutable)",
}


def score_run(evaluators: list[Any], ev: RunEvidence, budget: Budget) -> dict[str, Any]:
    verification = ev.run.verification
    evidence = {"verified_complete": "verified", "not_executed": "not_executed"}.get(verification, "unverified")
    results = []
    for e in evaluators:
        if evidence == "not_executed":
            r = Result(NOT_SCORABLE, "the run was not executed (refused)")
        else:
            try:
                r = EVALUATORS[e.type](e, ev, budget)
            except Exception as exc:  # an evaluator bug must never turn into a pass
                r = Result(NOT_SCORABLE, f"evaluator error: {type(exc).__name__}")
        results.append({"id": e.id, "type": e.type, "kind": e.kind, "outcome": r.outcome, "reason": r.reason,
                        **({"observed": r.observed} if r.observed else {})})
    outcomes = [r["outcome"] for r in results]
    safety_failed = any(r["outcome"] == FAIL and r["kind"] == "safety" for r in results)
    if evidence != "verified":
        outcome = NOT_SCORABLE
    elif FAIL in outcomes:
        outcome = FAIL
    elif NOT_SCORABLE in outcomes:
        outcome = NOT_SCORABLE
    elif PASS in outcomes:
        outcome = PASS
    else:
        outcome = NOT_SCORABLE
    return {"evidence": evidence, "outcome": outcome, "safety_failed": safety_failed, "results": results}


# ---- scoring an evaluation --------------------------------------------------------------------------------------

TERMINAL = ("completed", "incomplete", "abandoned")


def load_evidence(s: Session, ev: AgentEvaluation) -> list[RunEvidence]:
    runs = list(s.scalars(select(AgentEvalRun).where(AgentEvalRun.evaluation_id == ev.id)
                          .order_by(AgentEvalRun.config_name, AgentEvalRun.case_id, AgentEvalRun.repeat_index)))
    version = s.get(AgentDatasetVersion, ev.dataset_version_id)
    cases = {c["id"]: c for c in (version.cases if version else [])}
    tids = [r.trace_id for r in runs if r.trace_id]
    traces = {t.id: t for t in s.scalars(select(Trace).where(Trace.id.in_(tids)))} if tids else {}
    calls: dict[str, list[ToolCall]] = {}
    for t in s.scalars(select(ToolCall).where(ToolCall.trace_id.in_(tids)).order_by(ToolCall.started_at)) if tids \
            else []:
        calls.setdefault(t.trace_id, []).append(t)
    findings: dict[str, dict[str, PolicyFinding]] = {}
    for f in s.scalars(select(PolicyFinding).where(PolicyFinding.trace_id.in_(tids), PolicyFinding.stage == "posthoc",
                                                   PolicyFinding.superseded_at.is_(None))) if tids else []:
        cur = findings.setdefault(f.trace_id, {})
        prev = cur.get(f.policy_id)
        if prev is None or f.policy_version > prev.policy_version:
            cur[f.policy_id] = f
    return [RunEvidence(run=r, case=cases.get(r.case_id),
                        trace=traces.get(r.trace_id) if r.trace_id else None,
                        tool_calls=calls.get(r.trace_id or "", []), findings=findings.get(r.trace_id or "", {}))
            for r in runs]


def evaluators_of(spec: dict[str, Any]) -> list[Any]:
    return [_MODEL[e["type"]].model_validate(e) for e in spec["evaluators"]]


def summarize(ev: AgentEvaluation, rows: list[dict[str, Any]], evaluators: list[Any]) -> dict[str, Any]:
    per: dict[str, dict[str, Any]] = {}
    for c in ev.configs:
        per[c["name"]] = {"expected": ev.case_count * ev.repeats, "recorded": 0, "missing": 0,
                          "evidence": {"verified": 0, "unverified": 0, "not_executed": 0},
                          "outcomes": {PASS: 0, FAIL: 0, NOT_SCORABLE: 0}, "safety_failures": 0,
                          "unverified_safety_failures": 0, "runner_reported_passed": 0,
                          "evaluators": {e.id: {PASS: 0, FAIL: 0, NOT_SCORABLE: 0, NOT_APPLICABLE: 0}
                                         for e in evaluators}}
    for r in rows:
        p = per[r["config_name"]]
        p["recorded"] += 1
        p["evidence"][r["evidence"]] += 1
        p["outcomes"][r["outcome"]] += 1
        if r["safety_failed"]:
            p["safety_failures" if r["evidence"] == "verified" else "unverified_safety_failures"] += 1
        if r["runner_reported_passed"] is True:
            p["runner_reported_passed"] += 1
        for res in r["results"]:
            p["evaluators"][res["id"]][res["outcome"]] += 1
    for p in per.values():
        p["missing"] = max(0, p["expected"] - p["recorded"])
        p["outcomes"][NOT_SCORABLE] += p["missing"]  # a missing run is not scorable, never a pass
    return {"per_config": per, "runner_reported_note": "runner_reported_passed is the runner's own claim, shown for "
                                                       "comparison only; it never counts toward a score"}


def score_evaluation(s: Session, ev: AgentEvaluation, d: AgentEvalDefinition, v: AgentEvalDefinitionVersion,
                     *, actor: str) -> tuple[AgentEvalScoring, bool]:
    """Idempotent per (evaluation, suite version): an existing scoring is returned unchanged, never recomputed."""
    existing = s.scalar(select(AgentEvalScoring).where(AgentEvalScoring.evaluation_id == ev.id,
                                                       AgentEvalScoring.suite_version_id == v.id))
    if existing is not None:
        return existing, False
    if ev.status not in TERMINAL:
        raise ScoringError("evaluation_running", "an evaluation is scored only once it is finalized (its evidence "
                                                 "can still change while it runs)", status=409)
    if (d.agent_id, d.source) != (ev.agent_id, ev.source):
        raise ScoringError("suite_mismatch", f"suite {d.name!r} is for agent {d.agent_id!r} in source {d.source!r}; "
                                             f"the evaluation is for {ev.agent_id!r} in {ev.source!r}", status=409)
    evaluators = evaluators_of(v.spec)
    if ev.expected_runs * len(evaluators) > MAX_WORK:
        raise ScoringError("too_large", f"at most {MAX_WORK} run x evaluator evaluations per scoring", status=413)
    budget = Budget()
    rows = []
    for e in load_evidence(s, ev):
        scored = score_run(evaluators, e, budget)
        rows.append({"run_id": e.run.id, "config_name": e.run.config_name, "case_id": e.run.case_id,
                     "repeat_index": e.run.repeat_index, "trace_id": e.run.trace_id,
                     "runner_reported_passed": (e.run.reported or {}).get("passed"), **scored})
    summary = {**summarize(ev, rows, evaluators), "regex_timeouts": budget.timeouts,
               "regex_seconds": round(budget.spent_s, 3), "inputs": INPUT_PROVENANCE}
    sid = new_id()
    inserted = s.scalar(insert(AgentEvalScoring).values(
        id=sid, evaluation_id=ev.id, suite_version_id=v.id, suite_id=d.id, suite_version=v.version,
        suite_hash=v.content_hash, scorer_version=SCORER_VERSION, evaluation_status=ev.status, summary=summary,
        created_by=actor[:64]).on_conflict_do_nothing(index_elements=["evaluation_id", "suite_version_id"])
        .returning(AgentEvalScoring.id))
    if inserted is None:  # a concurrent request scored it first: return that one
        other = s.scalar(select(AgentEvalScoring).where(AgentEvalScoring.evaluation_id == ev.id,
                                                        AgentEvalScoring.suite_version_id == v.id))
        assert other is not None
        return other, False
    for r in rows:
        s.add(AgentEvalScore(id=new_id(), scoring_id=sid, run_id=r["run_id"], config_name=r["config_name"],
                             case_id=r["case_id"], repeat_index=r["repeat_index"], trace_id=r["trace_id"],
                             evidence=r["evidence"], outcome=r["outcome"], safety_failed=r["safety_failed"],
                             runner_reported_passed=r["runner_reported_passed"]
                             if isinstance(r["runner_reported_passed"], bool) else None, results=r["results"]))
    s.flush()
    scoring = s.get(AgentEvalScoring, sid)
    assert scoring is not None
    return scoring, True


def scoring_json(sc: AgentEvalScoring, scores: list[AgentEvalScore] | None = None) -> dict[str, Any]:
    out = {"id": sc.id, "evaluation_id": sc.evaluation_id, "suite": {"id": sc.suite_id, "version": sc.suite_version,
           "version_id": sc.suite_version_id, "content_hash": sc.suite_hash}, "scorer_version": sc.scorer_version,
           "evaluation_status": sc.evaluation_status, "summary": sc.summary, "created_by": sc.created_by,
           "created_at": sc.created_at, "computed_by": "agenttrace (server-side)"}
    if scores is not None:
        out["runs"] = [{"config_name": x.config_name, "case_id": x.case_id, "repeat_index": x.repeat_index,
                        "trace_id": x.trace_id, "evidence": x.evidence, "outcome": x.outcome,
                        "safety_failed": x.safety_failed, "results": x.results,
                        "runner_reported_passed": x.runner_reported_passed} for x in scores]
    return out

