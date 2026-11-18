"""The generic Python execution interface (AD-05) and the allow-list of entrypoints this runner may execute.

An entrypoint is a plain function ``fn(input, config, tools) -> AgentOutput``:

* ``input``  the case input (e.g. ``{"question": ...}``);
* ``config`` the configuration under test (the knobs being compared);
* ``tools``  a ``ToolSet`` whose tools are already bound to the runner-chosen modes, plus the SDK client.

Two instrumentation styles are supported:

* ``runner``: the runner opens the trace and the agent calls its tools through ``tools.call``. Every tool call
  is virtualized by the runner (generic custom agents).
* ``self``: the entrypoint is instrumented by a framework handler (here: LangGraph callbacks) and returns the
  trace id it produced. Tools reached over the network are virtualized at the network edge (a loopback fixture
  server), because the agent's own code is not modified.

Entrypoints are resolved only from ``ENTRYPOINTS`` below, never from case or config files, so a dataset can
never make the runner import arbitrary code.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from runner_poc.contract import ToolDecl
from runner_poc.tools import ToolSet


@dataclass
class AgentOutput:
    output: dict[str, Any]
    trace_id: str | None = None  # required for self-instrumented entrypoints
    synthetic_fault: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


EntrypointFn = Callable[[dict[str, Any], dict[str, Any], ToolSet], AgentOutput]


@dataclass(frozen=True)
class Entrypoint:
    name: str
    agent_id: str
    display_name: str
    tools: tuple[ToolDecl, ...]
    instrumentation: Literal["runner", "self"]
    fn: EntrypointFn
    # Modes each tool can actually be put in by this entrypoint (None = any mode safe for its effect).
    supported_modes: dict[str, frozenset[str]] | None = None
    external: bool = False  # True only for third-party agents whose source we do not modify


def get_entrypoint(name: str) -> Entrypoint | None:
    """Allow-listed entrypoints. Imported lazily so the sample suite does not need LangChain installed."""
    if name == "react_agent":
        from runner_poc.entrypoints.react_agent import ENTRYPOINT as react

        return react
    if name == "sample_ticket_agent":
        from runner_poc.sample_ticket_agent import ENTRYPOINT as sample

        return sample
    return None


ENTRYPOINT_NAMES = ("react_agent", "sample_ticket_agent")
