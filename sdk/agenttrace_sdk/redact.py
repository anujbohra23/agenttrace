"""Client-side redaction (applied before anything leaves the process) and size bounds."""

from __future__ import annotations

import json
import re
from typing import Any

_PATTERNS = [
    (re.compile(r"(?i)\b(bearer)\s+[a-z0-9._\-]{12,}"), r"\1 [REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"(?i)\b(password|passwd|secret|api[_-]?key|token)\b(\s*[:=]\s*)(\"?)[^\s\"',}]{4,}"), r"\1\2\3[REDACTED]"),
    (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), "[REDACTED_EMAIL]"),
]
SENSITIVE_KEYS = {"password", "secret", "api_key", "apikey", "token", "authorization", "access_token", "email"}
MAX_CHARS = 4000


def redact(value: Any, depth: int = 0) -> Any:
    if depth > 6:
        return "[MAX_DEPTH]"
    if isinstance(value, dict):
        return {str(k): "[REDACTED]" if str(k).lower() in SENSITIVE_KEYS else redact(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact(v, depth + 1) for v in list(value)[:50]]
    if isinstance(value, str):
        for p, r in _PATTERNS:
            value = p.sub(r, value)
        return value[:MAX_CHARS]
    if isinstance(value, int | float | bool) or value is None:
        return value
    return redact(repr(value), depth + 1)


def bounded(value: Any) -> Any:
    v = redact(value)
    try:
        if len(json.dumps(v, default=str)) > MAX_CHARS:
            return json.dumps(v, default=str)[:MAX_CHARS] + "…"
    except (TypeError, ValueError):
        return str(v)[:MAX_CHARS]
    return v
