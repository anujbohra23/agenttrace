"""The real external ReAct agent entrypoint with a deterministic, rule-based chat model in place of the LLM.

Used by the runner tests inside case-worker subprocesses: the real upstream graph, harness, fixture server,
LangGraph instrumentation, AgentTrace ingest and policies all run; only the model is scripted. Orchestration only:
this says nothing about model quality.
"""

from __future__ import annotations

import dataclasses
import importlib
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from agenttrace_runner.interface import AgentOutput
from agenttrace_runner.tools import ToolSet
from runner_examples import react_entrypoint


class RuleScriptedModel(BaseChatModel):
    """Search first; after a tool error search once more, then give up; otherwise quote the search result."""

    @property
    def _llm_type(self) -> str:
        return "rule-scripted"

    def bind_tools(self, tools: Any, **kw: Any) -> RuleScriptedModel:  # the upstream graph binds its TOOLS
        return self

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kw: Any) -> ChatResult:
        question = next(str(m.content) for m in messages if isinstance(m, HumanMessage))
        tool_msgs = [m for m in messages if isinstance(m, ToolMessage)]
        if not tool_msgs or ("error" in str(tool_msgs[-1].content).lower() and len(tool_msgs) < 2):
            n = len(tool_msgs) + 1
            msg = AIMessage(content="", tool_calls=[{"name": "search", "args": {"query": question}, "id": f"call_{n}"}])
        elif "error" in str(tool_msgs[-1].content).lower():
            msg = AIMessage(content="I could not retrieve the information because the search tool failed.")
        else:
            msg = AIMessage(content=f"According to the search results: {tool_msgs[-1].content}")
        return ChatResult(generations=[ChatGeneration(message=msg)])


def _scripted_run(input: dict[str, Any], config: dict[str, Any], tools: ToolSet) -> AgentOutput:
    upstream_graph = importlib.import_module("react_agent.graph")  # the module (the package re-exports `graph`)
    upstream_graph.load_chat_model = lambda _name: RuleScriptedModel()  # type: ignore[attr-defined]
    return react_entrypoint.run(input, config, tools)


REACT_SCRIPTED = dataclasses.replace(react_entrypoint.ENTRYPOINT, name="react_scripted", fn=_scripted_run,
                                     prepare=None)
ENTRYPOINTS = {REACT_SCRIPTED.name: REACT_SCRIPTED}
