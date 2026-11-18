"""The generic Python execution interface (AD-05).

An entrypoint is a plain function ``fn(input, config, tools) -> AgentOutput``:

* ``input``  the case input (e.g. ``{"question": ...}``);
* ``config`` the configuration under test (the knobs being compared);
* ``tools``  a ``ToolSet`` whose tools are bound to runner-chosen modes, plus the SDK client, the pre-allocated
  ``trace_id`` and the provenance ``run_attributes``.

Instrumentation styles:

* ``runner``: the runner opens the trace (with the pre-allocated id) and the agent calls ``tools.call``;
* ``self``: the agent is instrumented by a framework handler (e.g. LangGraph callbacks) and must use
  ``tools.trace_id`` / ``tools.run_attributes`` for its trace.

Entrypoints come only from a registry the *operator* names on the command line (``module:ATTRIBUTE``, a mapping
of name -> ``Entrypoint``). Case and config files can only refer to entrypoints by name, so a dataset can never
make the runner import code.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
from agenttrace_sdk import V3Client

from agenttrace_runner.contract import Case, Metric, RunConfig, RunResult, ToolDecl
from agenttrace_runner.tools import ToolSet


@dataclass
class AgentOutput:
    output: dict[str, Any]
    trace_id: str | None = None  # self-instrumented entrypoints return the trace id they used
    synthetic_fault: str | None = None
    reported_fixture: dict[str, Any] | None = None
    delivery_failed: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


EntrypointFn = Callable[[dict[str, Any], dict[str, Any], ToolSet], AgentOutput]
Scorer = Callable[[Case, RunResult], tuple[bool | None, str, list[Metric]]]
ClientFactory = Callable[[str, httpx.Client | None], V3Client]
Prepare = Callable[[httpx.Client, str, list[RunConfig]], None]


@dataclass(frozen=True)
class Entrypoint:
    name: str
    version: str
    agent_id: str
    agent_version: str
    display_name: str
    source: str  # the SDK source name its events use (the runner reuses it to close a trace the child left open)
    run_name: str
    tools: tuple[ToolDecl, ...]
    instrumentation: Literal["runner", "self"]
    fn: EntrypointFn
    scorer: Scorer
    make_client: ClientFactory | None = None  # default: a V3Client registered with ``display_name``
    prepare: Prepare | None = None  # parent-side preflight (e.g. check the model, register policies)
    external: bool = False  # True only for third-party agents whose source code is not modified


_SPEC = re.compile(r"^[A-Za-z_][\w.]*:[A-Za-z_]\w*$")


def load_registry(spec: str) -> Mapping[str, Entrypoint]:
    """Load an operator-named registry ``module:ATTRIBUTE`` (a mapping of entrypoint name -> Entrypoint)."""
    if not _SPEC.match(spec):
        raise ValueError(f"entrypoint registry must look like 'package.module:ATTRIBUTE', got {spec!r}")
    module, attr = spec.split(":")
    registry = getattr(importlib.import_module(module), attr)
    if not isinstance(registry, Mapping) or not all(isinstance(v, Entrypoint) for v in registry.values()):
        raise TypeError(f"{spec} is not a mapping of name -> Entrypoint")
    for name, ep in registry.items():
        if name != ep.name:
            raise ValueError(f"registry key {name!r} does not match entrypoint name {ep.name!r}")
    return registry


def default_client(ep: Entrypoint, endpoint: str, http: httpx.Client | None) -> V3Client:
    if ep.make_client is not None:
        return ep.make_client(endpoint, http)
    client = V3Client(endpoint=endpoint, agent_id=ep.agent_id, source=ep.source, http_client=http)
    client.register(display_name=ep.display_name, agent_version=ep.agent_version, framework="python",
                    capabilities=("OBSERVE",), tools=[{"name": t.name, "effect": t.effect} for t in ep.tools])
    return client
