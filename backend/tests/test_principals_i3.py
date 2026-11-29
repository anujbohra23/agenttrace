"""Independent approval across identity types: one person must not create with an API key and approve as a user.

The bypass this closes: in oidc mode an administrator creates a service key in the admin UI (the key records
``created_by = user:<id>``), creates an experiment (or requests proposals) with that key, then approves (or reviews)
it as themselves. The principals differ as strings (``key:svc`` vs ``user:<id>``) but it is one person."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import text, update

from app.auth.principals import responsible_people, same_person
from app.core.config import get_settings
from app.db.models import ApiKey, ImprovementExperiment, ProposalGeneration
from app.db.session import session_scope
from app.improve import experiments as xp
from app.improve import proposals as pr
from tests.test_experiments_i3 import create, lab  # noqa: F401 - fixtures
from tests.test_proposals_i2 import cand, env, generate, ready  # noqa: F401 - fixtures

pytestmark = pytest.mark.db
OIDC_U1 = {"mode": "oidc", "actor": "user:u1", "user_id": "u1"}
OIDC_U2 = {"mode": "oidc", "actor": "user:u2", "user_id": "u2"}


def _key_made_by(e: dict[str, Any], name: str, creator: str) -> None:
    with session_scope(e["factory"]) as s:
        s.execute(update(ApiKey).where(ApiKey.name == name).values(created_by=creator))


def _experiment(e: dict[str, Any]) -> str:
    r = create(e)  # created with the operator key: created_by = key:ops
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def test_an_admin_cannot_approve_an_experiment_created_with_a_key_they_made(lab) -> None:  # noqa: F811
    xid = _experiment(lab)
    _key_made_by(lab, "ops", "user:u1")  # the admin UI records who created a key
    with session_scope(lab["factory"]) as s, pytest.raises(xp.ExperimentError) as exc:
        xp.approve(s, OIDC_U1, xid, actor="user:u1", note=None)
    assert exc.value.code == "self_approval"
    with session_scope(lab["factory"]) as s:  # someone else can
        x, changed = xp.approve(s, OIDC_U2, xid, actor="user:u2", note=None)
        assert changed and x.authorization["experiment"]["self_approval"] is False


def test_the_dev_flag_still_allows_a_recorded_self_approval_outside_oidc(lab, monkeypatch) -> None:  # noqa: F811
    xid = _experiment(lab)
    _key_made_by(lab, "ops", "user:u1")
    monkeypatch.setattr(get_settings(), "allow_self_approval", True)
    with session_scope(lab["factory"]) as s, pytest.raises(xp.ExperimentError):
        xp.approve(s, OIDC_U1, xid, actor="user:u1", note=None)  # never in oidc mode, whatever the flag
    with session_scope(lab["factory"]) as s:
        x, _ = xp.approve(s, {"mode": "token", "actor": "user:u1"}, xid, actor="user:u1", note=None)
        assert x.authorization["experiment"]["self_approval"] is True  # allowed, and recorded as such


def test_cli_created_keys_keep_local_development_unchanged(lab) -> None:  # noqa: F811
    xid = _experiment(lab)
    _key_made_by(lab, "ops", "cli:developer")
    _key_made_by(lab, "approver", "cli:developer")  # the same shell user made both keys, as on a dev machine
    r = lab["c"].post(f"/api/v3/improvement-experiments/{xid}/approve", json={},
                      headers={"Authorization": f"Bearer {lab['keys']['approver']}"})
    assert r.status_code == 200, r.text


def test_a_person_cannot_review_proposals_they_requested_through_a_key(ready, monkeypatch) -> None:  # noqa: F811
    g = generate(ready, monkeypatch, {"candidates": [cand("Fewer", [{"op": "set_setting", "path": "top_k", "value": 3}])]})
    pid = g["proposals"][0]["id"]
    with session_scope(ready["factory"]) as s:
        assert s.get(ProposalGeneration, g["id"]).requested_by == "key:ops"  # type: ignore[union-attr]
    _key_made_by(ready, "ops", "user:u1")
    with session_scope(ready["factory"]) as s, pytest.raises(pr.ProposalError) as exc:
        pr.review(s, pid, decision="approve", actor="user:u1", note=None, auth=OIDC_U1)
    assert exc.value.code == "self_review"
    with session_scope(ready["factory"]) as s:
        _p, changed = pr.review(s, pid, decision="approve", actor="user:u2", note=None, auth=OIDC_U2)
        assert changed


def test_responsible_people(lab) -> None:  # noqa: F811
    with session_scope(lab["factory"]) as s:
        s.execute(update(ApiKey).where(ApiKey.name == "ops").values(created_by="user:u1"))
        s.add(ApiKey(id="f" * 32, name="ops", key_hash="0" * 64, scopes=["read"], created_by="user:u3"))  # same name
        s.flush()
        assert responsible_people(s, "key:ops") == {"key:ops", "user:u1", "user:u3"}
        assert responsible_people(s, "user:u9") == {"user:u9"}
        assert responsible_people(s, "local-user") == {"local-user"}
        assert same_person(s, "key:ops", "user:u3") and not same_person(s, "key:ops", "user:u2")
        assert not same_person(s, None, "user:u1")
        s.execute(text("SELECT 1"))
    with session_scope(lab["factory"]) as s:  # historical approval records are never rewritten by this
        assert s.query(ImprovementExperiment).filter(ImprovementExperiment.authorization.is_not(None)).count() == 0
