"""Citation verification: format canonicalisation must not weaken grounding checks."""

from __future__ import annotations

import pytest

from app.core.config import get_settings
from app.retrieval.corpus import load_corpus
from app.retrieval.pipeline import RetrievalEngine
from research_agent.faults import FaultInjector
from research_agent.schemas import VerifyCitationArgs
from research_agent.tools import ResearchTools, canonical_passage_id

CLAIM = "The site reserves space for three additional enclosures adding 6 MWh of energy capacity."


@pytest.fixture(scope="module")
def tools() -> ResearchTools:
    engine = RetrievalEngine(load_corpus(get_settings().corpus_dir), "unused", "unused")
    t = ResearchTools(engine, None, 20, None, FaultInjector(None))  # type: ignore[arg-type]
    t.retrieved_ids = {"bess-spec#5"}
    return t


@pytest.mark.parametrize("raw,expected", [
    ("bess-spec#5", ("bess-spec#5", False)),
    ("[bess-spec#5]", ("bess-spec#5", True)),        # observed real model output (multi-04)
    (" [ bess-spec#5 ] ", ("bess-spec#5", True)),
    ("[[bess-spec#5]]", ("[[bess-spec#5]]", False)),  # only one bracket pair is stripped
    ("bess-spec 5", ("bess-spec 5", False)),
])
def test_canonical_passage_id(raw, expected) -> None:
    assert canonical_passage_id(raw) == expected


def test_bracketed_real_citation_is_valid_but_flagged(tools) -> None:
    out = tools.verify_citation(VerifyCitationArgs(passage_id="[bess-spec#5]", claim=CLAIM))
    assert out["exists"] and out["retrieved_in_run"] and out["supported"]
    assert out["format_issue"] is True and out["raw_passage_id"] == "[bess-spec#5]"


@pytest.mark.parametrize("raw", ["[bess-spec#7]", "bess-spec#7", "bess-spec 5", "[[bess-spec#5]]"])
def test_fabricated_or_malformed_ids_still_fail(tools, raw) -> None:
    out = tools.verify_citation(VerifyCitationArgs(passage_id=raw, claim=CLAIM))
    assert out["exists"] is False and out["supported"] is False


def test_bracketing_does_not_bypass_retrieved_in_run_or_support(tools) -> None:
    not_retrieved = tools.verify_citation(VerifyCitationArgs(passage_id="[bess-spec#1]", claim=CLAIM))
    assert not_retrieved["exists"] and not not_retrieved["retrieved_in_run"] and not not_retrieved["supported"]
    unsupported = tools.verify_citation(VerifyCitationArgs(passage_id="[bess-spec#5]", claim="The ferry costs 34 EUR."))
    assert unsupported["supported"] is False
