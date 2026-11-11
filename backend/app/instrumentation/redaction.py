"""Redaction and size-limiting for anything stored as a preview.

Previews are for humans debugging traces. They are *never* the source of truth for an
agent's behaviour and are always truncated, so storage stays bounded and secrets that leak
into prompts or tool results do not get persisted verbatim.
"""

from __future__ import annotations

import json
import re
from typing import Any

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)\b(bearer)\s+[a-z0-9._\-]{12,}"), r"\1 [REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (
        re.compile(r"(?i)\b(password|passwd|secret|api[_-]?key|token)\b(\s*[:=]\s*)(\"?)[^\s\"',}]{4,}"),
        r"\1\2\3[REDACTED]",
    ),
    (re.compile(r"postgres(ql)?(\+\w+)?://[^:\s]+:[^@\s]+@"), "postgresql://[REDACTED]@"),
]

SENSITIVE_KEYS = {"password", "secret", "api_key", "apikey", "token", "authorization", "access_token"}


def redact_text(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact_obj(value: Any, depth: int = 0) -> Any:
    """Recursively redact sensitive keys and string contents."""
    if depth > 8:
        return "[MAX_DEPTH]"
    if isinstance(value, dict):
        return {
            k: ("[REDACTED]" if str(k).lower() in SENSITIVE_KEYS else redact_obj(v, depth + 1))
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [redact_obj(v, depth + 1) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def to_preview(value: Any, limit: int) -> str | None:
    """Serialise, redact and truncate a value into a bounded preview string."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(redact_obj(value), default=str, ensure_ascii=False)
        except (TypeError, ValueError):
            text = repr(value)
    text = redact_text(text)
    if len(text) > limit:
        omitted = len(text) - limit
        text = f"{text[:limit]}… [truncated {omitted} chars]"
    return text


def bound_attributes(attrs: dict[str, Any], max_chars: int = 8000) -> dict[str, Any]:
    """Redact attributes and keep their serialised size bounded."""
    clean = redact_obj(attrs)
    encoded = json.dumps(clean, default=str)
    if len(encoded) <= max_chars:
        return json.loads(encoded)
    # Too large: keep scalar fields, summarise containers.
    reduced: dict[str, Any] = {}
    for key, val in clean.items():
        if isinstance(val, str | int | float | bool) or val is None:
            reduced[key] = val if not isinstance(val, str) else val[:500]
        else:
            reduced[key] = f"[omitted: {type(val).__name__} too large]"
    reduced["_truncated"] = True
    return reduced
