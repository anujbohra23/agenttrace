"""E6: GitHub Agent CI steps (``python -m agenttrace_runner ci <command>``). The composite action only calls these.

Every input arrives as an environment variable (``AT_*``), never interpolated into a shell, and is validated against a
strict pattern before use. Nothing here executes pull-request code: ``run-side`` starts the runner, which executes the
agent only inside its per-case containers (``--isolation container``) and never imports agent code in the supervisor.

Commands:
* ``policy``: the trusted-code policy (docs/architecture/e6-agent-ci.md section 2): a maintainer's decision about one
  commit. Writes ``trusted``, ``reason`` and ``sha`` (the commit that decision covers).
* ``run-side``: one side (baseline or candidate): runner key to a 0600 file, budget check, container run, outputs.
* ``gate``: request the server's verdict; job summary with dashboard links; sanitized artifacts. Exit 0 only for PASS.
* ``decide``: the required check: passes only when the policy trusted the PR and the gate returned PASS.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

HEX32 = re.compile(r"^[0-9a-f]{32}$")
PINNED = re.compile(r"^[0-9a-f]{32}@[1-9][0-9]{0,8}$")
REGISTRY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,127}:[A-Za-z_][A-Za-z0-9_]{0,63}$")
RELPATH = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]{0,199}$")
CONFIG_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
SECRET = re.compile(r"atk_[A-Za-z0-9_-]{20,}")


class CIError(Exception):
    """An invalid input or a refused configuration: nothing was executed."""


# ---- inputs -----------------------------------------------------------------------------------------------------

def get(env: Mapping[str, str], name: str, *, required: bool = True, default: str = "") -> str:
    v = (env.get(name) or "").strip()
    if not v and required:
        raise CIError(f"missing input {name}")
    if any(c in v for c in "\n\r\0"):
        raise CIError(f"input {name} contains control characters")
    return v or default


def relpath(env: Mapping[str, str], name: str, workspace: Path) -> Path:
    v = get(env, name)
    if not RELPATH.match(v) or ".." in Path(v).parts or v.startswith("-"):
        raise CIError(f"{name} must be a relative path inside the workspace (letters, digits, _ . / -; no '..')")
    p = (workspace / v).resolve()
    if p != workspace.resolve() and workspace.resolve() not in p.parents:
        raise CIError(f"{name} escapes the workspace")
    return p


def number(env: Mapping[str, str], name: str, lo: int, hi: int, default: int) -> int:
    v = get(env, name, required=False, default=str(default))
    if not re.fullmatch(r"[0-9]{1,6}", v) or not lo <= int(v) <= hi:
        raise CIError(f"{name} must be an integer from {lo} to {hi}")
    return int(v)


def pattern(env: Mapping[str, str], name: str, rx: re.Pattern[str], what: str, *, required: bool = True) -> str:
    v = get(env, name, required=required)
    if v and not rx.match(v):
        raise CIError(f"{name} must be {what}")
    return v


# ---- output and sanitation --------------------------------------------------------------------------------------

def redact(text: str, secrets: tuple[str, ...] = ()) -> str:
    for s in secrets:
        if s:
            text = text.replace(s, "<redacted>")
    return SECRET.sub("atk_<redacted>", text)


def md(text: Any) -> str:
    """Markdown-safe inline text: no tables, links, HTML or code fences can be injected through values."""
    s = redact(str(text))
    s = re.sub(r"[\x00-\x1f\x7f]", " ", s)
    for ch in "\\`*_{}[]()<>#|!":
        s = s.replace(ch, "\\" + ch)
    return s[:500]


def write_output(env: Mapping[str, str], **values: str) -> None:
    path = env.get("GITHUB_OUTPUT")
    if not path:
        return
    with open(path, "a") as f:
        for k, v in values.items():
            if any(c in v for c in "\n\r"):
                raise CIError(f"output {k} contains a newline")
            f.write(f"{k}={v}\n")


def summary(env: Mapping[str, str], text: str) -> None:
    path = env.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write(redact(text) + "\n")


# ---- policy -----------------------------------------------------------------------------------------------------

def latest_reviews(reviews: list[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """Each reviewer's latest decisive review (APPROVED, CHANGES_REQUESTED or DISMISSED); comments don't count."""
    out: dict[str, Mapping[str, Any]] = {}
    for r in sorted(reviews, key=lambda r: (str(r.get("submitted_at") or ""), int(r.get("id") or 0))):
        login = str((r.get("user") or {}).get("login") or "")
        if login and r.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            out[login] = r
    return out


def policy(event_name: str, event: Mapping[str, Any], *, maintainers: frozenset[str],
           reviews: list[Mapping[str, Any]] | None = None, actor: str = "",
           require_label: str | None = "agenttrace:trusted") -> tuple[bool, str]:
    """(trusted, reason). Trust is a maintainer's decision about ONE commit, never about a branch or a PR:

    * ``pull_request`` / ``pull_request_review``: a same-repository PR, the trust label, AND an APPROVED review of
      exactly the PR's current head commit by a listed maintainer who is not the PR's author (the latest decisive
      review of each reviewer counts; a new push makes earlier approvals stale);
    * ``workflow_dispatch``: started by a listed maintainer, on the commit they chose (their explicit decision);
    * anything else (``pull_request_target``, forks, ``push``, ...): never.

    ``maintainers`` comes from a repository variable (admins set it; pull-request code cannot change it). Empty means
    nobody is trusted."""
    if event_name == "pull_request_target":
        return False, "pull_request_target never runs evaluations (it would run PR code with secrets)"
    if not maintainers:
        return False, "no trusted maintainers are configured (repository variable AGENTTRACE_TRUSTED_MAINTAINERS)"
    if event_name == "workflow_dispatch":
        if actor in maintainers:
            return True, f"started by maintainer {actor} on an explicit commit (workflow_dispatch)"
        return False, f"workflow_dispatch by {actor or 'unknown'}, who is not a trusted maintainer"
    if event_name not in ("pull_request", "pull_request_review"):
        return False, f"event {event_name!r} is not an evaluation trigger"
    pr = event.get("pull_request") or {}
    head = ((pr.get("head") or {}).get("repo") or {}).get("full_name")
    base = ((pr.get("base") or {}).get("repo") or {}).get("full_name")
    if not head or head != base:
        return False, "fork pull request: never evaluated with credentials"
    if require_label:
        labels = {str(lb.get("name")) for lb in pr.get("labels") or [] if isinstance(lb, Mapping)}
        if require_label not in labels:
            return False, f"the {require_label!r} label has not been applied"
    sha = str((pr.get("head") or {}).get("sha") or "")
    author = str((pr.get("user") or {}).get("login") or "")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        return False, "the pull request's head commit is unknown"
    approvals = sorted(login for login, r in latest_reviews(reviews or []).items()
                       if r.get("state") == "APPROVED" and str(r.get("commit_id")) == sha
                       and login in maintainers and login != author)
    if not approvals:
        stale = sorted(login for login, r in latest_reviews(reviews or []).items()
                       if r.get("state") == "APPROVED" and login in maintainers and str(r.get("commit_id")) != sha)
        return False, (f"no maintainer other than the author has approved head commit {sha[:12]}"
                       + (f" (approvals by {', '.join(stale)} are for an earlier commit)" if stale else ""))
    return True, f"head commit {sha[:12]} approved by {', '.join(approvals)} (label present)"


def fetch_reviews(env: Mapping[str, str], repo: str, number: int) -> list[Mapping[str, Any]]:
    """The PR's reviews, via the GitHub REST API with the job's read-only token (pull-requests: read)."""
    import httpx

    token = get(env, "AT_GITHUB_TOKEN")
    api = get(env, "GITHUB_API_URL", required=False, default="https://api.github.com")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}", repo) or not 0 < number < 10**9:
        raise CIError("malformed repository or pull request number")
    out: list[Mapping[str, Any]] = []
    with httpx.Client(base_url=api, timeout=20, headers={"Authorization": f"Bearer {token}",
                                                          "Accept": "application/vnd.github+json"}) as c:
        for page in range(1, 11):  # at most 1000 reviews
            r = c.get(f"/repos/{repo}/pulls/{number}/reviews", params={"per_page": 100, "page": page})
            if r.status_code != 200:
                raise CIError(f"cannot read the pull request's reviews (HTTP {r.status_code})")
            batch = r.json()
            out += batch
            if len(batch) < 100:
                break
    return out


def cmd_policy(env: Mapping[str, str]) -> int:
    event_name = get(env, "GITHUB_EVENT_NAME")
    try:
        event = json.loads(Path(get(env, "GITHUB_EVENT_PATH")).read_text())
    except (OSError, ValueError) as exc:
        raise CIError(f"cannot read the GitHub event: {type(exc).__name__}") from exc
    raw = get(env, "AT_TRUSTED_MAINTAINERS", required=False)
    maintainers = frozenset(m.strip() for m in raw.split(",") if m.strip())
    if not all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})", m) for m in maintainers):
        raise CIError("AT_TRUSTED_MAINTAINERS: comma-separated GitHub logins")
    label = get(env, "AT_REQUIRE_LABEL", required=False, default="agenttrace:trusted")
    if label.lower() in ("none", "false", "-"):
        label = ""
    reviews: list[Mapping[str, Any]] = []
    pr = event.get("pull_request") or {}
    if event_name in ("pull_request", "pull_request_review") and maintainers and pr.get("number"):
        same = ((pr.get("head") or {}).get("repo") or {}).get("full_name") == \
            ((pr.get("base") or {}).get("repo") or {}).get("full_name")
        if same:
            reviews = fetch_reviews(env, get(env, "GITHUB_REPOSITORY"), int(pr["number"]))
    trusted, reason = policy(event_name, event, maintainers=maintainers, reviews=reviews,
                             actor=get(env, "GITHUB_ACTOR", required=False), require_label=label or None)
    sha = str((pr.get("head") or {}).get("sha") or env.get("GITHUB_SHA") or "")
    write_output(env, trusted="true" if trusted else "false", reason=reason,
                 sha=sha if re.fullmatch(r"[0-9a-f]{40}", sha) else "")
    if not trusted:
        summary(env, f"### AgentTrace: not evaluated\n\n{md(reason)}\n")
    print(f"policy: trusted={trusted} ({reason})")
    return 0


_DROP = re.compile(r"^(AT_RUNNER_KEY|AT_GITHUB_TOKEN|INPUT_.*|ACTIONS_.*|GITHUB_TOKEN|GH_TOKEN|.*_SECRET.*|.*PASSWORD.*)$")


def runner_env(env: Mapping[str, str]) -> dict[str, str]:
    """The runner's environment: without the AgentTrace key (it gets a file), GitHub's runtime and OIDC tokens, or
    anything secret-shaped. Agent containers never see even this: they get only their per-case variables."""
    return {k: v for k, v in env.items() if not _DROP.match(k)}


# ---- run one side -----------------------------------------------------------------------------------------------

def key_file(env: Mapping[str, str]) -> Path:
    key = env.get("AT_RUNNER_KEY") or ""
    if not key.strip():
        raise CIError("not evaluated: no AgentTrace runner key (the secret is empty or unavailable, e.g. a fork)")
    d = Path(tempfile.mkdtemp(prefix="agenttrace-key-", dir=env.get("RUNNER_TEMP") or None))  # 0700
    p = d / "runner.key"
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key.strip())
    return p


def cmd_run_side(env: Mapping[str, str]) -> int:
    workspace = Path(get(env, "GITHUB_WORKSPACE", required=False, default=os.getcwd())).resolve()
    side = pattern(env, "AT_SIDE", re.compile(r"^(baseline|candidate)$"), "baseline or candidate")
    endpoint = get(env, "AT_ENDPOINT")
    dataset = pattern(env, "AT_DATASET", PINNED, "a pinned dataset version: <32-hex id>@<version>")
    registry = pattern(env, "AT_REGISTRY", REGISTRY, "package.module:ATTRIBUTE")
    agent_root = relpath(env, "AT_AGENT_PATH", workspace)
    cfg = relpath(env, "AT_CONFIG", workspace)
    repeats = number(env, "AT_REPEATS", 1, 10, 3)
    max_runs = number(env, "AT_MAX_RUNS", 1, 10000, 200)
    deadline = number(env, "AT_DEADLINE_S", 1, 900, 120)
    image = get(env, "AT_AGENT_IMAGE", required=False)
    context = get(env, "AT_CONTAINER_CONTEXT", required=False)
    out = Path(get(env, "AT_OUT", required=False, default=str(Path(env.get("RUNNER_TEMP") or tempfile.gettempdir())
                                                               / f"agenttrace-{side}")))
    if not cfg.is_file():
        raise CIError("AT_CONFIG does not exist")
    attempt = f"{get(env, 'GITHUB_RUN_ID', required=False, default='local')}-" \
              f"{get(env, 'GITHUB_RUN_ATTEMPT', required=False, default='1')}"
    if not re.fullmatch(r"[A-Za-z0-9-]{1,80}", attempt):
        raise CIError("GITHUB_RUN_ID / GITHUB_RUN_ATTEMPT are malformed")
    from agenttrace_runner.container import ContainerError, ContainerSpec

    try:
        if not image:
            if not context:
                raise CIError("give AT_AGENT_IMAGE (a trusted, prebuilt image) or AT_CONTAINER_CONTEXT")
            image = f"agenttrace-agent:ci-{side}"
            build = subprocess.run(["docker", "build", "-q", "-t", image, context], capture_output=True, text=True,
                                   timeout=1800)
            if build.returncode != 0:
                raise CIError(f"building the agent image failed: {build.stderr.strip()[-400:]}")
        ContainerSpec(image=image)
    except ContainerError as exc:
        raise CIError(str(exc)) from exc
    kf = key_file(env)
    argv = [sys.executable, "-m", "agenttrace_runner", "run", "--registry", registry, "--dataset", dataset,
            "--config", str(cfg), "--repeats", str(repeats), "--max-runs", str(max_runs), "--deadline-s", str(deadline),
            "--isolation", "container", "--container-image", image, "--endpoint", endpoint,
            "--api-key-file", str(kf), "--delete-api-key-file", "--idempotency-key", f"gh-{attempt}-{side}",
            "--out", str(out)]
    if env.get("AT_CA_FILE"):
        argv += ["--ca-file", str(relpath(env, "AT_CA_FILE", workspace))]
    child_env = runner_env(env)
    child_env["PYTHONPATH"] = os.pathsep.join([str(agent_root), *[p for p in [env.get("PYTHONPATH", "")] if p]])
    try:
        rc = subprocess.run(argv, env=child_env, timeout=deadline * repeats * 100 + 600).returncode
    finally:
        shutil.rmtree(kf.parent, ignore_errors=True)  # the runner deletes the file; the directory goes too
    manifest = out / "manifest.json"
    ev = json.loads(manifest.read_text()).get("server_evaluation") if manifest.exists() else None
    if ev:
        write_output(env, **{"evaluation-id": ev["id"], "config": json.loads(cfg.read_text())["name"]})
        summary(env, f"**AgentTrace {side}:** evaluation `{md(ev['id'])}` finished as "
                     f"{md(ev.get('server_status', 'unknown'))}, {ev.get('uploaded', 0)} runs uploaded.")
    return rc


# ---- gate -------------------------------------------------------------------------------------------------------

def verdict_markdown(v: Mapping[str, Any], dashboard: str | None) -> str:
    base, cand = v["baseline"], v["candidate"]
    link = (lambda path, text: f"[{text}]({dashboard.rstrip('/')}{path})") if dashboard else (lambda path, text: text)
    lines = [f"### AgentTrace gate: {md(v['verdict'])}", "",
             f"{link('/agent-evaluations/verdicts/' + v['id'], 'Open the verdict')} · "
             f"{link('/agent-evaluations/' + base['evaluation_id'], 'baseline evaluation')} · "
             f"{link('/agent-evaluations/' + cand['evaluation_id'], 'candidate evaluation')}", ""]
    if dashboard and re.match(r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:|/|$)", dashboard):
        lines += ["> These links point at an AgentTrace that ran only inside this job (loopback); they do not open "
                  "from GitHub. The verdict and summary are in this job's artifact.", ""]
    lines += ["| Outcome | Reason |", "|---|---|"]
    lines += [f"| {md(r['outcome'])} | {md(r['code'])}: {md(r['message'])} |" for r in v.get("reasons", [])] or \
             ["| PASS | every gate condition was met |"]
    m = v.get("metrics") or {}
    if m:
        lines += ["", "| Evidence | Baseline | Candidate |", "|---|---|---|"]
        for label, key in (("Execution", "evaluation_status"), ("Scorable runs", "scorable"),
                           ("Missing (incomplete execution)", "missing"), ("Unverified evidence", "unverified"),
                           ("Verified, not scorable", "verified_not_scorable"), ("Pass rate (per case)", "pass_rate")):
            lines.append(f"| {label} | {md(m['baseline'].get(key))} | {md(m['candidate'].get(key))} |")
    lines += ["", f"Gate v{md(v['gate']['version'])} `{md(v['gate']['content_hash'][:12])}` · suite "
              f"`{md(v['suite']['content_hash'][:12])}` · dataset `{md(v['dataset']['content_hash'][:12])}` · "
              f"configs `{md(base['config_hash'][:10])}` → `{md(cand['config_hash'][:10])}`. "
              "Decided by AgentTrace (server-side); agent outputs and telemetry are agent-reported."]
    return "\n".join(lines) + "\n"


def cmd_gate(env: Mapping[str, str]) -> int:
    endpoint = get(env, "AT_ENDPOINT")
    gate = pattern(env, "AT_GATE", PINNED, "a pinned gate version: <32-hex id>@<version>")
    bev = pattern(env, "AT_BASELINE_EVALUATION", HEX32, "a 32-hex evaluation id")
    cev = pattern(env, "AT_CANDIDATE_EVALUATION", HEX32, "a 32-hex evaluation id")
    bcfg = pattern(env, "AT_BASELINE_CONFIG", CONFIG_NAME, "a configuration name")
    ccfg = pattern(env, "AT_CANDIDATE_CONFIG", CONFIG_NAME, "a configuration name")
    dashboard = get(env, "AT_DASHBOARD_URL", required=False) or endpoint
    if not re.fullmatch(r"https?://[A-Za-z0-9.\-]{1,253}(:[0-9]{1,5})?(/[A-Za-z0-9._~\-/]*)?", dashboard):
        raise CIError("AT_DASHBOARD_URL must be an http(s) origin")
    out = Path(get(env, "AT_OUT", required=False, default=str(Path(env.get("RUNNER_TEMP") or tempfile.gettempdir())
                                                               / "agenttrace-gate")))
    out.mkdir(parents=True, exist_ok=True)
    kf = key_file(env)
    argv = [sys.executable, "-m", "agenttrace_runner", "verdict", "--gate", gate, "--baseline", f"{bev}:{bcfg}",
            "--candidate", f"{cev}:{ccfg}", "--endpoint", endpoint, "--api-key-file", str(kf),
            "--out", str(out / "verdict.json")]
    if env.get("AT_CA_FILE"):
        ws = Path(get(env, "GITHUB_WORKSPACE", required=False, default=os.getcwd())).resolve()
        argv += ["--ca-file", str(relpath(env, "AT_CA_FILE", ws))]
    child_env = runner_env(env)
    try:
        r = subprocess.run(argv, env=child_env, capture_output=True, text=True, timeout=600)
    finally:
        shutil.rmtree(kf.parent, ignore_errors=True)
    secrets = (env.get("AT_RUNNER_KEY") or "",)
    sys.stdout.write(redact(r.stdout, secrets))
    sys.stderr.write(redact(r.stderr, secrets))
    vfile = out / "verdict.json"
    if r.returncode in (0, 3, 4) and vfile.exists():
        v = json.loads(vfile.read_text())
        text = verdict_markdown(v, dashboard)
        (out / "summary.md").write_text(redact(text, secrets))
        summary(env, text)
        write_output(env, verdict=v["verdict"], **{"verdict-id": v["id"]})
    else:
        summary(env, f"### AgentTrace gate: no verdict\n\n{md(r.stderr.strip()[-400:] or 'the verdict request failed')}\n")
        write_output(env, verdict="NONE")
    sanitize_dir(out, secrets)
    return r.returncode


def sanitize_dir(d: Path, secrets: tuple[str, ...] = ()) -> None:
    """Artifacts keep only the verdict and the summary; anything carrying a key-shaped value is redacted."""
    for p in d.iterdir():
        if p.name not in ("verdict.json", "summary.md"):
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)
            continue
        text = p.read_text()
        clean = redact(text, secrets)
        if clean != text:
            p.write_text(clean)


# ---- decide -----------------------------------------------------------------------------------------------------

def decide(trusted: str, reason: str, gate_result: str, verdict: str) -> tuple[int, str]:
    if trusted != "true":
        return 1, f"not evaluated: {reason or 'the trusted-code policy did not pass'}"
    if gate_result != "success" and verdict not in ("FAIL", "INCONCLUSIVE"):
        return 1, f"not evaluated: the evaluation did not complete (gate job {gate_result or 'did not run'})"
    if verdict == "PASS" and gate_result == "success":
        return 0, "PASS"
    return 1, f"{verdict or 'no verdict'}: the regression gate did not pass"


def cmd_decide(env: Mapping[str, str]) -> int:
    rc, msg = decide(get(env, "AT_TRUSTED", required=False), get(env, "AT_REASON", required=False),
                     get(env, "AT_GATE_RESULT", required=False), get(env, "AT_VERDICT", required=False))
    summary(env, f"### AgentTrace required check: {'passed' if rc == 0 else 'failed'}\n\n{md(msg)}\n")
    print(msg)
    return rc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="agenttrace_runner ci", description="GitHub Agent CI steps (E6)")
    ap.add_argument("command", choices=["policy", "run-side", "gate", "decide"])
    a = ap.parse_args(argv)
    env = dict(os.environ)
    try:
        return {"policy": cmd_policy, "run-side": cmd_run_side, "gate": cmd_gate, "decide": cmd_decide}[a.command](env)
    except CIError as exc:
        msg = redact(str(exc), (env.get("AT_RUNNER_KEY") or "",))
        summary(env, f"### AgentTrace: not evaluated\n\n{md(msg)}\n")
        print(f"error: {msg}", file=sys.stderr)
        return 2 if not msg.startswith("not evaluated") else 1
