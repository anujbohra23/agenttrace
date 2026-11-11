"""ID generation. Trace/span IDs follow the OpenTelemetry hex widths (128/64 bit)."""

from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from typing import Any


def new_id() -> str:
    return uuid.uuid4().hex


def new_trace_id() -> str:
    return secrets.token_hex(16)


def new_span_id() -> str:
    return secrets.token_hex(8)


def stable_hash(obj: Any, length: int = 16) -> str:
    """Deterministic content hash of a JSON-serialisable object (sorted keys)."""
    payload = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode()).hexdigest()[:length]
