"""I5: turn an APPROVED release bundle into a verified configuration file (and, optionally, a local Git commit).

    agenttrace-runner release-patch --bundle agenttrace-release-<id>.json --baseline-config baseline.json \\
        --surface surface.json --out candidate.json
        [--endpoint URL --api-key-file KEY]            # also check the bundle against AgentTrace (a read key)
        [--git-repo DIR --git-path configs/agent.json --git-branch agenttrace/release-<id>]

Nothing is deployed and nothing is pushed. Before writing anything it checks that:
- the bundle is ``agenttrace.release-bundle/1``, APPROVED (with its approval block), and its body reproduces its
  ``bundle_hash``;
- with ``--endpoint`` (required for ``--git-repo``), AgentTrace reports the release as APPROVED and serves exactly
  this bundle. Offline, the bundle is only self-consistent (it is not signed), and the command says so;
- the bundle's surface matches its pinned hash, and declares what the local ``--surface`` declares;
- the local baseline file hashes to the bundle's baseline hash;
- the candidate, **recomputed here** from the typed operations (``patch.py``), hashes to the bundle's candidate
  hash.

It then writes the candidate configuration (``name``, ``entrypoint``, ``settings``). With ``--git-repo``, it writes
the file at ``--git-path`` on a new local branch and commits it, with the provenance in the message. It prints the
``gh pr create`` command for the customer to run with **their own** GitHub credentials. AgentTrace holds no GitHub
token. Exit codes: 0 written, 2 refused (nothing written).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from agenttrace_runner.contract import RunConfig, canonical_hash, config_hash
from agenttrace_runner.experiment import check_surface
from agenttrace_runner.patch import PatchError, verify
from agenttrace_runner.remote import RemoteError

SCHEMA = "agenttrace.release-bundle/1"
_NOT_BODY = ("bundle_hash", "status", "approval")
_ID = re.compile(r"^[0-9a-f]{32}$")
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")


class Refused(Exception):
    pass


def check_bundle(b: Any) -> dict[str, Any]:
    if not isinstance(b, dict) or b.get("schema") != SCHEMA:
        raise Refused(f"not an {SCHEMA} file")
    body = {k: v for k, v in b.items() if k not in _NOT_BODY}
    if canonical_hash(body) != b.get("bundle_hash"):
        raise Refused("the bundle's content does not reproduce its bundle_hash (modified or truncated)")
    if b.get("status") != "APPROVED" or not isinstance(b.get("approval"), dict) or not b["approval"].get("approved_by"):
        raise Refused(f"the release is not APPROVED (status {b.get('status')}); nothing may be applied")
    rp = (b.get("provenance") or {}).get("validation") or {}
    if rp.get("decision") != "PASS":
        raise Refused("the bundle's held-out validation did not PASS")
    return b


def candidate_from(b: dict[str, Any], baseline: RunConfig, surface_local: dict[str, Any] | None) -> RunConfig:
    try:
        surface = check_surface(b["surface"].get("spec"), b["surface"]["content_hash"], surface_local)
    except RemoteError as exc:
        raise Refused(str(exc)) from exc
    try:
        return verify(surface, baseline, b["ops"], name=b["candidate"]["name"],
                      baseline_hash=b["baseline"]["config_hash"], candidate_hash=b["candidate"]["config_hash"])
    except PatchError as exc:
        raise Refused(str(exc)) from exc


def _server_copy(endpoint: str, key_file: Path, proposal_id: str, ca_file: Path | None) -> dict[str, Any]:
    from agenttrace_runner import credentials as cred

    if not _ID.match(proposal_id):
        raise Refused("the bundle names no valid release proposal id")
    try:
        ep = cred.validate_endpoint(endpoint)
        credential = cred.load_credential(key_file)
        if credential is None:
            raise Refused("--api-key-file is empty")
        with cred.supervisor_client(ep, credential, ca_file=ca_file, timeout_s=15.0) as http:
            r = http.get(f"{ep}/api/v3/release-proposals/{proposal_id}/bundle")
    except cred.CredentialError as exc:
        raise Refused(str(exc)) from exc
    if r.status_code != 200:
        raise Refused(f"AgentTrace did not serve this release's bundle (HTTP {r.status_code})")
    return dict(r.json())


def _git(repo: Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
    if p.returncode != 0:
        raise Refused(f"git {args[0]} failed: {p.stderr.strip()[:300]}")
    return p.stdout


def commit(repo: Path, rel_path: str, branch: str, content: str, b: dict[str, Any]) -> str:
    """A new local branch with one commit writing ``rel_path``. Refuses a dirty tree, an existing branch, or a path
    outside the repository. Never pushes."""
    if not _BRANCH.match(branch) or ".." in branch:
        raise Refused("invalid --git-branch")
    root = Path(_git(repo, "rev-parse", "--show-toplevel").strip()).resolve()
    target = (root / rel_path).resolve()
    if root not in target.parents:
        raise Refused("--git-path must be a file inside the repository")
    if _git(repo, "status", "--porcelain").strip():
        raise Refused("the repository has uncommitted changes; commit or stash them first")
    if subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
                      capture_output=True, check=False).returncode == 0:
        raise Refused(f"branch {branch} already exists")
    _git(root, "switch", "-c", branch)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    _git(root, "add", "--", str(target.relative_to(root)))
    pv = b.get("provenance") or {}
    val = pv.get("validation") or {}
    msg = (f"Apply AgentTrace release {b['candidate']['name']}\n\n"
           f"Baseline {b['baseline']['config_hash'][:16]} -> candidate {b['candidate']['config_hash'][:16]}.\n"
           f"Held-out validation {val.get('id', '?')}: {val.get('decision')} ({val.get('rule')}).\n"
           f"Approved by {b['approval']['approved_by']}. Bundle {b['bundle_hash'][:16]}.\n")
    _git(root, "commit", "-m", msg, "--", str(target.relative_to(root)))
    return str(target.relative_to(root))


def parse(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="agenttrace_runner release-patch",
                                 description="verify an APPROVED release bundle and write the candidate configuration")
    ap.add_argument("--bundle", type=Path, required=True)
    ap.add_argument("--baseline-config", type=Path, required=True)
    ap.add_argument("--surface", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=None, help="where to write the candidate configuration")
    ap.add_argument("--endpoint", default=None)
    ap.add_argument("--api-key-file", type=Path, default=None, help="a read key (not a runner key)")
    ap.add_argument("--ca-file", type=Path, default=None)
    ap.add_argument("--proposal", default=None, help="the release proposal id (for --endpoint)")
    ap.add_argument("--git-repo", type=Path, default=None)
    ap.add_argument("--git-path", default=None)
    ap.add_argument("--git-branch", default=None)
    a = ap.parse_args(argv)
    if a.out is None and a.git_repo is None:
        ap.error("--out or --git-repo is required")
    if a.git_repo is not None and not (a.git_path and a.git_branch):
        ap.error("--git-repo needs --git-path and --git-branch")
    if a.git_repo is not None and a.endpoint is None:
        ap.error("--git-repo needs --endpoint, --api-key-file and --proposal: a commit claims an approval, so the "
                 "bundle must be confirmed with AgentTrace")
    if (a.endpoint is None) != (a.api_key_file is None):
        ap.error("--endpoint and --api-key-file go together")
    return a


def main(argv: list[str]) -> int:
    a = parse(argv)
    try:
        try:
            b = check_bundle(json.loads(a.bundle.read_text()))
            baseline = RunConfig.model_validate_json(a.baseline_config.read_text())
            surface_local = json.loads(a.surface.read_text())
        except (OSError, ValueError) as exc:
            raise Refused(f"cannot read an input: {exc}") from exc
        if a.endpoint:
            served = _server_copy(a.endpoint, a.api_key_file, a.proposal or "", a.ca_file)
            if served.get("status") != "APPROVED":  # the server's status decides (a file's status is not hashed)
                raise Refused(f"AgentTrace reports this release as {served.get('status')}; only an APPROVED release "
                              "may be applied")
            if canonical_hash(served) != canonical_hash(b):
                raise Refused("the bundle differs from what AgentTrace serves for this release proposal")
        else:
            print("note: the bundle was checked offline only (self-consistent, not authenticated); use --endpoint "
                  "to confirm it with AgentTrace", file=sys.stderr)
        cand = candidate_from(b, baseline, surface_local)
        content = json.dumps(cand.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"
        print(f"baseline {config_hash(baseline)[:12]} verified; candidate {config_hash(cand)[:12]} recomputed locally "
              f"and verified; approved by {b['approval']['approved_by']}")
        if a.git_repo is not None:  # first: it can still refuse (dirty tree, existing branch)
            path = commit(a.git_repo, a.git_path, a.git_branch, content, b)
            print(f"committed {path} on local branch {a.git_branch} (nothing pushed). To propose it with your own "
                  f"GitHub permissions:\n  git -C {a.git_repo} push -u origin {a.git_branch}\n"
                  f"  gh pr create --head {a.git_branch} --title \"Apply AgentTrace release {b['candidate']['name']}\"")
        if a.out is not None:
            a.out.write_text(content)
            print(f"wrote {a.out}")
    except Refused as exc:
        print(f"refused: {exc}; nothing was written", file=sys.stderr)
        return 2
    return 0
