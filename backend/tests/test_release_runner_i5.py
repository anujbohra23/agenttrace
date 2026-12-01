"""I5: ``agenttrace-runner release-patch`` against a real bundle served by the backend, and the SDK's config_hash.

The bundle comes from the real I5 flow (improvement-set PASS, held-out PASS, approval by a second person). The
command verifies it offline (schema, approval, bundle hash, surface, baseline hash, recomputed candidate), optionally
against AgentTrace, and writes the candidate file or a local Git commit. It never deploys or pushes."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from agenttrace_runner import release as rel
from tests.test_experiments_i3 import BAD, approved, call, conclude, execute, h, lab, ok  # noqa: F401 - fixtures
from tests.test_heldout_i5 import open_release, passed, post, validated  # noqa: F401 - fixtures
from tests.test_proposals_i2 import cand, env, ready  # noqa: F401 - fixtures

pytestmark = pytest.mark.db


@pytest.fixture
def approved_bundle(validated, tmp_path):  # noqa: F811
    rp = open_release(validated).json()
    raw = validated["c"].get(f"/api/v3/release-proposals/{rp['id']}/bundle", headers=h(validated, "op")).json()
    unapproved = tmp_path / "unapproved.json"
    unapproved.write_text(json.dumps(raw))
    assert post(validated, f"/api/v3/release-proposals/{rp['id']}/approve", "approver").status_code == 200
    b = validated["c"].get(f"/api/v3/release-proposals/{rp['id']}/bundle", headers=h(validated, "op")).json()
    (tmp_path / "bundle.json").write_text(json.dumps(b))
    base = {k: b["baseline"][k] for k in ("name", "entrypoint", "settings")}
    (tmp_path / "baseline.json").write_text(json.dumps(base))
    (tmp_path / "surface.json").write_text(json.dumps(b["surface"]["spec"]))
    return {**validated, "rp": rp, "bundle": b, "dir": tmp_path, "unapproved": unapproved}


def args(e: dict[str, Any], *extra: str, bundle: Path | None = None) -> list[str]:
    d = e["dir"]
    return ["--bundle", str(bundle or d / "bundle.json"), "--baseline-config", str(d / "baseline.json"),
            "--surface", str(d / "surface.json"), *extra]


def test_release_patch_writes_the_verified_candidate(approved_bundle, capsys) -> None:
    e = approved_bundle
    out = e["dir"] / "candidate.json"
    assert rel.main(args(e, "--out", str(out))) == 0
    c = json.loads(out.read_text())
    assert c == {k: e["bundle"]["candidate"][k] for k in ("name", "entrypoint", "settings")}
    assert "recomputed locally and verified" in capsys.readouterr().out


@pytest.mark.parametrize("mutate,why", [
    (lambda b: b.update(status="PROPOSED", approval=None), "not APPROVED"),
    (lambda b: b["ops"][0].update(value=9), "bundle_hash"),
    (lambda b: b.update(schema="other/1"), "release-bundle"),
    (lambda b: b["provenance"]["validation"].update(decision="FAIL"), "bundle_hash"),
])
def test_release_patch_refuses_an_altered_or_unapproved_bundle(approved_bundle, mutate, why, capsys) -> None:
    e = approved_bundle
    b = json.loads(json.dumps(e["bundle"]))
    mutate(b)
    p = e["dir"] / "bad.json"
    p.write_text(json.dumps(b))
    out = e["dir"] / "candidate.json"
    assert rel.main(args(e, "--out", str(out), bundle=p)) == 2
    assert why in capsys.readouterr().err and not out.exists()


def test_release_patch_refuses_a_bundle_that_is_not_approved_yet(approved_bundle, capsys) -> None:
    e = approved_bundle
    assert rel.main(args(e, "--out", str(e["dir"] / "c.json"), bundle=e["unapproved"])) == 2
    assert "not APPROVED" in capsys.readouterr().err


def test_release_patch_refuses_a_different_baseline_or_surface(approved_bundle, capsys) -> None:
    e = approved_bundle
    base = json.loads((e["dir"] / "baseline.json").read_text())
    (e["dir"] / "baseline.json").write_text(json.dumps({**base, "settings": {**base["settings"], "top_k": 7}}))
    assert rel.main(args(e, "--out", str(e["dir"] / "c.json"))) == 2
    assert "not the experiment's baseline" in capsys.readouterr().err
    (e["dir"] / "baseline.json").write_text(json.dumps(base))
    spec = json.loads((e["dir"] / "surface.json").read_text())
    spec["settings"][0]["max"] = 999
    (e["dir"] / "surface.json").write_text(json.dumps(spec))
    assert rel.main(args(e, "--out", str(e["dir"] / "c.json"))) == 2
    assert "differs from the local declaration" in capsys.readouterr().err


def _repo(tmp: Path) -> Path:
    r = tmp / "repo"
    r.mkdir()
    for a in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"], ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", str(r), *a], check=True)
    (r / "README").write_text("x\n")
    subprocess.run(["git", "-C", str(r), "add", "README"], check=True)
    subprocess.run(["git", "-C", str(r), "commit", "-q", "-m", "init"], check=True)
    return r


def _serve(monkeypatch, served: dict[str, Any], tmp: Path) -> list[str]:
    from agenttrace_runner import credentials as cred

    monkeypatch.setattr(cred, "supervisor_client", lambda *a, **k: httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=served))))
    key = tmp / "read.key"
    key.write_text("at_read_" + "k" * 40)
    key.chmod(0o600)
    return ["--endpoint", "https://127.0.0.1:9", "--api-key-file", str(key)]


def test_release_patch_commits_on_a_new_local_branch_and_never_pushes(approved_bundle, monkeypatch, capsys) -> None:
    e = approved_bundle
    repo = _repo(e["dir"])
    online = [*_serve(monkeypatch, dict(e["bundle"]), e["dir"]), "--proposal", e["rp"]["id"]]
    with pytest.raises(SystemExit):  # a commit claims an approval: it must be confirmed with AgentTrace
        rel.main(args(e, "--git-repo", str(repo), "--git-path", "c.json", "--git-branch", "b0"))
    rc = rel.main(args(e, *online, "--git-repo", str(repo), "--git-path", "configs/agent.json", "--git-branch",
                       "agenttrace/release-1"))
    assert rc == 0, capsys.readouterr().err
    out = capsys.readouterr().out
    assert "nothing pushed" in out and "gh pr create --head agenttrace/release-1" in out
    log = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%B"], capture_output=True, text=True).stdout
    assert "Held-out validation" in log and "PASS" in log and "Approved by key:approver" in log
    assert json.loads((repo / "configs/agent.json").read_text())["settings"] == e["bundle"]["candidate"]["settings"]
    assert subprocess.run(["git", "-C", str(repo), "remote"], capture_output=True, text=True).stdout == ""
    # an existing branch, a dirty tree and a path outside the repository are refused
    assert rel.main(args(e, *online, "--git-repo", str(repo), "--git-path", "configs/agent.json", "--git-branch",
                         "agenttrace/release-1")) == 2
    (repo / "dirty").write_text("x")
    assert rel.main(args(e, *online, "--git-repo", str(repo), "--git-path", "c.json", "--git-branch", "b2")) == 2
    (repo / "dirty").unlink()
    assert rel.main(args(e, *online, "--git-repo", str(repo), "--git-path", "../outside.json", "--git-branch",
                         "b3")) == 2
    assert not (e["dir"] / "outside.json").exists()
    assert rel.main(args(e, *online, "--git-repo", str(repo), "--git-path", "c.json", "--git-branch=-x")) == 2


def test_release_patch_checks_the_bundle_and_its_status_against_agenttrace(approved_bundle, monkeypatch, capsys) -> None:
    e = approved_bundle
    served = dict(e["bundle"])
    extra = [*_serve(monkeypatch, served, e["dir"]), "--proposal", e["rp"]["id"]]
    assert rel.main(args(e, "--out", str(e["dir"] / "c.json"), *extra)) == 0
    served["candidate"] = {**served["candidate"], "settings": {"top_k": 1}}
    assert rel.main(args(e, "--out", str(e["dir"] / "c2.json"), *extra)) == 2
    assert "differs from what AgentTrace serves" in capsys.readouterr().err
    # withdrawn on the server, while the local copy still says APPROVED: refused (the file's status is not hashed)
    served.clear()
    served.update({**e["bundle"], "status": "WITHDRAWN", "approval": None})
    out = e["dir"] / "c3.json"
    assert rel.main(args(e, "--out", str(out), *extra)) == 2
    assert "reports this release as WITHDRAWN" in capsys.readouterr().err and not out.exists()


def test_release_patch_refuses_a_released_or_withdrawn_status_offline(approved_bundle, capsys) -> None:
    e = approved_bundle
    for status in ("RELEASED", "WITHDRAWN"):
        p = e["dir"] / f"{status}.json"
        p.write_text(json.dumps({**e["bundle"], "status": status}))
        assert rel.main(args(e, "--out", str(e["dir"] / "c.json"), bundle=p)) == 2
        assert "not APPROVED" in capsys.readouterr().err


def test_the_sdk_sends_a_config_hash_for_production_attribution() -> None:
    from agenttrace_sdk.v3 import V3Client, trace_run

    sent: list[dict[str, Any]] = []
    client = V3Client(endpoint="http://127.0.0.1:9", source="s", agent_id="a")
    client.emit = lambda ev: sent.append(ev)  # type: ignore[method-assign]
    with trace_run(client, "run", config_hash="a" * 64):
        pass
    assert all(ev.get("config_hash") == "a" * 64 for ev in sent if ev["type"] == "run")
    with pytest.raises(ValueError), trace_run(client, "run", config_hash="not-a-hash"):
        pass
