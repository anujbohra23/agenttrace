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


_BEARER = re.compile(r"(Bearer\s+)[^\s'\"]+(?:\\n[^\s'\"]+)*", re.IGNORECASE)
_KEY_LIKE = re.compile(r"atk_[A-Za-z0-9_-]{6,}")
_KEY_SHAPE = re.compile(r"^[\x21-\x7e]{1,512}$")  # printable, no whitespace or control characters


def scrub_credentials(text: str, *secrets: str | None) -> str:
    """Remove credentials from an error message before it is recorded or logged: the given secrets (and any part of
    them), any ``Bearer ...`` value (HTTP libraries put the whole header, newlines included, in their errors) and
    anything shaped like an AgentTrace key."""
    out = str(text)
    for sec in secrets:
        if sec:
            for part in {sec, *sec.split()}:
                if len(part) >= 6:
                    out = out.replace(part, "<redacted>").replace(repr(part)[1:-1], "<redacted>")
    out = _BEARER.sub(r"\1<redacted>", out)
    return _KEY_LIKE.sub("atk_<redacted>", out)


def checked_api_key(api_key: str | None) -> str | None:
    """The key without surrounding whitespace (a trailing newline from a key file is common). Raises ValueError,
    without showing the value, if it still contains whitespace or control characters: such a key can never
    authenticate, and HTTP libraries would echo it in their errors."""
    if api_key is None:
        return None
    key = api_key.strip()
    if not key:
        return None
    if not _KEY_SHAPE.match(key):
        raise ValueError("api_key must be a single token without whitespace or control characters (the value is not "
                         "shown); check the key file")
    return key
