"""W1: a trace recorded by an improvement experiment's evaluation is linked to the experiment, with its role
(baseline or candidate) and the experiment's own stored gate verdict and measured outcome (copied, never recomputed)."""

from __future__ import annotations

import pytest

from tests.test_experiments_i3 import BAD, approved, conclude, execute, h, lab, ok  # noqa: F401
from tests.test_proposals_i2 import env, ready  # noqa: F401

pytestmark = pytest.mark.db


def test_experiment_traces_carry_their_role_and_the_stored_verdict(lab) -> None:  # noqa: F811
    x = approved(lab)
    ev_id = execute(lab, x, ok(c1=BAD), ok())
    y = conclude(lab, x)
    runs = lab["c"].get(f"/api/v3/evaluations/{ev_id}/runs", headers=h(lab, "op")).json()["items"]
    by = {(r["config_name"], r["case_id"]): r["trace_id"] for r in runs}
    for cfg, role in ((x["baseline_config"]["name"], "baseline"), (x["candidate_config"]["name"], "candidate")):
        body = lab["c"].get(f"/api/v3/traces/{by[(cfg, 'c1')]}/evaluation-runs", headers=h(lab, "op")).json()
        (item,) = body["items"]
        xx = item["experiment"]
        assert xx["id"] == x["id"] and xx["role"] == role and xx["purpose"] == "improvement"
        assert xx["gate_verdict"] == y["results"]["gate_verdict"]["verdict"]
        assert xx["measured_outcome"] == y["results"]["measured_outcome"]
        assert item["run"]["config_name"] == cfg and item["scorings"], "the conclusion scored the evaluation"
