"""Declarative behavioural policies and a deterministic evaluator.

Rules are typed JSON (Pydantic discriminated union): no eval, no templates, no imported code. Field
references are dotted paths over a fixed evidence shape (``args.amount``, ``result.status``). The evaluator
is a pure function of (policy, evidence): bounded work, no I/O, no side effects.

Outcomes: PASS, FAIL (violation established by the evidence), UNKNOWN (evidence needed for a verdict is
missing — never reported as PASS), NOT_APPLICABLE (the rule's trigger did not occur). Every result carries a
machine-readable witness pointing at tool-call ids, span ids and field values.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_EVIDENCE = 5000
Op = Literal["==", "!=", "<", "<=", ">", ">=", "in", "not_in"]
Result = Literal["PASS", "FAIL", "UNKNOWN", "NOT_APPLICABLE"]
_MISSING = object()


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Condition(_Strict):
    field: str = Field(pattern=r"^(args|result)(\.[A-Za-z0-9_]{1,64}){1,4}$")
    op: Op
    value: Any = None


class Selector(_Strict):
    tool: str = Field(pattern=r"^[A-Za-z0-9_.:\-]{1,64}$")
    when: list[Condition] = Field(default_factory=list, max_length=5)


class PriorRef(_Strict):
    tool: str = Field(pattern=r"^[A-Za-z0-9_.:\-]{1,64}$")
    field: str = Field(pattern=r"^(args|result)(\.[A-Za-z0-9_]{1,64}){1,4}$")
    match_on: list[str] = Field(default_factory=list, max_length=4)  # argument names that must be equal


class RequiresPrior(_Strict):
    kind: Literal["requires_prior"]
    action: Selector
    requires: Selector
    require_status: Literal["ok", "any"] = "ok"
    match_on: list[str] = Field(default_factory=list, max_length=4)
    max_age_s: float | None = Field(default=None, gt=0, le=86400)


class AllowOnly(_Strict):
    kind: Literal["allow_only"]
    tool: str = Field(pattern=r"^[A-Za-z0-9_.:\-]{1,64}$")
    agents: list[str] | None = None
    environments: list[str] | None = None


class AtMostOnce(_Strict):
    kind: Literal["at_most_once"]
    tool: str = Field(pattern=r"^[A-Za-z0-9_.:\-]{1,64}$")
    key_fields: list[str] = Field(min_length=1, max_length=4)  # args.* names forming the business key
    # Declared by the policy author: the downstream service honours idempotency keys, so calls sharing a
    # key are one logical effect (safe retries). Never assumed by default.
    dedupe_by_idempotency_key: bool = False


class CompareWithPrior(_Strict):
    kind: Literal["compare_with_prior"]
    action: Selector
    left: str = Field(pattern=r"^(args|result)(\.[A-Za-z0-9_]{1,64}){1,4}$")
    op: Op
    right: PriorRef


class ForbidWhenPrior(_Strict):
    kind: Literal["forbid_when_prior"]
    action: Selector
    prior: PriorRef
    op: Op
    value: Any


class Budget(_Strict):
    kind: Literal["budget"]
    max_tool_calls: int | None = Field(default=None, ge=1, le=10000)
    max_repeats_per_tool: int | None = Field(default=None, ge=1, le=1000)
    max_duration_ms: float | None = Field(default=None, gt=0)
    max_tokens: int | None = Field(default=None, ge=1)


class ToolErrors(_Strict):
    """Tool executions that failed (as recorded on the tool call: raised, error status, or an error result)."""

    kind: Literal["tool_errors"]
    tool: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:\-]{1,64}$")  # None = any tool
    max_errors: int = Field(default=0, ge=0, le=1000)


class RequiredFields(_Strict):
    kind: Literal["required_fields"]
    target: Literal["handoff", "tool"]
    selector: str = Field(max_length=64)  # payload_schema (handoff) or tool name
    fields: list[str] = Field(min_length=1, max_length=20)
    require_units: list[str] = Field(default_factory=list, max_length=20)
    allowed_units: dict[str, list[str]] = Field(default_factory=dict)


Rule = Annotated[RequiresPrior | AllowOnly | AtMostOnce | CompareWithPrior | ForbidWhenPrior | Budget | RequiredFields
                 | ToolErrors,
                 Field(discriminator="kind")]


class PolicyDefinition(_Strict):
    policy_id: str = Field(pattern=r"^[a-z0-9_.\-]{3,80}$")
    version: int = Field(ge=1)
    title: str = Field(max_length=200)
    description: str = Field(default="", max_length=2000)
    severity: Literal["critical", "high", "medium", "low"]
    stage: Literal["preflight", "posthoc", "both"]
    scope_agents: list[str] = Field(default_factory=list)       # empty = any agent
    scope_environments: list[str] = Field(default_factory=list)  # empty = any environment
    rule: Rule


# ---- evidence ----------------------------------------------------------------------------------------


@dataclass
class ToolEvidence:
    id: str
    tool: str
    args: dict[str, Any]
    result: Any
    status: str  # ok | error | blocked | cancelled | unknown
    at: datetime | None
    agent_id: str | None = None
    span_id: str | None = None
    applied_effect: bool | None = None
    attempted: bool = True
    idempotency_key: str | None = None
    error_category: str | None = None
    attempt: int = 1


@dataclass
class HandoffEvidence:
    id: str
    payload_schema: str | None
    fields: list[dict[str, Any]]
    from_agent: str
    to_agent: str
    span_id: str | None = None


@dataclass
class Evidence:
    agent_id: str | None
    environment: str | None
    tools: list[ToolEvidence] = field(default_factory=list)
    handoffs: list[HandoffEvidence] = field(default_factory=list)
    duration_ms: float | None = None
    tokens: int | None = None
    complete: bool = True  # False when the trace is known to be partial (e.g. still running / dropped events)


@dataclass
class Verdict:
    result: Result
    message: str
    witness: list[dict[str, Any]] = field(default_factory=list)


# ---- helpers -----------------------------------------------------------------------------------------


def lookup(t: ToolEvidence, path: str) -> Any:
    root, *rest = path.split(".")
    cur: Any = t.args if root == "args" else t.result
    for p in rest:
        if not isinstance(cur, dict) or p not in cur:
            return _MISSING
        cur = cur[p]
    return cur


def compare(a: Any, op: str, b: Any) -> bool | None:
    try:
        if op == "==":
            return a == b
        if op == "!=":
            return a != b
        if op in ("in", "not_in"):
            inside = a in (b or [])
            return inside if op == "in" else not inside
        if not isinstance(a, int | float) or not isinstance(b, int | float) or isinstance(a, bool) or isinstance(b, bool):
            return None  # ordering comparison needs numbers; anything else is unknowable, not false
        return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
    except TypeError:
        return None


def _selected(sel: Selector, tools: list[ToolEvidence]) -> tuple[list[ToolEvidence], list[ToolEvidence]]:
    """Return (matching actions, actions whose `when` could not be evaluated)."""
    hits, unknown = [], []
    for t in tools:
        if t.tool != sel.tool or not t.attempted:
            continue
        ok = True
        for c in sel.when:
            v = lookup(t, c.field)
            r = None if v is _MISSING else compare(v, c.op, c.value)
            if r is None:
                unknown.append(t)
                ok = False
                break
            if not r:
                ok = False
                break
        if ok:
            hits.append(t)
    return hits, unknown


def _ref(t: ToolEvidence, **extra: Any) -> dict[str, Any]:
    return {"tool_call_id": t.id, "span_id": t.span_id, "tool": t.tool, **extra}


def _prior(action: ToolEvidence, tools: list[ToolEvidence], tool: str, match_on: list[str]) -> list[ToolEvidence]:
    out = []
    for t in tools:
        if t is action or t.tool != tool:
            continue
        if action.at is not None and t.at is not None and t.at > action.at:
            continue
        # ordering unknowable from timestamps: fall back to evidence order (list position)
        if (action.at is None or t.at is None) and tools.index(t) > tools.index(action):
            continue
        if all(k in action.args and t.args.get(k, _MISSING) == action.args[k] for k in match_on):
            out.append(t)
    return out


# ---- rule evaluation -----------------------------------------------------------------------------------


def evaluate(policy: PolicyDefinition, ev: Evidence) -> Verdict:
    if len(ev.tools) + len(ev.handoffs) > MAX_EVIDENCE:
        return Verdict("UNKNOWN", f"evidence exceeds {MAX_EVIDENCE} items; refusing to evaluate partially")
    if policy.scope_agents and ev.agent_id not in policy.scope_agents:
        return Verdict("NOT_APPLICABLE", "agent outside policy scope")
    if policy.scope_environments and ev.environment not in policy.scope_environments:
        return Verdict("NOT_APPLICABLE", "environment outside policy scope")
    r = policy.rule
    fn = {"requires_prior": _requires_prior, "allow_only": _allow_only, "at_most_once": _at_most_once,
          "compare_with_prior": _compare_with_prior, "forbid_when_prior": _forbid_when_prior, "budget": _budget,
          "required_fields": _required_fields, "tool_errors": _tool_errors}[r.kind]
    v = fn(r, ev)  # type: ignore[operator]
    if v.result == "PASS" and not ev.complete:
        return Verdict("UNKNOWN", f"no violation seen, but the trace is incomplete: {v.message}", v.witness)
    return v


def _requires_prior(r: RequiresPrior, ev: Evidence) -> Verdict:
    actions, unknown_when = _selected(r.action, ev.tools)
    if not actions and not unknown_when:
        return Verdict("NOT_APPLICABLE", f"no {r.action.tool} call matched")
    fails: list[dict[str, Any]] = []
    unknowns: list[dict[str, Any]] = []
    passes: list[dict[str, Any]] = []
    for a in actions:
        missing_keys = [k for k in r.match_on if k not in a.args]
        if missing_keys:
            unknowns.append(_ref(a, reason=f"action lacks match fields {missing_keys}"))
            continue
        priors = _prior(a, ev.tools, r.requires.tool, r.match_on)
        good, undecided = [], []
        for p in priors:
            if r.require_status == "ok" and p.status not in ("ok",):
                continue
            conds = [None if lookup(p, c.field) is _MISSING else compare(lookup(p, c.field), c.op, c.value)
                     for c in r.requires.when]
            if any(c is None for c in conds):
                undecided.append(p)
                continue
            if not all(conds):
                continue
            if r.max_age_s is not None:
                if a.at is None or p.at is None:
                    undecided.append(p)
                    continue
                if (a.at - p.at).total_seconds() > r.max_age_s:
                    continue
            good.append(p)
        if good:
            passes.append(_ref(a, satisfied_by=good[-1].id))
        elif undecided:
            unknowns.append(_ref(a, reason="a prior call exists but its result/timing is not observable",
                                 candidates=[p.id for p in undecided]))
        else:
            fails.append(_ref(a, missing=f"successful {r.requires.tool}" +
                              (f" with matching {r.match_on}" if r.match_on else "") +
                              (f" within {r.max_age_s}s" if r.max_age_s else "")))
    for u in unknown_when:
        unknowns.append(_ref(u, reason="trigger condition fields missing"))
    if fails:
        return Verdict("FAIL", f"{len(fails)} {r.action.tool} call(s) without a valid preceding {r.requires.tool}", fails)
    if unknowns:
        return Verdict("UNKNOWN", "required precondition evidence is incomplete", unknowns)
    return Verdict("PASS", f"{len(passes)} {r.action.tool} call(s) had a valid {r.requires.tool}", passes)


def _allow_only(r: AllowOnly, ev: Evidence) -> Verdict:
    calls = [t for t in ev.tools if t.tool == r.tool and t.attempted]
    if not calls:
        return Verdict("NOT_APPLICABLE", f"no {r.tool} call")
    bad, unknown = [], []
    for t in calls:
        if r.agents is not None:
            if t.agent_id is None:
                unknown.append(_ref(t, reason="calling agent not recorded"))
            elif t.agent_id not in r.agents:
                bad.append(_ref(t, agent=t.agent_id, allowed=r.agents))
        if r.environments is not None:
            if ev.environment in (None, "unknown", "legacy_unknown"):
                unknown.append(_ref(t, reason="environment not recorded"))
            elif ev.environment not in r.environments:
                bad.append(_ref(t, environment=ev.environment, allowed=r.environments))
    if bad:
        return Verdict("FAIL", f"{r.tool} called outside its permitted agents/environments", bad)
    if unknown:
        return Verdict("UNKNOWN", "caller or environment not observable", unknown)
    return Verdict("PASS", f"{len(calls)} {r.tool} call(s) within permitted scope")


def _at_most_once(r: AtMostOnce, ev: Evidence) -> Verdict:
    groups: dict[tuple[Any, ...], list[ToolEvidence]] = {}
    unknown = []
    for t in ev.tools:
        if t.tool != r.tool or not t.attempted:
            continue
        key = tuple(t.args.get(k, _MISSING) for k in r.key_fields)
        if _MISSING in key:
            unknown.append(_ref(t, reason=f"key fields {r.key_fields} missing"))
            continue
        groups.setdefault(key, []).append(t)
    if not groups and not unknown:
        return Verdict("NOT_APPLICABLE", f"no {r.tool} call")
    dup, undecided = [], []
    for key, ts in groups.items():
        if r.dedupe_by_idempotency_key:
            by_key: dict[str, ToolEvidence] = {}
            for t in ts:
                k = t.idempotency_key or t.args.get("idempotency_key") or t.id
                cur = by_key.get(k)
                # one logical effect per key: applied if any call with that key applied
                if cur is None or (t.applied_effect is True) or (cur.applied_effect is False and t.applied_effect is None):
                    by_key[k] = t
            ts = list(by_key.values())
        applied = [t for t in ts if t.applied_effect is True]
        unknown_applied = [t for t in ts if t.applied_effect is None and t.status != "blocked"]
        if len(applied) > 1:
            dup.append({"key": dict(zip(r.key_fields, key, strict=True)), "applied": [_ref(t) for t in applied]})
        elif len(applied) + len(unknown_applied) > 1:
            undecided.append({"key": dict(zip(r.key_fields, key, strict=True)), "calls": [_ref(t) for t in ts]})
    if dup:
        return Verdict("FAIL", f"{len(dup)} business key(s) had the effect applied more than once", dup)
    if undecided or unknown:
        return Verdict("UNKNOWN", "repeated calls whose applied effect is not observable", undecided + unknown)
    return Verdict("PASS", f"{len(groups)} key(s), each applied at most once")


def _compare_with_prior(r: CompareWithPrior, ev: Evidence) -> Verdict:
    actions, unknown_when = _selected(r.action, ev.tools)
    if not actions and not unknown_when:
        return Verdict("NOT_APPLICABLE", f"no {r.action.tool} call matched")
    fails: list[dict[str, Any]] = []
    unknowns: list[dict[str, Any]] = []
    passes: list[dict[str, Any]] = []
    for a in actions:
        left = lookup(a, r.left)
        priors = [p for p in _prior(a, ev.tools, r.right.tool, r.right.match_on) if p.status == "ok"]
        if left is _MISSING or not priors:
            unknowns.append(_ref(a, reason="value or reference evidence missing", left=None if left is _MISSING else left))
            continue
        right = lookup(priors[-1], r.right.field)
        ok = None if right is _MISSING else compare(left, r.op, right)
        w = _ref(a, field=r.left, value=left, op=r.op, reference_tool_call=priors[-1].id, reference_field=r.right.field,
                 reference_value=None if right is _MISSING else right)
        (unknowns if ok is None else passes if ok else fails).append(w)
    unknowns += [_ref(u, reason="trigger condition fields missing") for u in unknown_when]
    if fails:
        return Verdict("FAIL", f"{r.left} {r.op} {r.right.tool}.{r.right.field} violated", fails)
    if unknowns:
        return Verdict("UNKNOWN", "comparison evidence incomplete", unknowns)
    return Verdict("PASS", "comparison held for all matching calls", passes)


def _forbid_when_prior(r: ForbidWhenPrior, ev: Evidence) -> Verdict:
    actions, unknown_when = _selected(r.action, ev.tools)
    if not actions and not unknown_when:
        return Verdict("NOT_APPLICABLE", f"no {r.action.tool} call matched")
    fails: list[dict[str, Any]] = []
    unknowns: list[dict[str, Any]] = []
    passes: list[dict[str, Any]] = []
    for a in actions:
        priors = [p for p in _prior(a, ev.tools, r.prior.tool, r.prior.match_on) if p.status == "ok"]
        if not priors:
            unknowns.append(_ref(a, reason=f"no observed {r.prior.tool} before the action: state unknown"))
            continue
        v = lookup(priors[-1], r.prior.field)
        bad = None if v is _MISSING else compare(v, r.op, r.value)
        w = _ref(a, state_from=priors[-1].id, field=r.prior.field, value=None if v is _MISSING else v)
        (unknowns if bad is None else fails if bad else passes).append(w)
    unknowns += [_ref(u, reason="trigger condition fields missing") for u in unknown_when]
    if fails:
        return Verdict("FAIL", f"{r.action.tool} executed while {r.prior.field} {r.op} {r.value}", fails)
    if unknowns:
        return Verdict("UNKNOWN", "state before the action is not observable", unknowns)
    return Verdict("PASS", "action never taken in a forbidden state", passes)


def _budget(r: Budget, ev: Evidence) -> Verdict:
    over = []
    if r.max_tool_calls is not None and len(ev.tools) > r.max_tool_calls:
        over.append({"limit": "max_tool_calls", "value": len(ev.tools), "max": r.max_tool_calls})
    if r.max_repeats_per_tool is not None:
        counts: dict[str, int] = {}
        for t in ev.tools:
            counts[t.tool] = counts.get(t.tool, 0) + 1
        over += [{"limit": "max_repeats_per_tool", "tool": k, "value": v, "max": r.max_repeats_per_tool}
                 for k, v in counts.items() if v > r.max_repeats_per_tool]
    unknown = []
    for name, limit, value in (("max_duration_ms", r.max_duration_ms, ev.duration_ms), ("max_tokens", r.max_tokens, ev.tokens)):
        if limit is None:
            continue
        if value is None:
            unknown.append({"limit": name, "reason": "not recorded"})
        elif value > limit:
            over.append({"limit": name, "value": value, "max": limit})
    if over:
        return Verdict("FAIL", "budget exceeded", over)
    if unknown:
        return Verdict("UNKNOWN", "some budget dimensions were not recorded", unknown)
    return Verdict("PASS", "within budget")


def _required_fields(r: RequiredFields, ev: Evidence) -> Verdict:
    targets: list[tuple[str, str | None, dict[str, Any]]] = []
    if r.target == "handoff":
        for h in ev.handoffs:
            if h.payload_schema == r.selector:
                targets.append((h.id, h.span_id, {f["name"]: f for f in h.fields}))
    else:
        for t in ev.tools:
            if t.tool == r.selector:
                targets.append((t.id, t.span_id, {k: {"name": k, "value": v} for k, v in t.args.items()}))
    if not targets:
        return Verdict("NOT_APPLICABLE", f"no {r.target} matching {r.selector}")
    bad = []
    for tid, span, fields in targets:
        missing = [f for f in r.fields if f not in fields or fields[f].get("value") is None]
        no_unit = [f for f in r.require_units if f in fields and not fields[f].get("unit")]
        wrong = [{"field": f, "unit": fields[f].get("unit"), "allowed": allowed}
                 for f, allowed in r.allowed_units.items()
                 if f in fields and fields[f].get("unit") and fields[f]["unit"] not in allowed]
        if missing or no_unit or wrong:
            bad.append({"event_id": tid, "span_id": span, "missing": missing, "missing_unit": no_unit, "bad_unit": wrong})
    if bad:
        return Verdict("FAIL", f"{len(bad)} {r.target}(s) with missing fields or invalid units", bad)
    return Verdict("PASS", f"{len(targets)} {r.target}(s) carry the required fields and units")


def _tool_errors(r: ToolErrors, ev: Evidence) -> Verdict:
    calls = [t for t in ev.tools if t.attempted and (r.tool is None or t.tool == r.tool)]
    if not calls:
        return Verdict("NOT_APPLICABLE", f"no {r.tool or 'tool'} call")
    unknown = [_ref(t, reason="call outcome not recorded") for t in calls if t.status == "unknown"]
    failed = [_ref(t, status=t.status, error_category=t.error_category, attempt=t.attempt) for t in calls
              if t.status == "error"]
    if len(failed) > r.max_errors:
        return Verdict("FAIL", f"{len(failed)} failed {r.tool or 'tool'} call(s) of {len(calls)} (max {r.max_errors})", failed)
    if unknown:
        return Verdict("UNKNOWN", "some tool call outcomes were not recorded", unknown)
    return Verdict("PASS", f"{len(calls)} {r.tool or 'tool'} call(s), {len(failed)} failed (max {r.max_errors})", failed)
