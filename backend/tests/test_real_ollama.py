"""Real provider tests: genuine model calls through Ollama. Skipped when Ollama is unavailable.
These verify that the full stack works with a real model, not answer quality on the benchmark."""

from __future__ import annotations

import pytest

from app.core.config import get_settings
from app.core.errors import AgentTraceError
from app.execution.runtime import get_provider
from tests.test_execution_db import _run

pytestmark = [pytest.mark.ollama, pytest.mark.db, pytest.mark.ml]


@pytest.fixture(scope="module", autouse=True)
def require_ollama():
    try:
        models = get_provider().list_models(timeout_s=2)
    except AgentTraceError as exc:
        pytest.skip(f"Ollama unavailable: {exc}")
    if get_settings().default_model not in models:
        pytest.skip(f"model {get_settings().default_model} not pulled")


def test_real_research_agent_run(factory) -> None:
    status, ex, tr, spans = _run(factory, "What was the root cause of the turbine T4 gearbox failure?",
                                 retrieval_strategy="hybrid_rerank", max_followups=1)
    assert status == "COMPLETED", ex.error_message
    llm = [s for s in spans if s.kind == "llm"]
    assert llm and all(s.input_tokens and s.output_tokens for s in llm)  # real provider-reported counts
    assert tr.model_name == get_settings().default_model and tr.cost_usd is None
    assert ex.output["citations"], "real model should cite at least one passage"
    assert "lubrication" in ex.output["answer"].lower()


def test_real_provider_timeout_is_recorded(factory) -> None:
    status, ex, _tr, spans = _run(factory, "What is the rated power of the Gullhaven battery?", fault="provider_timeout")
    assert status == "FAILED" and ex.error_category == "provider_timeout"
    failing = [s for s in spans if s.kind == "llm" and s.status == "ERROR"]
    assert failing and failing[0].error_category == "provider_timeout"
