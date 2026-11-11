"""agenttrace-sdk: send traces from any Python agent to an AgentTrace server.

    from agenttrace_sdk import AgentTraceClient, instrument_langgraph
    client = AgentTraceClient(endpoint="http://127.0.0.1:8000", project="support-agent")
    app = instrument_langgraph(my_graph, client=client)
    app.invoke({"ticket": "..."})
    report = client.flush()   # explicit delivery report; failures are never hidden
"""

from agenttrace_sdk.client import AgentTraceClient, DeliveryReport
from agenttrace_sdk.tracing import current_span, span, trace

__all__ = ["AgentTraceClient", "DeliveryReport", "current_span", "instrument_langgraph", "span", "trace"]


def instrument_langgraph(graph, *, client: AgentTraceClient | None = None, project: str | None = None,  # type: ignore[no-untyped-def]
                         endpoint: str = "http://127.0.0.1:8000"):
    from agenttrace_sdk.langgraph import InstrumentedGraph

    return InstrumentedGraph(graph, client or AgentTraceClient(endpoint=endpoint, project=project or "langgraph-agent"))
