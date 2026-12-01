"""Shared command-line handling for the onboarding examples: endpoint, key file, agent id and source.

The key is read from a file (never from the command line or an environment variable, which leak into shell
history and process listings). The file must be private (mode 0600) and the key must be a source-bound SDK key for
the source you pass: AgentTrace refuses events for any other source.
"""

from __future__ import annotations

import argparse
import os
import re
import stat
import sys
from pathlib import Path

from agenttrace_sdk import DeliveryReport, V3Client

ID = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,63}$")


def parser(description: str) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=description)
    ap.add_argument("--endpoint", default=os.environ.get("AGENTTRACE_ENDPOINT", "http://127.0.0.1:8000"))
    ap.add_argument("--api-key-file", type=Path, required=True, help="a source-bound SDK key, in a 0600 file")
    ap.add_argument("--agent-id", required=True)
    ap.add_argument("--source", required=True)
    return ap


def read_key(path: Path) -> str:
    try:
        st = path.stat()
    except OSError as exc:
        raise SystemExit(f"error: cannot read the key file {path}: {exc.strerror}") from None
    if os.name == "posix" and st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise SystemExit(f"error: {path} is readable by other users; run: chmod 600 {path}")
    key = path.read_text().strip()
    if not key or any(c.isspace() for c in key):
        raise SystemExit(f"error: {path} does not contain a single API key")
    return key


def client(a: argparse.Namespace) -> V3Client:
    for name, v in (("--agent-id", a.agent_id), ("--source", a.source)):
        if not ID.match(v):
            raise SystemExit(f"error: {name} must be lowercase letters, digits and . _ : - (got {v!r})")
    return V3Client(endpoint=a.endpoint, agent_id=a.agent_id, source=a.source, api_key=read_key(a.api_key_file))


def report(rep: DeliveryReport, trace_id: str | None, a: argparse.Namespace) -> int:
    """Print what happened and how to verify it; non-zero if anything was not delivered."""
    if rep.complete and not rep.errors:
        print(f"delivered: trace {trace_id} ({rep.batches_sent} batch(es) accepted)")
        print(f"verify:    in the AgentTrace UI, Get started (agent {a.agent_id!r}, source {a.source!r}) or "
              f"Run explorer -> /runs/{trace_id}")
        return 0
    print(f"NOT delivered completely: {rep.batches_failed} failed batch(es), {rep.rejected_events} rejected event(s)",
          file=sys.stderr)
    for e in rep.errors[:5]:
        print(f"  {e}", file=sys.stderr)
    print("check: the endpoint, that the key is an SDK key bound to this source (and agent), and that it is not "
          "expired or revoked", file=sys.stderr)
    return 1
