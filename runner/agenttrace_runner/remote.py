"""E3: durable server-side evaluations, from the supervisor (trusted runner code) only.

The supervisor fetches an authorized dataset version, verifies its hash locally, creates (or resumes) an evaluation
under its runner key, uploads each RunResult as soon as it exists, keeps the lease alive while a case runs, and
finalizes. Agent processes never see any of this: they only reach the loopback relay with a per-case token.

Failure handling: uploads are retried a bounded number of times on transport errors, 429 and 5xx. A result that
still cannot be uploaded stays in the local output directory and is reported as not uploaded; the server then sees
the run as missing and the evaluation finalizes as ``incomplete``. Nothing is ever reported as uploaded unless the
server accepted it.
"""

from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from agenttrace_runner.contract import Case, RunConfig, RunResult, canonical_hash, config_hash

RETRIES = 3
HEARTBEAT_S = 60.0
_DATASET = re.compile(r"^([0-9a-f]{32})(?:@([1-9][0-9]{0,8}))?$")


class RemoteError(Exception):
    """A problem that stops the evaluation before anything runs (exit code 2)."""


def git_context(*, repository: str | None = None, sha: str | None = None, ref: str | None = None,
                base_sha: str | None = None, pull_request: int | None = None,
                env: dict[str, str] | None = None) -> dict[str, Any]:
    """The Git context the runner reports (a claim; the server records it as runner-reported). Flags win over the
    GitHub Actions environment (GITHUB_REPOSITORY, GITHUB_SHA, GITHUB_REF, GITHUB_RUN_ID)."""
    e = os.environ if env is None else env
    ref = ref or e.get("GITHUB_REF") or None
    if pull_request is None and ref:
        m = re.match(r"^refs/pull/(\d+)/", ref)
        pull_request = int(m.group(1)) if m else None
    out = {"repository": repository or e.get("GITHUB_REPOSITORY") or None, "sha": sha or e.get("GITHUB_SHA") or None,
           "ref": ref, "base_sha": base_sha, "pull_request": pull_request, "run_id": e.get("GITHUB_RUN_ID") or None}
    return {k: v for k, v in out.items() if v is not None}


@dataclass
class DatasetVersion:
    dataset_id: str
    name: str
    agent_id: str
    source: str
    version: int
    content_hash: str
    cases: list[Case]


def _error(r: httpx.Response) -> str:
    try:
        err = r.json().get("error") or {}
        return f"{err.get('code', r.status_code)}: {err.get('message', '')}".strip()
    except ValueError:
        return f"HTTP {r.status_code}"


def fetch_dataset(http: httpx.Client, endpoint: str, spec: str) -> DatasetVersion:
    """``spec`` is ``<dataset id>`` (latest version) or ``<dataset id>@<version>``."""
    m = _DATASET.match(spec)
    if not m:
        raise RemoteError("--dataset must be <32-hex dataset id> or <id>@<version>")
    did, ver = m.group(1), m.group(2)
    base = f"{endpoint}/api/v3/datasets/{did}"
    if ver is None:
        r = http.get(base)
        if r.status_code != 200:
            raise RemoteError(f"dataset {did}: {_error(r)}")
        latest = r.json().get("latest_version")
        if not latest:
            raise RemoteError(f"dataset {did} has no versions yet")
        ver = str(latest["version"])
    r = http.get(f"{base}/versions/{ver}", params={"include_cases": "true"})
    if r.status_code != 200:
        raise RemoteError(f"dataset {did} version {ver}: {_error(r)}")
    body = r.json()
    cases = [Case.model_validate(c) for c in body["cases"]]
    local = canonical_hash([c.model_dump(mode="json") for c in cases])
    if local != body["content_hash"]:  # never run cases that are not exactly the version the server names
        raise RemoteError(f"dataset {did} v{ver}: the cases received do not match the version's content hash")
    d = body["dataset"]
    return DatasetVersion(dataset_id=did, name=d["name"], agent_id=d["agent_id"], source=d["source"],
                          version=int(body["version"]), content_hash=local, cases=cases)


