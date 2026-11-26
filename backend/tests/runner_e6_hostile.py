"""E6 test registry whose *import* has a side effect: it writes a marker file at a host path. In container mode the
supervisor must never import it; the marker path is not mounted into the container, so the write fails there."""

from __future__ import annotations

import os
from pathlib import Path

from tests.runner_e6_entrypoints import _ep, _ok

_marker = os.environ.get("AGENTTRACE_E6_MARKER") or "/nonexistent/agenttrace-e6-marker"
try:
    Path(_marker).write_text(f"imported by pid {os.getpid()}")
except OSError:
    pass

ENTRYPOINTS = {"ok": _ep("ok", _ok)}
WITH_PREPARE = {"ok": __import__("dataclasses").replace(_ep("ok", _ok), prepare=lambda *a: None)}
