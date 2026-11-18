# Runner proof of concept (M1-P)

Status: **Proposed** (AD-10) · Date: 2026-11-17 · Timebox: about 3–5 working days · Depends on: nothing new
(runs against today's backend).

## Purpose

Validate the riskiest Phase 3 assumptions with real execution, before building server-side runner infrastructure:
1. An **unmodified external agent** can be executed on configurable test inputs and configurations by a runner.
2. **Side effects are isolated:** read tools are served by fixtures, write and irreversible tools are virtualized or
   refused, and no unexpected network egress happens.
3. **Evaluation results are collected per case**, combining the agent's output, operation-level evidence
   (tool calls, policy findings) and deterministic evaluators.
4. The **RunRequest / RunResult contract** (RFC §4.3) is sufficient, or its gaps are found.

## Non-goals

- No lease endpoints, no server-side result storage, no UI, no tenancy, no GitHub integration.
- No changes to backend application code.
- No changes to the vendored upstream agent: its SHA-256 manifest test must keep passing.
- No claim of sandbox-grade isolation. This is a development harness.

## What already exists and is reused

| Existing piece | Reuse |
|---|---|
| `examples/external_react_agent/harness.py` | runs the unmodified `langchain-ai/react-agent` graph with `LangGraphV3Handler`, local Ollama, `recursion_limit`, and points Tavily at the fixture |
| `examples/external_react_agent/fixture_server.py` | loopback-only Tavily stand-in with `ok` / `http_500` modes and a request log |
| `examples/external_react_agent/fixtures/search_index.json` | synthetic search documents (Orrin Valley Observatory, Mara Ellison, Kestrel ferry) |
| SDK + `/api/v3/ingest` + automatic posthoc policies | every case run becomes a trace with tool calls and policy findings |
| `external.react_agent.search_errors` / `search_budget` policies | operation-level evidence per case |

Upstream `Context` exposes `model`, `system_prompt` and `max_search_results`. Together with the harness's
`recursion_limit`, these are the configurable knobs.

## Design

```mermaid
flowchart LR
  CASES["cases/*.jsonl<br/>input · expected · tool modes"] --> RUN["runner_poc CLI"]
  CFG["configs/*.json<br/>model · system_prompt ·<br/>max_search_results · recursion_limit"] --> RUN
  RUN -->|"RunRequest per case"| AD{"adapter"}
  AD -->|"langgraph_react"| RA["unmodified ReAct agent<br/>(real Ollama)"]
  AD -->|"python"| SA["sample ticket agent<br/>(POC-only, generic contract)"]
  RA --> FX["fixture server<br/>ok · http_500"]
  SA --> TM["tool modes<br/>fixture · sandbox · deny"]
  RA & SA -->|"SDK events"| AT["AgentTrace API<br/>traces · tool_calls · policies"]
  RUN -->|"read back evidence"| AT
  RUN --> EV["evaluators<br/>required facts · tool errors ·<br/>policy verdicts · effects"]
  EV --> OUT["results/<run>.json (RunResult)<br/>summary.md (paired table)"]
```

### Two adapters, on purpose
- **`langgraph_react`** (external, unmodified agent). Tool isolation happens at the network edge: the only tool talks
  to the loopback fixture. This is the realistic case of an agent whose code we can't change.
- **`python`** (generic contract, AD-05). The adapter calls `run(input, config, tools)` and passes in the tools,
  so the runner decides each tool's mode. A **POC-only sample agent** (`sample_ticket_agent.py`, deterministic, no
  LLM) has:
  - `lookup_customer` (read);
  - `create_ticket` (write);
  - `send_email` (irreversible).

  It exists only to prove write and irreversible virtualization, because the external ReAct agent has no write
  tools, and the inventory example builds its tools internally, so a runner can't swap them. It is labelled as a
  sample, never presented as an external agent.

### Tool modes
| Mode | Behaviour | Recorded as |
|---|---|---|
| `fixture` | response from the case's fixture or the fixture server; nothing persistent | tool call `status=ok`, `applied_effect=false` for writes |
| `fixture_http_500` | fixture server returns HTTP 500 (injected fault, labelled `synthetic_fault`) | tool error, as today |
| `sandbox` | write goes to a fresh, per-case in-memory store returned in the result as ground truth | `applied_effect=true` (in sandbox only) |
| `deny` | the tool raises a typed refusal before acting | `attempted=true`, `applied_effect=false`, status `blocked` |

The default for any `write`/`irreversible`/undeclared tool is `deny`. A case that requests a live mode is rejected
before the run starts (`status=refused`).

### Egress guard (best-effort, documented)
- The runner process sets `HTTP_PROXY` / `HTTPS_PROXY` to an unroutable local port and `NO_PROXY=127.0.0.1,localhost`.
  HTTP clients that honour proxy environment variables then fail on any non-loopback host, while Ollama and the fixture
  (both loopback) keep working.
