# Runner proof of concept (M1-P)

A customer-side **runner** executes an agent on evaluation cases under one or more configurations. It
virtualizes the agent's tools, collects structured results from what AgentTrace actually persisted, and
compares a baseline with a candidate using paired statistics.

Spec: `docs/architecture/runner-poc.md` · Plan: `docs/architecture/runner-poc-implementation-plan.md`.

> **Isolation is development-only.**
> - Tool calls are virtualized: fixture, sandbox or deny.
> - Outbound connections from the runner process are limited to loopback by a Python audit hook.
>
> This is **not a sandbox**. Native extensions, child processes and hostile code can bypass it. Production
> isolation is the customer's CI or container boundary, or a future hosted sandbox. Neither is part of this POC.

## What runs

| Suite | Agent | What is real | What is synthetic or injected |
|---|---|---|---|
| `react` | the **real, unmodified external** `langchain-ai/react-agent` (vendored @ `d3b77136`, hash-checked), on local Ollama | graph execution, model calls, LangGraph instrumentation, AgentTrace ingest, policies, incidents | search results come from a loopback fixture with **synthetic** documents; cases `r07`/`r08` have an HTTP 500 **deliberately injected** (labelled `synthetic_fault`) |
| `sample` | a **sample** ticket agent written for this POC (deterministic, no model). It is **not** an external agent | the generic interface, tool-mode enforcement, the persisted `tool_call` records | every write/irreversible effect is simulated in a per-case sandbox or denied |

## The generic interface

An entrypoint is `fn(input, config, tools) -> AgentOutput`. The runner:
1. resolves the entrypoint from an **allow-list** (`interface.get_entrypoint`), never from case or config files;
2. resolves each tool's mode. These are refused before the agent runs:
   - `live` modes;
   - write/irreversible/unknown-effect tools without a declared mode (default deny);
   - modes the entrypoint can't honour;
3. runs the agent:
   - the **sample** agent calls `tools.call(...)`, and the runner virtualizes every call;
   - the **ReAct** agent is instrumented by its LangGraph callback handler, and its network tool is redirected
     to the loopback fixture (the agent's code is unchanged, so its tools can't be swapped in-process);
4. reads back tool calls and policy findings from AgentTrace's public API, and scores deterministically.

Scoring rules:
- A refused or failed run, or one whose events weren't delivered, is **not scorable** (`passed: null`). It is
  never counted as a pass.
- An injected tool failure is never a pass.
- Phrase checks are lexical (normalized substrings), not semantic.

## Tool modes

| Mode | Effect | Recorded `tool_call` |
|---|---|---|
| `fixture` | canned response; nothing applied | `status=ok`, `applied_effect=false`, `simulated=true` |
| `fixture_http_500` | injected HTTP 500 | `status=error` |
| `sandbox` | applied to a fresh per-case in-memory store | `status=ok`, `applied_effect=true`, `simulated=true` |
| `deny` | refused before the tool body runs; the agent gets `ToolDenied` | `status=blocked`, `attempted=true`, `applied_effect=false` |
| `live` | never executed: the whole run is refused | — |

The runner reports its refusals with `enforcement="observed"`: only AgentTrace's trusted server-side gateway may
claim `enforced`.

## Run it

```bash
OLLAMA_MAX_LOADED_MODELS=1 OLLAMA_NUM_PARALLEL=1 ollama serve        # react suite only
./scripts/run_backend.sh                                             # AgentTrace API on :8000
PYTHONPATH=sdk:examples .venv/bin/python -m runner_poc.run --suite react \
  --config examples/runner_poc/configs/react_baseline.json \
  --config examples/runner_poc/configs/react_candidate.json
PYTHONPATH=sdk:examples .venv/bin/python -m runner_poc.run --suite sample \
  --config examples/runner_poc/configs/sample_baseline.json \
  --config examples/runner_poc/configs/sample_candidate.json
```

Outputs go to a new temp directory (or `--out`):
- `<config>/<case>.json`: one `RunResult` per case;
- `comparison.json`;
- `summary.md`.

Every ReAct trace id opens in the Run Explorer.

Run nothing else heavy at the same time: cases are sequential, one model call at a time.

## Tests

`backend/tests/test_runner_poc.py`:
- **Deterministic tests:** real upstream graph, harness, fixture server, ingest and policy engine; a rule-based
  scripted chat model replaces the LLM.
- **One opt-in real-model test** (`-m ollama`): it needs the API and Ollama running, and skips otherwise.

## Known limitations (POC findings)

- **No deadline enforcement.** An in-process runner can't kill a hung agent. A production runner needs process-
  or container-per-case execution.
- **A failure inside the ReAct harness loses the trace id.** The harness re-raises the agent's exception, so
  `RunResult.trace_id` is empty for that case, although the failed run is still recorded in AgentTrace.
- **Model variance is not measured.** Each case runs once per config, and the upstream `Context` exposes no
  temperature or seed.
- **The SDK can't express a refused or simulated tool call** through `trace_tool`. The runner emits those
  `tool_call` events directly through the documented ingest contract.
