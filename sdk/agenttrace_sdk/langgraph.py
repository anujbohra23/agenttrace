"""LangGraph integration via LangChain callbacks (requires ``langchain-core``).

Graph nodes, tools and chat-model calls become spans; parent/child structure follows LangChain's
run tree (``parent_run_id``). The wrapped graph's return values and exceptions are unchanged.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler

from agenttrace_sdk.client import AgentTraceClient
from agenttrace_sdk.tracing import SpanHandle, start_span, trace


class AgentTraceCallbackHandler(BaseCallbackHandler):
    raise_error = False  # never let tracing break the agent

    def __init__(self, root: SpanHandle) -> None:
        self.root = root
        self.spans: dict[UUID, SpanHandle] = {}

    def _start(self, run_id: UUID, parent_run_id: UUID | None, name: str, kind: str, inputs: Any, **fields: Any) -> None:
        parent = self.spans.get(parent_run_id) if parent_run_id else None
        self.spans[run_id] = start_span(name, kind, parent=parent or self.root, input=inputs, **fields)

    def _end(self, run_id: UUID, output: Any = None, error: BaseException | None = None) -> None:
        h = self.spans.pop(run_id, None)
        if h is not None:
            if output is not None:
                h.set_output(output)
            h.finish(error=error)

    def on_chain_start(self, serialized: dict[str, Any] | None, inputs: Any, *, run_id: UUID,
                       parent_run_id: UUID | None = None, metadata: dict[str, Any] | None = None, **kw: Any) -> None:
        node = (metadata or {}).get("langgraph_node")
        inner = kw.get("name") or (serialized or {}).get("name")
        if parent_run_id is None:
            label, kind = f"graph.{inner or 'graph'}", "custom"
        elif node and inner and inner != node:  # e.g. a routing function evaluated inside the node
            label, kind = f"node.{node}.{inner}", "custom"
        elif node:
            label, kind = f"node.{node}", "node"
        else:
            label, kind = str(inner or "chain"), "custom"
        self._start(run_id, parent_run_id, label, kind, inputs, attributes={"langgraph_node": node} if node else {})

    def on_chain_end(self, outputs: Any, *, run_id: UUID, **kw: Any) -> None:
        self._end(run_id, outputs)

    def on_chain_error(self, error: BaseException, *, run_id: UUID, **kw: Any) -> None:
        self._end(run_id, error=error)

    def on_tool_start(self, serialized: dict[str, Any] | None, input_str: str, *, run_id: UUID,
                      parent_run_id: UUID | None = None, **kw: Any) -> None:
        name = (serialized or {}).get("name") or kw.get("name") or "tool"
        self._start(run_id, parent_run_id, f"tool.{name}", "tool", input_str, tool_name=name)

    def on_tool_end(self, output: Any, *, run_id: UUID, **kw: Any) -> None:
        self._end(run_id, output)

    def on_tool_error(self, error: BaseException, *, run_id: UUID, **kw: Any) -> None:
        self._end(run_id, error=error)

    def on_chat_model_start(self, serialized: dict[str, Any] | None, messages: Any, *, run_id: UUID,
                            parent_run_id: UUID | None = None, **kw: Any) -> None:
        model = ((serialized or {}).get("kwargs") or {}).get("model") or (kw.get("metadata") or {}).get("ls_model_name")
        self._start(run_id, parent_run_id, "llm.chat", "llm", str(messages)[:2000], model_name=model)

    def on_llm_end(self, response: Any, *, run_id: UUID, **kw: Any) -> None:
        h = self.spans.get(run_id)
        usage = getattr(response, "llm_output", None) or {}
        if h is not None and isinstance(usage, dict) and usage.get("token_usage"):
            tu = usage["token_usage"]
            h.input_tokens, h.output_tokens = tu.get("prompt_tokens"), tu.get("completion_tokens")
        self._end(run_id, str(getattr(response, "generations", ""))[:2000])

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kw: Any) -> None:
        self._end(run_id, error=error)


class InstrumentedGraph:
    """Wraps a compiled LangGraph graph; ``invoke`` behaves exactly like the original."""

    def __init__(self, graph: Any, client: AgentTraceClient) -> None:
        self.graph = graph
        self.client = client

    def invoke(self, input: Any, config: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        with trace(self.client, f"{self.client.project}", input=input) as root:
            handler = AgentTraceCallbackHandler(root)
            cfg = dict(config or {})
            cfg["callbacks"] = [*(cfg.get("callbacks") or []), handler]
            result = self.graph.invoke(input, config=cfg, **kwargs)
            root.set_output(result)
            return result
