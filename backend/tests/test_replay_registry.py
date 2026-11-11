"""Replay engine and configuration registry (PostgreSQL, scripted LLM)."""

from __future__ import annotations

import pytest
from sqlalchemy import func, select, update

from app.db.models import AgentConfigVersion, ConfigAuditEvent, Execution, Replay, ReplayCheckpoint, Span, Trace
from app.db.session import session_scope
from app.execution.service import ExecutionRequestError
from app.registry import service as registry
from app.replay.service import ReplayError, create_replay, reconstruct, run_replay
from tests.test_execution_db import _run

pytestmark = pytest.mark.db
Q09 = "How are responsibilities divided between Island Grid Services and KIEC?"


# ---- registry ----------------------------------------------------------------------------------


def test_baseline_registered_and_active(factory) -> None:
    with session_scope(factory) as s:
        act, v = registry.get_active(s, "research_agent")
        assert v.version == 1 and v.source == "baseline" and act.revision == 1
        assert v.prompt_hashes["synthesize"]


def test_register_is_idempotent_and_versions_increment(factory) -> None:
    with session_scope(factory) as s:
        a, created_a = registry.register_version(s, "research_agent", {"synthesis_instructions": ["complete_all_parts"]},
                                                 source="manual", actor="t")
        b, created_b = registry.register_version(s, "research_agent", {"synthesis_instructions": ["complete_all_parts"]},
                                                 source="manual", actor="t")
        assert a.id == b.id and created_a and not created_b and a.version == 2
        with pytest.raises(ExecutionRequestError):
            registry.register_version(s, "research_agent", {"top_k": 999}, source="manual", actor="t")


def test_promote_rollback_audit_and_concurrency(factory) -> None:
    with session_scope(factory) as s:
        base = registry.get_active(s, "research_agent")[1]
        v2, _ = registry.register_version(s, "research_agent", {"synthesis_instructions": ["citation_format"]},
                                          source="manual", actor="t")
        unapproved, _ = registry.register_version(s, "research_agent", {"top_k": 7}, source="manual", actor="t")
        registry.promote(s, "research_agent", v2.id, expected_revision=1, actor="alice", reason="test")
    with session_scope(factory) as s:  # stale revision -> conflict, nothing changes
        with pytest.raises(registry.ConcurrencyConflict):
            registry.promote(s, "research_agent", unapproved.id, expected_revision=1, actor="bob")
    with session_scope(factory) as s:
        with pytest.raises(ExecutionRequestError):  # never-approved version can't be a rollback target
            registry.rollback(s, "research_agent", unapproved.id, expected_revision=2, actor="bob")
        registry.rollback(s, "research_agent", base.id, expected_revision=2, actor="bob", reason="revert")
    with session_scope(factory) as s:
        act, v = registry.get_active(s, "research_agent")
        assert v.id == base.id and act.revision == 3
        events = [e.event for e in s.scalars(select(ConfigAuditEvent).order_by(ConfigAuditEvent.id))]
        assert events[-2:] == ["promoted", "rolled_back"]
        assert s.scalar(select(func.count()).select_from(AgentConfigVersion)) == 3  # nothing deleted


def test_ordinary_runs_use_active_config_and_keep_their_snapshot(factory, scripted) -> None:
    with session_scope(factory) as s:
        v2, _ = registry.register_version(s, "research_agent", {"synthesis_instructions": ["complete_all_parts"]},
                                          source="manual", actor="t")
        registry.promote(s, "research_agent", v2.id, expected_revision=1, actor="t")
        cfg, vid = registry.resolve_run_config(s, "research_agent", {})
        assert vid == v2.id and cfg["synthesis_instructions"] == ["complete_all_parts"]
        cfg2, vid2 = registry.resolve_run_config(s, "research_agent", {"top_k": 3})
        assert vid2 is None and cfg2["top_k"] == 3  # overrides are not attributed to the version
        _, vid3 = registry.resolve_run_config(s, "research_agent", {"top_k": cfg["top_k"]})
        assert vid3 == v2.id  # override equal to the active value changes nothing


# ---- replay ------------------------------------------------------------------------------------------


def _source(factory, **cfg):
    _, ex, tr, spans = _run(factory, Q09, **cfg)
    return ex, tr, spans


def test_checkpoint_is_captured(factory, scripted) -> None:
    ex, _, _ = _source(factory)
    with session_scope(factory) as s:
        ck = s.scalar(select(ReplayCheckpoint).where(ReplayCheckpoint.execution_id == ex.id))
        assert ck is not None and ck.stage == "pre_synthesis" and ck.state["passages"]
        assert set(ck.state["retrieved_ids"]) >= {p["passage_id"] for p in ck.state["passages"]}
        tr = s.get(Trace, ex.trace_id)
        assert tr.attributes["provenance"]["corpus_hash"] and tr.attributes["provenance"]["prompt_hashes"]


def test_reconstruction_is_read_only(factory, scripted) -> None:
    ex, tr, _spans = _source(factory)
    calls = len(scripted.calls)
    with session_scope(factory) as s:
        n_exec = s.scalar(select(func.count()).select_from(Execution))
        rp, _ = create_replay(s, tr.id, mode="reconstruction")
        assert rp.status == "COMPLETED" and rp.new_execution_id is None
        rec = rp.reconstruction
        assert rec["answer"] == ex.output["answer"] and rec["replay_support"]["stage_synthesis"]
        assert s.scalar(select(func.count()).select_from(Execution)) == n_exec
    assert len(scripted.calls) == calls  # no model call


