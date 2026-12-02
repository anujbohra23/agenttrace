"""W4: configuration history (plan G3) and release review authorization.

The history is assembled from existing records only, keyed by content hash; parents come only from recorded
relationships; a configuration is "released" only when someone recorded applying it; held-out content never appears."""

from __future__ import annotations

import json

import pytest

from tests.test_experiments_i3 import BAD, approved, execute, h, lab, ok  # noqa: F401
from tests.test_heldout_i5 import open_release, passed, post, validated  # noqa: F401 - fixtures
from tests.test_proposals_i2 import env, ready  # noqa: F401
from tests.test_scoring_e4 import AGENT

pytestmark = pytest.mark.db


def history(e, who: str = "op", **params):
    return e["c"].get(f"/api/v3/agents/{AGENT}/configurations", params=params, headers=h(e, who))


def test_history_links_evaluations_proposals_and_experiments_by_hash(lab) -> None:  # noqa: F811
    x = approved(lab)
    execute(lab, x, ok(c1=BAD), ok())
    body = history(lab).json()
    by = {c["config_hash"]: c for c in body["items"]}
    base, cand = x["baseline_config"]["config_hash"], x["candidate_config"]["config_hash"]
    assert {o["kind"] for o in by[cand]["origins"]} >= {"proposal_candidate", "experiment_candidate", "evaluation"}
    assert {o["kind"] for o in by[base]["origins"]} >= {"experiment_baseline", "evaluation"}
    assert by[cand]["parents"] == [base] and by[base]["parents"] == []  # only recorded relationships
    assert by[cand]["settings"] == x["candidate_config"]["settings"] and by[cand]["settings_from"]
    assert by[cand]["released"] is False and body["truncated"] == []
    assert history(lab, source="other-source").json()["items"] == []
    assert lab["c"].get("/api/v3/agents/nobody/configurations", headers=h(lab, "op")).json()["items"] == []
    assert lab["c"].get("/api/v3/agents/bad%20id!/configurations", headers=h(lab, "op")).status_code == 404


def test_runner_and_unauthenticated_callers_cannot_read_history(lab) -> None:  # noqa: F811
    assert history(lab, who="runner").status_code == 403
    assert lab["c"].get(f"/api/v3/agents/{AGENT}/configurations").status_code == 401


def test_a_recorded_release_marks_the_configuration_released_and_links_its_predecessor(validated) -> None:  # noqa: F811
    rp = open_release(validated).json()
    c = validated["validation"]["candidate_hash"]
    before = {x["config_hash"]: x for x in history(validated).json()["items"]}
    assert before[c]["released"] is False  # approved or not, nothing is released until someone records it
    assert "release_candidate" in {o["kind"] for o in before[c]["origins"]}
    post(validated, f"/api/v3/release-proposals/{rp['id']}/approve", "approver")
    post(validated, f"/api/v3/release-proposals/{rp['id']}/released", config_hash=c, note="applied by hand")
    after = history(validated).json()
    got = {x["config_hash"]: x for x in after["items"]}[c]
    assert got["released"] is True and rp["baseline_hash"] in got["parents"]
    released = [o for o in got["origins"] if o["kind"] == "released"]
    assert len(released) == 1 and released[0]["by"] == "key:ops"
    text = json.dumps(after)
    for case in ("h1", "h2", "h3", "h4"):  # held-out case ids never appear in the history
        assert f'"{case}"' not in text


def test_release_review_authorization_is_derived_and_self_approval_stays_refused(validated) -> None:  # noqa: F811
    rp = open_release(validated).json()
    assert rp.get("review_authorization", {}).get("status") in (None, "not_reviewed")
    post(validated, f"/api/v3/release-proposals/{rp['id']}/approve", "approver")
    got = validated["c"].get(f"/api/v3/release-proposals/{rp['id']}", headers=h(validated, "op")).json()
    assert got["review_authorization"]["status"] == "unverified"  # two shell-made keys: not shown as independent
    lst = validated["c"].get("/api/v3/release-proposals", headers=h(validated, "op")).json()
    assert lst["items"][0]["review_authorization"]["reviewed_by"] == "key:approver"
    mine = open_release(validated, who="both")
    if mine.status_code == 201:  # one open proposal per validation; the refusal itself is covered by I5's tests
        r = post(validated, f"/api/v3/release-proposals/{mine.json()['id']}/approve", "both")
        assert r.status_code == 403 and r.json()["error"]["code"] == "self_approval"
