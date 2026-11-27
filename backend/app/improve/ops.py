"""I2: the improvement surface (what an agent's operator allows to change) and typed change operations.

A **surface** (``agenttrace.surface/v1``) is a versioned, immutable definition (kind ``surface`` in the E4/E5
definitions store). It declares each changeable setting: type, bounds, dimension, risk, its default (used when the
baseline configuration doesn't set it), and, for template strings, the placeholders the agent fills in (for
example, the ReAct agent formats ``system_prompt`` with ``system_time``).

A candidate is the baseline's settings plus typed operations. Nothing else can change: no new keys, no code, no
files.

* ``set_setting {path, value}``: replace one declared setting with a valid value;
* ``append_instruction {path, text}``: append text to a declared string setting.

``apply`` is a pure function. The customer-side runner re-implements it in I3 and must reach the same candidate
hash.
"""

from __future__ import annotations

import re
import string
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.v3.scoring import ScoringError

PATH = r"^[a-z_][a-z0-9_]{0,63}$"
MAX_TEXT = 20_000
MAX_APPEND = 1_500


class SurfaceSetting(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(pattern=PATH)
    type: Literal["string", "integer", "number", "boolean", "enum"]
    dimension: Literal["prompt", "model", "tool_config", "retrieval", "workflow"]
    risk: Literal["low", "medium", "high"] = "medium"
    description: str = Field(default="", max_length=500)
    default: Any = None
    max_length: int | None = Field(default=None, ge=1, le=MAX_TEXT)
    min: float | None = None
    max: float | None = None
    values: list[Annotated[str, Field(max_length=200)]] | None = Field(default=None, max_length=50)
    placeholders: list[Annotated[str, Field(pattern=r"^[a-z_][a-z0-9_]{0,31}$")]] | None = None  # template strings

    @model_validator(mode="after")
    def _shape(self) -> SurfaceSetting:
        if self.type == "enum" and not self.values:
            raise ValueError("an enum setting needs values")
        if self.type != "enum" and self.values is not None:
            raise ValueError("values are only for enum settings")
        if self.type == "string" and self.max_length is None:
            raise ValueError("a string setting needs max_length")
        if self.placeholders is not None and self.type != "string":
            raise ValueError("placeholders are only for string settings")
        if self.type not in ("integer", "number") and (self.min is not None or self.max is not None):
            raise ValueError("min/max are only for numeric settings")
        if self.default is not None and check_value(self, self.default):
            raise ValueError(f"default: {check_value(self, self.default)}")
        return self


class SurfaceSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_: Literal["agenttrace.surface/v1"] = Field(alias="schema")
    entrypoint: str = Field(min_length=1, max_length=64)
    settings: list[SurfaceSetting] = Field(min_length=1, max_length=50)
    max_ops_per_candidate: int = Field(default=3, ge=1, le=10)

    @model_validator(mode="after")
    def _unique(self) -> SurfaceSpec:
        paths = [s.path for s in self.settings]
        if len(paths) != len(set(paths)):
            raise ValueError("setting paths must be unique")
        return self


def validate_surface(spec: Any) -> dict[str, Any]:
    try:
        s = SurfaceSpec.model_validate(spec)
    except ValidationError as exc:
        raise ScoringError("invalid_surface", "the surface specification is invalid",
                           details=[{"loc": ".".join(map(str, e["loc"])), "error": e["msg"]}
                                    for e in exc.errors(include_url=False)][:20]) from exc
    return s.model_dump(mode="json", by_alias=True)


# ---- operations -------------------------------------------------------------------------------------------------

class SetSetting(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["set_setting"]
    path: str = Field(pattern=PATH)
    value: Any


class AppendInstruction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["append_instruction"]
    path: str = Field(pattern=PATH)
    text: str = Field(min_length=1, max_length=MAX_APPEND)


Op = Annotated[SetSetting | AppendInstruction, Field(discriminator="op")]


class OpList(BaseModel):
    ops: list[Op] = Field(min_length=1, max_length=10)


def template_problem(s: SurfaceSetting, text: str) -> str | None:
    """For a template string: every ``{field}`` must be a declared placeholder and braces must be balanced."""
    if s.placeholders is None:
        return None
    try:
        fields = [f for _, f, spec, conv in string.Formatter().parse(text) if f is not None]
    except ValueError as exc:
        return f"not a valid template ({exc}); literal braces must be doubled"
    bad = sorted({f for f in fields if f not in s.placeholders})
    return f"unknown template field(s) {bad}; allowed: {s.placeholders}" if bad else None


def check_value(s: SurfaceSetting, v: Any) -> str | None:
    if s.type == "string":
        if not isinstance(v, str):
            return "must be a string"
        if s.max_length is not None and len(v) > s.max_length:
            return f"longer than {s.max_length} characters"
        return template_problem(s, v)
    if s.type == "boolean":
        return None if isinstance(v, bool) else "must be true or false"
    if s.type == "enum":
        return None if v in (s.values or []) else f"must be one of {s.values}"
    if isinstance(v, bool) or not isinstance(v, int | float) or (s.type == "integer" and not isinstance(v, int)):
        return f"must be {'an integer' if s.type == 'integer' else 'a number'}"
    if (s.min is not None and v < s.min) or (s.max is not None and v > s.max):
        return f"must be within [{s.min}, {s.max}]"
    return None


def apply(surface: dict[str, Any], baseline: dict[str, Any], raw_ops: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    """(candidate settings, problems). Pure: the baseline is not modified. Any problem means the candidate is
    invalid; the returned settings are then meaningless."""
    spec = SurfaceSpec.model_validate(surface)
    by_path = {s.path: s for s in spec.settings}
    problems: list[str] = []
    try:
        ops = OpList.model_validate({"ops": raw_ops}).ops
    except ValidationError as exc:
        return dict(baseline), [f"malformed operations: {e['msg']} at {'.'.join(map(str, e['loc']))}"
                                for e in exc.errors(include_url=False)][:10]
    if len(ops) > spec.max_ops_per_candidate:
        problems.append(f"{len(ops)} operations; at most {spec.max_ops_per_candidate} per candidate")
    out = dict(baseline)
    for i, op in enumerate(ops):
        s = by_path.get(op.path)
        if s is None:
            problems.append(f"op {i}: {op.path!r} is not a declared setting of this surface")
            continue
        if isinstance(op, SetSetting):
            if (p := check_value(s, op.value)) is not None:
                problems.append(f"op {i}: {op.path}: {p}")
                continue
            out[op.path] = op.value
        else:
            if s.type != "string":
                problems.append(f"op {i}: append_instruction needs a string setting ({op.path} is {s.type})")
                continue
            current = out.get(op.path, s.default)
            if not isinstance(current, str):
                problems.append(f"op {i}: {op.path} has no current text and the surface declares no default")
                continue
            new = current.rstrip() + "\n\n" + op.text.strip()
            if (p := check_value(s, new)) is not None:
                problems.append(f"op {i}: {op.path}: {p}")
                continue
            out[op.path] = new
    return out, problems


def dimensions(surface: dict[str, Any], raw_ops: list[dict[str, Any]]) -> list[str]:
    by_path = {s["path"]: s for s in surface["settings"]}
    return sorted({by_path[o["path"]]["dimension"] for o in raw_ops if isinstance(o, dict) and o.get("path") in by_path})


def max_risk(surface: dict[str, Any], raw_ops: list[dict[str, Any]]) -> str:
    order = {"low": 0, "medium": 1, "high": 2}
    by_path = {s["path"]: s for s in surface["settings"]}
    risks = [by_path[o["path"]]["risk"] for o in raw_ops if isinstance(o, dict) and o.get("path") in by_path]
    return max(risks, key=lambda r: order[r]) if risks else "high"


_WORD = re.compile(r"[a-z0-9]+")


def tokens(text: str) -> set[str]:
    return set(_WORD.findall(text.lower()))


def jaccard(a: str, b: str) -> float:
    x, y = tokens(a), tokens(b)
    return 1.0 if not x and not y else len(x & y) / len(x | y)
