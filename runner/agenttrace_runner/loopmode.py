"""I4: execute the approved experiments of one improvement loop on this runner, one at a time.

    agenttrace-runner loop --loop <loop id> --registry ... --baseline-config ... --surface ... \\
        --endpoint ... --api-key-file runner.key [--wait] [--poll-s 30] [--out DIR] [other `experiment` options]

The loop never approves anything, and neither does this command: it lists the loop's experiments (a reduced view, only
for this key's source) and runs each one that a person already approved, through ``agenttrace-runner experiment``
in a child process. So every check of a single experiment applies unchanged: the baseline file's hash, the candidate
recomputed locally from the typed operations, the surface, the dataset hash, the claim, the heartbeat that stops on a
cancellation. CREATED experiments (not approved yet) are never run.

Without ``--wait`` it runs what is approved now and exits; with ``--wait`` it keeps polling until the loop has ended
and nothing approved is left. SIGINT/SIGTERM stop the current child (which finalizes its evaluation as cancelled) and
end the command (exit 130). Exit codes: 0 every experiment it ran concluded (whatever its verdict) or none was
approved; 1 an experiment could not complete; 2 the loop could not be read or the options are invalid; 130 cancelled.
"""

from __future__ import annotations

import argparse
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

FORWARDED_FLAGS_WITH_VALUE = ("--registry", "--baseline-config", "--surface", "--grace-s", "--pass-env", "--isolation",
                              "--container-image", "--container-memory", "--container-cpus", "--container-pids",
                              "--isolation-declared")
FORWARDED_SWITCHES = ("--keep-workdir",)
CONCLUDED = {0, 3, 4}  # the experiment command concluded (PASS, FAIL, INCONCLUSIVE)


