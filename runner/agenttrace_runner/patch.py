"""I3: apply an approved proposal's typed operations to the local baseline configuration, independently of AgentTrace.

The runner never trusts the candidate settings or hash the server sends. It takes the customer's own baseline
configuration file, the declared surface (``agenttrace.surface/v1``) and the typed operations, recomputes the
candidate here, and refuses to run unless both the baseline hash and the recomputed candidate hash equal the
experiment's pinned hashes.

Operations are data: ``set_setting {path, value}`` and ``append_instruction {path, text}`` on settings the surface
declares. Nothing is imported, evaluated or executed; values are type- and bound-checked; template strings may only
use the placeholders the surface declares (the ReAct agent formats its prompt with ``str.format``, so an unknown
``{field}`` — or attribute access such as ``{system_time.__class__}`` — is refused). This module deliberately
re-implements the server's ``app.improve.ops.apply``; a parity test keeps the two identical.
"""

from __future__ import annotations

import re
import string
from typing import Any

from agenttrace_runner.contract import RunConfig, config_hash

SURFACE_SCHEMA = "agenttrace.surface/v1"
_PATH = re.compile(r"^[a-z_][a-z0-9_]{0,63}$")
MAX_APPEND = 1_500
TYPES = ("string", "integer", "number", "boolean", "enum")


class PatchError(Exception):
    """The patch cannot be applied; nothing may run."""


def _surface(surface: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], int]:
    if not isinstance(surface, dict) or surface.get("schema") != SURFACE_SCHEMA:
        raise PatchError(f"the surface is not {SURFACE_SCHEMA}")
    settings = surface.get("settings")
    if not isinstance(settings, list) or not settings:
        raise PatchError("the surface declares no settings")
    by: dict[str, dict[str, Any]] = {}
    for x in settings:
        if not isinstance(x, dict) or not isinstance(x.get("path"), str) or not _PATH.match(x["path"]) \
                or x.get("type") not in TYPES or x["path"] in by:
            raise PatchError(f"invalid surface setting {x!r:.120}")
        by[x["path"]] = x
    limit = surface.get("max_ops_per_candidate", 3)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 10:
        raise PatchError("invalid max_ops_per_candidate")
    return by, limit


def template_problem(s: dict[str, Any], text: str) -> str | None:
    placeholders = s.get("placeholders")
    if placeholders is None:
        return None
    try:
        fields = [f for _, f, _spec, _conv in string.Formatter().parse(text) if f is not None]
    except ValueError as exc:
        return f"not a valid template ({exc}); literal braces must be doubled"
    bad = sorted({f for f in fields if f not in placeholders})
    return f"unknown template field(s) {bad}; allowed: {placeholders}" if bad else None


def check_value(s: dict[str, Any], v: Any) -> str | None:
    t = s["type"]
    if t == "string":
        if not isinstance(v, str):
            return "must be a string"
        if s.get("max_length") is not None and len(v) > s["max_length"]:
            return f"longer than {s['max_length']} characters"
        return template_problem(s, v)
    if t == "boolean":
        return None if isinstance(v, bool) else "must be true or false"
    if t == "enum":
        return None if v in (s.get("values") or []) else f"must be one of {s.get('values')}"
    if isinstance(v, bool) or not isinstance(v, int | float) or (t == "integer" and not isinstance(v, int)):
        return f"must be {'an integer' if t == 'integer' else 'a number'}"
    lo, hi = s.get("min"), s.get("max")
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        return f"must be within [{lo}, {hi}]"
    return None


def apply(surface: dict[str, Any], baseline: dict[str, Any], ops: list[Any]) -> dict[str, Any]:
    """The candidate settings. Raises PatchError listing every problem; the baseline is never modified."""
    by, limit = _surface(surface)
    if not isinstance(ops, list) or not ops or len(ops) > 10:
        raise PatchError("operations: 1 to 10 required")
    problems: list[str] = []
    if len(ops) > limit:
        problems.append(f"{len(ops)} operations; at most {limit} per candidate")
    out = dict(baseline)
    for i, op in enumerate(ops):
        if not isinstance(op, dict):
            problems.append(f"op {i}: not an object")
            continue
        kind = op.get("op")
        keys = {"set_setting": {"op", "path", "value"}, "append_instruction": {"op", "path", "text"}}.get(str(kind))
        if keys is None or set(op) != keys:
            problems.append(f"op {i}: unsupported or malformed operation {kind!r}")
            continue
        path = op["path"]
        if not isinstance(path, str) or not _PATH.match(path) or path not in by:
            problems.append(f"op {i}: {path!r:.80} is not a declared setting of this surface")
            continue
        s = by[path]
        if kind == "set_setting":
            if (p := check_value(s, op["value"])) is not None:
                problems.append(f"op {i}: {path}: {p}")
                continue
            out[path] = op["value"]
        else:
            text = op["text"]
            if not isinstance(text, str) or not 1 <= len(text) <= MAX_APPEND:
                problems.append(f"op {i}: text must be 1-{MAX_APPEND} characters")
                continue
            if s["type"] != "string":
                problems.append(f"op {i}: append_instruction needs a string setting ({path} is {s['type']})")
                continue
            current = out.get(path, s.get("default"))
            if not isinstance(current, str):
                problems.append(f"op {i}: {path} has no current text and the surface declares no default")
                continue
            new = current.rstrip() + "\n\n" + text.strip()
            if (p := check_value(s, new)) is not None:
                problems.append(f"op {i}: {path}: {p}")
                continue
            out[path] = new
    if problems:
        raise PatchError("; ".join(problems))
    return out


def candidate(surface: dict[str, Any], baseline: RunConfig, ops: list[Any], name: str) -> RunConfig:
    if surface.get("entrypoint") not in (None, baseline.entrypoint):
        raise PatchError(f"the surface is for entrypoint {surface.get('entrypoint')!r}, the baseline runs "
                         f"{baseline.entrypoint!r}")
    return RunConfig(name=name, entrypoint=baseline.entrypoint, settings=apply(surface, baseline.settings, ops))


def verify(surface: dict[str, Any], baseline: RunConfig, ops: list[Any], *, name: str, baseline_hash: str,
           candidate_hash: str) -> RunConfig:
    """Check the local baseline against the pinned hash, recompute the candidate, check its hash."""
    got = config_hash(baseline)
    if got != baseline_hash:
        raise PatchError(f"the local baseline configuration (hash {got[:12]}) is not the experiment's baseline "
                         f"({baseline_hash[:12]})")
    cand = candidate(surface, baseline, ops, name)
    got = config_hash(cand)
    if got != candidate_hash:
        raise PatchError(f"the recomputed candidate (hash {got[:12]}) does not match the experiment's candidate "
                         f"({candidate_hash[:12]}); refusing to run")
    return cand
