"""I3: execute an approved improvement experiment on this (customer-hosted) runner.

    agenttrace-runner experiment --experiment <id> --registry runner_examples.react_entrypoint:ENTRYPOINTS \\
        --baseline-config examples/runner_examples/configs/react_policy_baseline.json \\
        [--surface examples/runner_examples/surfaces/react_agent.json] --endpoint ... --api-key-file ...

Steps (any refusal happens before an agent runs):
1. authenticate with the source-bound runner key (the same preflight as ``run``);
2. fetch the experiment; refuse unless it is APPROVED (or RUNNING under this key: a resume) and its agent and source
   are the key's and the registry entrypoint's;
3. check the declared surface against its pinned hash (and, with ``--surface``, against the local declaration);
4. load the local baseline configuration and check its hash against the experiment's;
5. recompute the candidate locally from the typed operations (``patch.py``) and check its hash;
6. check the dataset version's hash (``fetch_dataset`` verifies the cases against it);
7. claim, create (or resume) the E3 evaluation ``exp-<id>`` with [baseline, candidate], attach it;
8. run every case under both configurations, interleaved (case → repeat → baseline, candidate), with the
   experiment's repeats, deadline and budget;
9. finalize the evaluation, conclude the experiment (AgentTrace scores with E4 and decides with E5), report.

The candidate exists only in memory and in ``<out>/candidate.json``; the customer's configuration files are never
written.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from agenttrace_runner.cancel import CancelToken
from agenttrace_runner.contract import RunConfig, canonical_hash, config_hash
from agenttrace_runner.patch import PatchError, verify
from agenttrace_runner.remote import RemoteError, _error, _send

HEARTBEAT_S = 15.0  # I4: how often a running experiment asks AgentTrace whether it may continue
REQUEST_TIMEOUT_S = 10.0
# I4: the longest a runner keeps executing without AgentTrace confirming (a successful heartbeat) that it still may.
# Without it, a runner cut off from AgentTrace would keep going until its 900 s lease ended, and it could never learn
# about a cancellation made meanwhile. 60 s = four 15 s heartbeats, so one or two lost requests do not stop a run.
MAX_UNRENEWED_S = 60.0


def heartbeat_interval() -> float:
    """``HEARTBEAT_S``, or ``AGENTTRACE_RUNNER_HEARTBEAT_S`` (0.2-60 s; tests and tuning)."""
    try:
        v = float(os.environ.get("AGENTTRACE_RUNNER_HEARTBEAT_S", HEARTBEAT_S))
    except ValueError:
        return HEARTBEAT_S
    return min(60.0, max(0.2, v))


def max_unrenewed() -> float:
    """``MAX_UNRENEWED_S``, or ``AGENTTRACE_RUNNER_MAX_UNRENEWED_S`` (1-900 s), never below two heartbeat intervals."""
    try:
        v = float(os.environ.get("AGENTTRACE_RUNNER_MAX_UNRENEWED_S", MAX_UNRENEWED_S))
    except ValueError:
        v = MAX_UNRENEWED_S
    return max(2 * heartbeat_interval(), min(900.0, max(1.0, v)))


def _when(v: Any) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)
# exit codes: concluded; the measured outcome and the gate verdict are both printed. Fail closed: only an E5 PASS
# exits 0, exactly like `run --gate` (3 FAIL, 4 INCONCLUSIVE). 2 = refused before anything ran.
VERDICT_EXIT = {"PASS": 0, "FAIL": 3, "INCONCLUSIVE": 4}


@dataclass
class Experiment:
    http: httpx.Client
    endpoint: str
    body: dict[str, Any]
    _stop: threading.Event = field(default_factory=threading.Event)
    _beat: threading.Thread | None = None
    lease_until: datetime | None = None
    failures: int = 0
    renewed_at: datetime | None = None  # the last time AgentTrace confirmed the runner may continue (claim, heartbeat)
    max_unrenewed_s: float = field(default_factory=max_unrenewed)

    @property
    def id(self) -> str:
        return str(self.body["id"])

    @property
    def url(self) -> str:
        return f"{self.endpoint}/api/v3/improvement-experiments/{self.id}"

    def _post(self, action: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        r = _send(self.http, "POST", f"{self.url}/{action}", body or {})
        if r is None:
            raise RemoteError(f"experiment {action}: AgentTrace unreachable")
        if r.status_code != 200:
            raise RemoteError(f"experiment {action}: {_error(r)}")
        out: dict[str, Any] = r.json()
        self.body = out
        return out

    def claim(self, runner: dict[str, Any]) -> bool:
        return bool(self._post("claim", runner)["claimed"])

    def attach(self, evaluation_id: str) -> None:
        self._post("attach", {"evaluation_id": evaluation_id})

    def conclude(self) -> dict[str, Any]:
        self.stop_heartbeat()
        return self._post("conclude")

    def beat(self, now: datetime | None = None) -> str | None:
        """One heartbeat. Returns why the runner must stop, or None to continue.

        * 200: the lease was renewed;
        * 409 ``not_running``: the experiment was CANCELLED (or FAILED: its lease expired) on AgentTrace;
        * 404 / 401 / 403: this key may no longer execute it;
        * no answer, a timeout or a 5xx: keep going for at most ``max_unrenewed_s`` since the last confirmation, and
          never past the last known lease, then stop. A cancellation made during an outage is thus honoured within
          that bound at the latest, without the runner having heard of it."""
        now = now or datetime.now(UTC)
        if self.lease_until is None:
            self.lease_until = _when((self.body.get("runner") or {}).get("lease_expires_at"))
        if self.renewed_at is None:
            self.renewed_at = now
        try:
            r = self.http.post(f"{self.url}/heartbeat", timeout=REQUEST_TIMEOUT_S)
        except httpx.HTTPError as exc:
            return self._unreachable(now, type(exc).__name__)
        if r.status_code == 200:
            self.failures, self.renewed_at = 0, now
            self.lease_until = _when(r.json().get("lease_expires_at")) or self.lease_until
            return None
        if r.status_code == 409:
            err = (r.json().get("error") or {}) if r.headers.get("content-type", "").startswith("application/json") else {}
            d = err.get("details") or {}
            why = d.get("status_reason") or err.get("message") or ""
            return f"AgentTrace reports the experiment {d.get('status', 'no longer running')}" + (f" ({why})" if why else "")
        if r.status_code in (401, 403, 404):
            return f"AgentTrace no longer lets this runner key execute the experiment (HTTP {r.status_code})"
        return self._unreachable(now, f"HTTP {r.status_code}")

    def _unreachable(self, now: datetime, what: str) -> str | None:
        self.failures += 1
        if self.lease_until is not None and now >= self.lease_until:
            return (f"no heartbeat was accepted before the lease ended ({self.failures} failed, last: {what}); "
                    "AgentTrace fails the experiment, so nothing more may run")
        since = (now - self.renewed_at).total_seconds() if self.renewed_at is not None else 0.0
        if since >= self.max_unrenewed_s:
            return (f"AgentTrace has not confirmed for {since:.0f} s that this experiment may continue ({self.failures} "
                    f"failed heartbeats, last: {what}; limit {self.max_unrenewed_s:.0f} s); stopped so that a "
                    "cancellation made meanwhile cannot be missed. The experiment gets no verdict from this run")
        return None

    def start_heartbeat(self, every_s: float | None = None, cancel: CancelToken | None = None) -> None:
        every = every_s if every_s is not None else heartbeat_interval()
        self.renewed_at = datetime.now(UTC)  # just claimed: AgentTrace confirmed it a moment ago

        def loop() -> None:
            while not self._stop.wait(every):
                reason = self.beat()
                if reason is not None and cancel is not None:
                    cancel.trigger(reason)
                    return
        self._beat = threading.Thread(target=loop, name="agenttrace-experiment-heartbeat", daemon=True)
        self._beat.start()

    def stop_heartbeat(self) -> None:
        self._stop.set()
        if self._beat is not None:
            self._beat.join(timeout=5)


def fetch(http: httpx.Client, endpoint: str, experiment_id: str) -> Experiment:
    r = http.get(f"{endpoint}/api/v3/improvement-experiments/{experiment_id}")
    if r.status_code != 200:
        raise RemoteError(f"experiment {experiment_id}: {_error(r)}")
    return Experiment(http=http, endpoint=endpoint, body=r.json())


def check_surface(served: dict[str, Any] | None, content_hash: str, local: dict[str, Any] | None) -> dict[str, Any]:
    """The surface the proposal was made against: its hash must be the experiment's pinned hash. With a local copy
    (``--surface``, what this operator declared changeable), every setting it declares must be declared identically
    by the served surface (the server fills in defaults such as ``risk``, so only keys present locally are compared),
    with the same set of paths."""
    if not isinstance(served, dict) or canonical_hash(served) != content_hash:
        raise RemoteError("the experiment's surface does not match its pinned hash")
    if local is not None:
        by = {x["path"]: x for x in served["settings"]}
        mine = {x.get("path"): x for x in local.get("settings", [])}
        if set(by) != set(mine) or local.get("entrypoint") != served.get("entrypoint"):
            raise RemoteError(f"the experiment's surface declares {sorted(by)}; the local surface declares "
                              f"{sorted(map(str, mine))}")
        for path, x in mine.items():
            diff = sorted(k for k, v in x.items() if by[path].get(k) != v)
            if diff:
                raise RemoteError(f"surface setting {path!r} differs from the local declaration in {diff}")
        if local.get("max_ops_per_candidate", served["max_ops_per_candidate"]) != served["max_ops_per_candidate"]:
            raise RemoteError("max_ops_per_candidate differs from the local surface")
    return served


def prepare(x: Experiment, *, baseline: RunConfig, surface_local: dict[str, Any] | None, key_identity: Any,
            agent_id: str, source: str) -> RunConfig:
    """Steps 2-5: every check before anything runs. Returns the locally recomputed candidate."""
    b = x.body
    mine = b["runner"]["key_id"] in (None, getattr(key_identity, "key_id", None))
    if b["status"] not in ("APPROVED", "RUNNING") or (b["status"] == "RUNNING" and not mine):
        raise RemoteError(f"experiment {x.id} is {b['status']}"
                          + ("; it has not been approved, so nothing may run" if b["status"] == "CREATED" else ""))
    if (b["agent_id"], b["source"]) != (agent_id, source):
        raise RemoteError(f"experiment {x.id} is for {b['agent_id']}/{b['source']}; the baseline entrypoint runs "
                          f"{agent_id}/{source}")
    if key_identity is not None and source not in key_identity.sources:
        raise RemoteError(f"the runner key is not bound to source {source!r}")
    surface = check_surface(b["surface"].get("spec"), b["surface"]["content_hash"], surface_local)
    base = b["baseline_config"]
    if baseline.name != base["name"]:
        raise RemoteError(f"the local baseline is named {baseline.name!r}; the experiment's is {base['name']!r}")
    try:
        cand = verify(surface, baseline, b["ops"], name=b["candidate_config"]["name"],
                      baseline_hash=base["config_hash"], candidate_hash=b["candidate_config"]["config_hash"])
    except PatchError as exc:
        raise RemoteError(str(exc)) from exc
    return cand


def report(x: dict[str, Any], log: Any = print) -> int:
    res = x["results"]
    gv = res["gate_verdict"]
    mc = res.get("measured_change") or {}
    cmp = mc.get("comparison") or {}
    log(f"experiment {x['id']}: execution {x['status']}" + (f" ({x['status_reason']})" if x.get("status_reason") else ""))
    log(f"  gate verdict (E5, authoritative): {gv['verdict']} (verdict {gv['verdict_id']})")
    if cmp:
        log(f"  measured change vs baseline ({x['measure_rule']}): {res['measured_outcome']}; mean per-case pass-rate "
            f"delta {cmp.get('mean_delta')}, {int(100 * (cmp.get('confidence') or 0.95))}% CI {cmp.get('ci')}, "
            f"improved {cmp.get('improved')} / regressed {cmp.get('regressed')} / unchanged {cmp.get('unchanged')}")
        for side in ("baseline", "candidate"):
            s = mc[side]
            log(f"  {side:9}: {s['runs_passed']}/{s['runs_expected']} runs passed, safety failures in "
                f"{s['safety_failures']['runs']} runs ({s['safety_failures']['cases']} cases)")
    for r in res.get("regressions") or []:
        log(f"  regression {r['code']}: {r['message']}")
    el = res.get("release_eligibility") or {}
    log(f"  release eligible: {el.get('eligible')} ("
        + "; ".join(b["code"] for b in el.get("blocking", [])) + ")")
    return VERDICT_EXIT.get(str(gv["verdict"]), 4)


def write(out: Any, x: dict[str, Any], candidate: RunConfig) -> None:
    (out / "candidate.json").write_text(json.dumps({**candidate.model_dump(mode="json"),
                                                    "config_hash": config_hash(candidate)}, indent=2))
    (out / "experiment.json").write_text(json.dumps(x, indent=2, default=str))