- This doesn't stop raw sockets. The README documents the stronger option: run the runner in a container with no
  network except the model endpoint.

### Contract (subset of RFC §4.3, as JSON files)

```text
RunRequest  { run_id, agent_id, adapter, case {id, input, expected}, config {…}, config_hash,
              tool_modes {tool: mode}, budgets {recursion_limit, deadline_s}, attempt }
RunResult   { run_id, case_id, status (completed|failed|timeout|refused), output, error {category, message},
              trace_id, tool_calls [{tool, attempt, status, applied_effect}], policy_findings [{policy_id, result}],
              effects (sandbox ground truth), metrics [{name, value, evidence}], started_at, ended_at, runner_version }
```

### Evaluators (deterministic, local to the POC)
- `required_facts`: all required phrase groups present in the output (same normalization idea as
  `backend/app/evaluation/correctness.py`, reimplemented locally so no backend change is needed).
- `tool_errors`: count of failed tool **executions** from `tool_calls` (not spans).
- `policy`: verdicts from the trace's policy findings.
- `effects`: for the sample agent, expected vs actual sandbox effects (e.g. "no email sent when the customer is
  not found").

A failed or refused run is never scored as passing. Unknown values stay `null`.

### Cases (initial set)
- **ReAct, 8 cases:**
  - 5 answerable from fixtures (founding year, founder, mirror size, ferry duration, ferry frequency);
  - 1 unanswerable (no fixture document; expected behaviour: says it doesn't know);
  - 2 with `fixture_http_500` (expected: run recorded, `search_errors` FAIL, case scored as tool failure).
- **Sample agent, 4 cases:** normal ticket, unknown customer, `send_email` in `deny` mode, `create_ticket` in
  `sandbox` mode.
- **Two ReAct configs:** baseline vs a variant (`max_search_results` 10 → 1, or a system-prompt variant), run on the
  same cases to produce a paired per-case table.

## Files (all new, outside backend application code and outside the vendored upstream)

```
examples/runner_poc/__init__.py
examples/runner_poc/README.md              how to run, what is real vs injected vs sample, limitations
examples/runner_poc/contract.py            RunRequest / RunResult (Pydantic, extra="forbid")
examples/runner_poc/adapters.py            langgraph_react (wraps external_react_agent.harness) · python
examples/runner_poc/tool_modes.py          mode enforcement, egress guard, sandbox store
examples/runner_poc/evaluators.py          required_facts · tool_errors · policy · effects
examples/runner_poc/sample_ticket_agent.py POC-only deterministic agent using the generic contract
examples/runner_poc/run.py                 CLI: --cases --config [--config ...] --out
examples/runner_poc/cases/react.jsonl
examples/runner_poc/cases/sample_agent.jsonl
examples/runner_poc/configs/react_baseline.json
examples/runner_poc/configs/react_variant.json
backend/tests/test_runner_poc.py           scripted model (GenericFakeChatModel, as in test_external_react_agent.py) + one `ollama`-marked test
```

`examples/runner_poc/results/` holds outputs and is git-ignored (one `.gitignore` line, or results go to a temp
directory by default).

## Acceptance criteria

1. With real Ollama, both ReAct configs run on all 8 cases. Every case yields a RunResult file with a `trace_id`
   visible in the existing Run Explorer.
2. For every ReAct case, the fixture server's request count equals the number of `search` tool executions in
   `tool_calls`, so all tool I/O was served locally.
3. Both `fixture_http_500` cases record `search_errors` FAIL. They are scored as tool failures, never as passes, even
   when the run status is COMPLETED.
4. The sample agent's `deny` case shows `attempted=true, applied_effect=false` and no email in the sandbox store. The
   `sandbox` case shows exactly the expected effect.
5. A case requesting a live mode is refused before execution.
6. Egress guard test: a deliberate request to a public host from inside the runner fails.
7. `summary.md` shows the paired per-case table (baseline vs variant: pass/fail, tool errors, policy verdicts) with
   counts only. No significance claims: n = 8.
8. The existing suite passes, including `test_upstream_source_is_byte_identical_to_pinned_commit`. No file under
   `backend/app` changes.

## What the POC should tell us (record findings in its README)

- Contract gaps (fields we needed but didn't define).
- How often the real model's behaviour varies across repeated runs of the same case.
- Per-case runtime, which sizes CI budgets for Agent CI.
- Where tool virtualization by network redirection is insufficient, which argues for the generic adapter contract.

## Risks

- Model nondeterminism makes the paired table noisy. Mitigation: temperature 0 where the provider allows it, report
  per-case variance, no significance claims.
- Heavy local load: run cases sequentially, one Ollama model loaded, nothing else heavy at the same time (the
  documented 16 GB lesson).