def parse(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    ap = argparse.ArgumentParser(prog="agenttrace_runner loop", description="run the approved experiments of an "
                                 "improvement loop (I4), one at a time; never approves anything")
    ap.add_argument("--loop", required=True, help="the loop id (32 hex)")
    ap.add_argument("--endpoint", default="http://127.0.0.1:8000")
    ap.add_argument("--api-key-file", type=Path, required=True,
                    help="runner API key file (mode 0600); read again by every experiment child")
    ap.add_argument("--ca-file", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=None, help="one sub-directory per experiment")
    ap.add_argument("--wait", action="store_true", help="keep polling until the loop has ended")
    ap.add_argument("--poll-s", type=float, default=30.0)
    for f in FORWARDED_FLAGS_WITH_VALUE:
        ap.add_argument(f, action="append" if f == "--pass-env" else "store", default=None)
    for f in FORWARDED_SWITCHES:
        ap.add_argument(f, action="store_true")
    a = ap.parse_args(argv)
    if not re.match(r"^[0-9a-f]{32}$", a.loop):
        ap.error("--loop must be a 32-hex loop id")
    if not (a.registry and a.baseline_config and a.surface):
        ap.error("--registry, --baseline-config and --surface are required (they are checked for every experiment)")
    forwarded: list[str] = []
    for f in FORWARDED_FLAGS_WITH_VALUE:
        v = getattr(a, f[2:].replace("-", "_"))
        for item in (v if isinstance(v, list) else [v] if v is not None else []):
            forwarded += [f, str(item)]
    forwarded += [f for f in FORWARDED_SWITCHES if getattr(a, f[2:].replace("-", "_"))]
    forwarded += ["--endpoint", a.endpoint, "--api-key-file", str(a.api_key_file)]
    if a.ca_file:
        forwarded += ["--ca-file", str(a.ca_file)]
    return a, forwarded


_ID = re.compile(r"[0-9a-f]{32}")
_STATUSES = {"CREATED", "APPROVED", "RUNNING", "COMPLETED", "FAILED", "CANCELLED"}


class MalformedView(ValueError):
    """The loop response is not what AgentTrace sends; nothing from it is used."""


def runnable(view: dict[str, Any], done: set[str]) -> list[str]:
    """APPROVED experiments (and RUNNING ones: a resume, which the experiment command allows only for the key that
    claimed it) not yet attempted by this invocation. CREATED ones are never run.

    Experiment ids come from the server and end up in a local path (``--out DIR/<id>``) and in a child's arguments,
    so the whole response is refused unless every id is exactly 32 lowercase hex characters and every status is known
    (fail closed: one bad entry and nothing is run)."""
    items = view.get("experiments")
    if not isinstance(items, list):
        raise MalformedView("the loop response has no experiment list")
    for x in items:
        if not isinstance(x, dict) or not isinstance(x.get("id"), str) or not _ID.fullmatch(x["id"]) \
                or x.get("status") not in _STATUSES:
            raise MalformedView("the loop response contains an experiment with a malformed id or status")
    return [x["id"] for x in items if x["status"] in ("APPROVED", "RUNNING") and x["id"] not in done]


class _Stop(Exception):
    pass


def main(argv: list[str]) -> int:
    from agenttrace_runner import credentials as cred

    a, forwarded = parse(argv)
    try:
        endpoint = cred.validate_endpoint(a.endpoint)
        credential = cred.load_credential(a.api_key_file)  # the same checks as `experiment` (0600, not empty)
        if credential is None:
            raise cred.CredentialError("--api-key-file is required")
    except cred.CredentialError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    child: subprocess.Popen[str] | None = None

    def stop(signum: int, frame: object) -> None:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        if child is not None and child.poll() is None:
            child.send_signal(signal.SIGTERM)  # the child stops its case and finalizes its evaluation as cancelled
        raise _Stop
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    done: set[str] = set()
    results: dict[str, int] = {}
    try:
        with cred.supervisor_client(endpoint, credential, ca_file=a.ca_file, timeout_s=15.0) as http:
            while True:
                r = http.get(f"{endpoint}/api/v3/improvement-loops/{a.loop}")
                if r.status_code != 200:
                    print(f"error: the loop cannot be read with this runner key (HTTP {r.status_code})", file=sys.stderr)
                    return 2
                try:
                    view = r.json()
                    if not isinstance(view, dict) or view.get("status") not in ("ACTIVE", "STOPPED", "CANCELLED"):
                        raise MalformedView("the loop response has no known status")
                    todo = runnable(view, done)
                except ValueError as exc:  # MalformedView, or not JSON
                    print(f"error: refusing the loop response: {exc}; nothing was run", file=sys.stderr)
                    return 2
                for xid in todo:
                    done.add(xid)
                    out = ["--out", str(a.out / xid)] if a.out else []
                    print(f"loop {a.loop[:12]}: running approved experiment {xid}")
                    child = subprocess.Popen([sys.executable, "-m", "agenttrace_runner", "experiment",
                                              "--experiment", xid, *forwarded, *out], text=True)
                    results[xid] = child.wait()
                    child = None
                    print(f"loop {a.loop[:12]}: experiment {xid} exited {results[xid]}")
                    if results[xid] == 130:
                        raise _Stop
                if todo:
                    continue  # re-read: running an experiment may have advanced the loop
                if view["status"] != "ACTIVE" or not a.wait:
                    print(f"loop {a.loop[:12]} is {view['status']}" + (f" ({view['stop_reason']})"
                          if view.get("stop_reason") else "") + f"; ran {len(results)} experiment(s)")
                    break
                time.sleep(a.poll_s)  # waiting for a person to approve the next experiment
    except _Stop:
        if child is not None:
            child.wait()
        print(f"loop {a.loop[:12]}: cancelled; ran {len(results)} experiment(s)", file=sys.stderr)
        return 130
    except httpx.HTTPError as exc:
        print(f"error: AgentTrace not reachable: {type(exc).__name__}", file=sys.stderr)
        return 2
    return 0 if all(c in CONCLUDED for c in results.values()) else 1
