"""W2: an evaluation's improvement experiment is found by ``evaluation_id`` (the evaluation detail page lists it)."""

from __future__ import annotations

import pytest

from tests.test_experiments_i3 import approved, execute, h, lab, ok  # noqa: F401
from tests.test_proposals_i2 import env, ready  # noqa: F401

pytestmark = pytest.mark.db


def test_experiments_filter_by_evaluation(lab) -> None:  # noqa: F811
    x = approved(lab)
    ev_id = execute(lab, x, ok(), ok())
    got = lab["c"].get("/api/v3/improvement-experiments", params={"evaluation_id": ev_id}, headers=h(lab, "op")).json()
    assert [i["id"] for i in got["items"]] == [x["id"]]
    none = lab["c"].get("/api/v3/improvement-experiments", params={"evaluation_id": "0" * 32}, headers=h(lab, "op"))
    assert none.json()["items"] == []
    assert lab["c"].get("/api/v3/improvement-experiments", params={"evaluation_id": "bad"},
                        headers=h(lab, "op")).status_code == 422