@dataclass
class RemoteEvaluation:
    http: httpx.Client
    endpoint: str
    evaluation_id: str
    status: str
    created: bool
    recorded: set[tuple[str, str, int]] = field(default_factory=set)
    uploaded: int = 0
    duplicates: int = 0
    failed: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    _stop: threading.Event = field(default_factory=threading.Event)
    _beat: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"{self.endpoint}/api/v3/evaluations/{self.evaluation_id}"

    @classmethod
    def create(cls, http: httpx.Client, endpoint: str, *, dataset: DatasetVersion, configs: list[RunConfig],
               repeats: int, idempotency_key: str, runner: dict[str, Any], git: dict[str, Any]) -> RemoteEvaluation:
        body = {"idempotency_key": idempotency_key, "dataset_id": dataset.dataset_id,
                "dataset_version": dataset.version, "dataset_hash": dataset.content_hash,
                "configs": [{"name": c.name, "entrypoint": c.entrypoint, "settings": c.settings,
                             "config_hash": config_hash(c)} for c in configs],
                "repeats": repeats, "runner": runner, "git": git}
        r = _send(http, "POST", f"{endpoint}/api/v3/evaluations", body)
        if r is None or r.status_code not in (200, 201):
            raise RemoteError(f"could not create the evaluation: {_error(r) if r is not None else 'unreachable'}")
        ev = r.json()
        if ev["status"] != "running":
            raise RemoteError(f"evaluation {ev['id']} (idempotency key {idempotency_key!r}) is already {ev['status']}"
                              "; start a new one with a different --idempotency-key")
        out = cls(http=http, endpoint=endpoint, evaluation_id=ev["id"], status=ev["status"], created=ev["created"])
        if not out.created:  # a resume: skip every run the server already accepted
            runs = http.get(f"{out.url}/runs")
            if runs.status_code != 200:
                raise RemoteError(f"could not read the evaluation's runs: {_error(runs)}")
            out.recorded = {(x["config_name"], x["case_id"], int(x["repeat_index"])) for x in runs.json()["items"]}
        return out

    def upload(self, res: RunResult) -> str:
        """accepted | duplicate | conflict | failed (after bounded retries)."""
        slot = f"{res.config_name}/{res.case_id}/r{res.repeat_index}"
        r = _send(self.http, "PUT", f"{self.url}/runs/{res.config_name}/{res.case_id}/{res.repeat_index}",
                  res.model_dump(mode="json"))
        if r is not None and r.status_code == 201:
            self.uploaded += 1
            return "accepted"
        if r is not None and r.status_code == 200:
            self.duplicates += 1
            return "duplicate"
        if r is not None and r.status_code == 409:
            self.conflicts.append(f"{slot}: {_error(r)}")
            return "conflict"
        self.failed.append(f"{slot}: {_error(r) if r is not None else 'unreachable'}")
        return "failed"

    def start_heartbeat(self, every_s: float = HEARTBEAT_S) -> None:
        def loop() -> None:
            while not self._stop.wait(every_s):
                try:
                    self.http.post(f"{self.url}/heartbeat")
                except httpx.HTTPError:
                    pass  # the next upload or heartbeat retries; the lease is long enough for a few misses
        self._beat = threading.Thread(target=loop, name="agenttrace-evaluation-heartbeat", daemon=True)
        self._beat.start()

    def finalize(self, runner_status: str, notes: list[str]) -> dict[str, Any] | None:
        self._stop.set()
        if self._beat is not None:
            self._beat.join(timeout=5)
        r = _send(self.http, "POST", f"{self.url}/finalize",
                  {"runner_status": runner_status, "notes": [n[:500] for n in notes[:20]]})
        if r is None or r.status_code != 200:
            return None
        body: dict[str, Any] = r.json()
        self.status = body["status"]
        return body


def _send(http: httpx.Client, method: str, url: str, body: Any) -> httpx.Response | None:
    """Bounded retries on transport errors, 429 and 5xx. Returns None if every attempt failed in transport."""
    last: httpx.Response | None = None
    for attempt in range(RETRIES):
        try:
            last = http.request(method, url, json=body)
        except httpx.HTTPError:
            last = None
        else:
            if last.status_code != 429 and last.status_code < 500:
                return last
        if attempt + 1 < RETRIES:
            time.sleep(min(4.0, 0.5 * 2 ** attempt))
    return last


# ---- E5: gate verdicts ------------------------------------------------------------------------------------------

# Fail closed for CI: only PASS exits 0. FAIL and INCONCLUSIVE are both non-zero (distinct from 1 aborted, 2 refused
# or misconfigured, 130 cancelled), so a required check never passes on missing, unequal or insufficient evidence.
VERDICT_EXIT = {"PASS": 0, "FAIL": 3, "INCONCLUSIVE": 4}
_REF = re.compile(r"^([0-9a-f]{32})(?:@([1-9][0-9]{0,8}))?$")
_SIDE = re.compile(r"^([0-9a-f]{32}):([a-z0-9][a-z0-9_-]{0,63})$")


def parse_gate(spec: str) -> tuple[str, int | None]:
    m = _REF.match(spec)
    if not m:
        raise RemoteError("--gate must be <32-hex gate id> or <id>@<version>")
    return m.group(1), int(m.group(2)) if m.group(2) else None


def parse_side(spec: str, what: str) -> dict[str, str]:
    m = _SIDE.match(spec)
    if not m:
        raise RemoteError(f"--{what} must be <evaluation id>:<configuration name>")
    return {"evaluation_id": m.group(1), "config": m.group(2)}


def request_verdict(http: httpx.Client, endpoint: str, gate: str, baseline: dict[str, str],
                    candidate: dict[str, str]) -> dict[str, Any]:
    """Ask AgentTrace to decide (or return) the verdict. Raises RemoteError when no verdict was recorded."""
    gid, gver = parse_gate(gate)
    body: dict[str, Any] = {"gate_id": gid, "baseline": baseline, "candidate": candidate}
    if gver is not None:
        body["gate_version"] = gver
    r = _send(http, "POST", f"{endpoint}/api/v3/verdicts", body)
    if r is None:
        raise RemoteError("AgentTrace could not be reached for the verdict")
    if r.status_code not in (200, 201):
        try:
            details = r.json().get("error", {}).get("details")
        except ValueError:
            details = None
        raise RemoteError(f"no verdict: {_error(r)}" + (f" ({'; '.join(map(str, details))})"
                                                        if isinstance(details, list) else ""))
    out: dict[str, Any] = r.json()
    return out


def report_verdict(v: dict[str, Any], log: Any = print) -> int:
    log(f"gate verdict: {v['verdict']} (gate {v['gate']['id'][:12]} v{v['gate']['version']}, verdict {v['id']})")
    for r in v["reasons"]:
        log(f"  {r['outcome']:<12} {r['code']}: {r['message']}")
    if not v["reasons"]:
        log("  every gate condition was met")
    return VERDICT_EXIT.get(v["verdict"], 4)  # anything unexpected fails closed