def test_full_replay_preserves_source_and_records_provenance(factory, scripted) -> None:
    ex, tr, spans = _source(factory)
    with session_scope(factory) as s:
        rp, _ = create_replay(s, tr.id, mode="full", overrides={"retrieval_strategy": "bm25", "top_k": 3},
                              enqueue=False)
        rid = rp.id
    assert run_replay(factory, rid) == "COMPLETED"
    with session_scope(factory) as s:
        rp = s.get(Replay, rid)
        assert rp.new_trace_id != tr.id and rp.config_diff == {"top_k": {"from": 5, "to": 3}}
        assert rp.provenance["executed_operations"][0] == "plan" and rp.provenance["replay_provenance"]
        c = rp.comparison
        assert c["case"]["case_key"] == "multi-09" and c["verdict"] in ("fixed", "broke", "same_outcome")
        assert c["original"]["trace_id"] == tr.id and "not evidence" in c["note"]
        # source untouched
        src = s.get(Execution, ex.id)
        assert src.output == ex.output and src.status == "COMPLETED"
        assert s.scalar(select(func.count()).select_from(Span).where(Span.trace_id == tr.id)) == len(spans)
        new_tr = s.get(Trace, rp.new_trace_id)
        assert new_tr.attributes["replay"]["source_trace_id"] == tr.id


def test_stage_replay_reuses_evidence_and_reruns_only_synthesis(factory, scripted) -> None:
    ex, tr, _ = _source(factory)
    with session_scope(factory) as s:
        rp, _ = create_replay(s, tr.id, mode="stage_synthesis",
                              overrides={"synthesis_instructions": ["complete_all_parts"]}, enqueue=False)
        rid = rp.id
    calls = len(scripted.calls)
    assert run_replay(factory, rid) == "COMPLETED"
    assert [c["schema"] for c in scripted.calls[calls:]] == ["DraftAnswer"]  # only synthesis hit the model
    with session_scope(factory) as s:
        rp = s.get(Replay, rid)
        new_nodes = rp.comparison["replay"]["node_path"]
        assert new_nodes == ["node.synthesize", "node.verify"]
        assert rp.comparison["replay"]["passages_used"] == ex.output["passages_used"]
        assert "complete_all_parts" in str(rp.comparison["config_diff"])
    assert "Additional instructions" in scripted.calls[-1]["messages"][-1]["content"]
    assert "Answer every part of the question explicitly" in scripted.calls[-1]["messages"][-1]["content"]


@pytest.mark.parametrize("overrides,category", [
    ({"top_k": 3}, "invalid_replay_boundary"),               # changes retrieval: old evidence invalid
    ({"model": "llama3.2:3b"}, "invalid_replay_boundary"),   # model also drives planning
])
def test_stage_replay_boundary_is_enforced(factory, scripted, overrides, category) -> None:
    _, tr, _ = _source(factory)
    with session_scope(factory) as s, pytest.raises(ReplayError) as e:
        create_replay(s, tr.id, mode="stage_synthesis", overrides=overrides, enqueue=False)
    assert e.value.category == category


def test_missing_checkpoint_and_unknown_corpus_fail_explicitly(factory, scripted) -> None:
    ex, tr, _ = _source(factory)
    with session_scope(factory) as s:  # simulate a pre-v2 playground trace
        s.query(ReplayCheckpoint).filter(ReplayCheckpoint.execution_id == ex.id).delete()
        s.execute(update(Trace).where(Trace.id == tr.id).values(attributes={}))
    with session_scope(factory) as s:
        with pytest.raises(ReplayError) as e1:
            create_replay(s, tr.id, mode="stage_synthesis", overrides={"synthesis_instructions": ["quote_figures"]})
        assert e1.value.category in ("missing_corpus_version", "missing_checkpoint")
        with pytest.raises(ReplayError) as e2:
            create_replay(s, tr.id, mode="full")
        assert e2.value.category == "missing_corpus_version"
        rp, _ = create_replay(s, tr.id, mode="full", acknowledge_unverified_corpus=True, enqueue=False)
        assert rp.provenance["corpus_unverified_override"] is True
        rec = reconstruct(s, tr.id)
        assert rec["replay_support"]["stage_synthesis"] is False and rec["missing"]


def test_provider_failure_during_replay_is_reported(factory, scripted, monkeypatch) -> None:
    from app.core.errors import ProviderConnectionError

    _, tr, _ = _source(factory)
    with session_scope(factory) as s:
        rp, _ = create_replay(s, tr.id, mode="full", overrides={"top_k": 4}, enqueue=False)
        rid = rp.id

    def down(*a, **k):
        raise ProviderConnectionError("down")
    monkeypatch.setattr(scripted, "chat", down)
    assert run_replay(factory, rid) == "FAILED"
    with session_scope(factory) as s:
        rp = s.get(Replay, rid)
        assert rp.error_category == "provider_connection" and rp.comparison["verdict"] == "inconclusive"


def test_invalid_candidate_and_unsupported_agent(factory, scripted) -> None:
    _, tr, _ = _source(factory)
    with session_scope(factory) as s:
        with pytest.raises(ReplayError) as e:
            create_replay(s, tr.id, mode="full", overrides={"top_k": 99})
        assert e.value.category == "incompatible_configuration"
        with pytest.raises(ReplayError):
            create_replay(s, "nope", mode="full")
