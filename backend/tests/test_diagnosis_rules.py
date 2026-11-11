"""Unit tests for diagnosis rules and LLM-hypothesis validation on constructed evidence."""

from __future__ import annotations

from typing import Any

from app.core.errors import ErrorCategory
from app.diagnosis.investigator import contradiction
from app.diagnosis.rules import apply_rules


def evidence(*, failed=(), cites=(), used=(), evaluation=None, llm=()) -> dict[str, Any]:
    return {
        "trace": {"status": "COMPLETED", "execution_output": {"citations": list(cites)}},
        "failed": {"failed": list(failed), "earliest_error": failed[0] if failed else None, "error_chain": []},
        "tools": {"errors": [], "repeated_calls": [], "tool_calls": 5},
        "model": {"llm_calls": list(llm), "failed_validations": []},
        "retrieval": {"searches": [], "stages": [], "retrieved_passage_ids": list(used), "passages_used": list(used)},
        "evaluation": evaluation or {"evaluated": False},
    }


GROUNDING_FAIL = {"span_id": "a" * 16, "parent_span_id": "b" * 16, "name": "grounding_check", "offset_ms": 10,
                  "error_category": "invalid_citation", "error_message": "1 citation(s)… [bess-spec#5]"}


def test_bracketed_retrieved_citation_is_diagnosed_as_format_error() -> None:
    ev = evidence(failed=[GROUNDING_FAIL], used=["bess-spec#5"],
                  cites=[{"passage_id": "[bess-spec#5]", "exists": False, "retrieved_in_run": False}])
    f = apply_rules(ev)[0]
    assert f.rule_id == "R13b_malformed_citation_id" and f.category == ErrorCategory.INVALID_CITATION
    assert "not a fabricated source" in f.hypothesis


def test_truly_fabricated_citation_keeps_generic_rule() -> None:
    ev = evidence(failed=[GROUNDING_FAIL], used=["bess-spec#1"],
                  cites=[{"passage_id": "bess-spec#7", "exists": False, "retrieved_in_run": False}])
    assert apply_rules(ev)[0].rule_id == "R13_invalid_citation"
    # brackets around a passage that was NOT retrieved are not excused either
    ev2 = evidence(failed=[GROUNDING_FAIL], used=["bess-spec#1"],
                   cites=[{"passage_id": "[bess-spec#5]", "exists": False, "retrieved_in_run": False}])
    assert apply_rules(ev2)[0].rule_id == "R13_invalid_citation"


def _eval(correctness="partial", mrr=1.0, recall=1.0):
    return {"evaluated": True, "passed": False, "answerable": True, "correctness": correctness,
            "relevant_passages": {"kiec-overview#4": 2, "kiec-overview#1": 1},
            "retrieval": {"mrr@5": mrr, "recall@10": recall},
            "correctness_detail": {"missing_groups": [["switching", "frequency", "outage"]]}}


def test_synthesis_omission_when_evidence_was_in_context() -> None:
    llm = [{"span_id": "c" * 16, "name": "llm.synthesize_answer"}]
    f = apply_rules(evidence(used=["kiec-overview#4"], evaluation=_eval(), llm=llm))[0]
    assert f.rule_id == "R22_synthesis_omission" and f.evidence_span_ids == ["c" * 16]
    assert "switching" in f.observed
    # not applicable when the relevant passage never reached the synthesizer
    assert not [x for x in apply_rules(evidence(used=["x#1"], evaluation=_eval(), llm=llm))
                if x.rule_id == "R22_synthesis_omission"]


def test_contradiction_checks() -> None:
    ev = evidence(evaluation=_eval(mrr=1.0, recall=1.0))
    assert contradiction(ErrorCategory.INCORRECT_RANKING, ev)
    assert contradiction(ErrorCategory.RETRIEVAL_MISS, ev)
    assert contradiction(ErrorCategory.PROVIDER_TIMEOUT, ev)  # nothing recorded
    assert contradiction(ErrorCategory.INCORRECT_ANSWER, ev) is None
    assert contradiction(ErrorCategory.INCORRECT_RANKING, evidence(evaluation=_eval(mrr=0.0, recall=1.0))) is None
