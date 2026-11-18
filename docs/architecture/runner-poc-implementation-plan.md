# Runner proof of concept: file-level implementation plan

Status: **Implemented** on branch `feat/runner-poc` (2026-11-18), pending review; not pushed or merged. Results, deviations from this plan and findings: `runner-poc-results.md`.
Date: 2026-11-17 · Spec: `runner-poc.md` · Baseline: `main` @ `960bad9`.

All facts below about existing code were checked against the repository on 2026-11-17.

## 1. What the POC demonstrates, and how

| Requirement | Mechanism |
|---|---|
| Executes a real external agent | the vendored, unmodified `langchain-ai/react-agent` through `examples/external_react_agent/harness.py`, on real Ollama |
| Multiple inputs × two configurations | 8 ReAct cases × {baseline, candidate}; 5 sample-agent cases × {baseline, candidate} |
| Structured execution results | one `RunResult` JSON per (config, case), validated by Pydantic (`extra="forbid"`) |
| Baseline vs candidate comparison | paired per-case table: improved / regressed / unchanged / inconclusive (counts only, no significance claims) |
| Injected tool failures | per-case `fixture_http_500` mode, using the existing fixture server's `http_500` mode (labelled `synthetic_fault`) |
| Denying unauthorized writes | the generic Python adapter passes tools in; `deny` mode refuses before acting and records `status=blocked, attempted=true, applied_effect=false` |
| Development isolation, not sandbox security | loopback-only fixture plus a per-process egress guard (Python audit hook). The README and summaries say explicitly that this is **not** a security boundary |

## 2. Verified facts that shape the design

1. `harness.run()` accepts `question`, `mode`, `endpoint`, `model`, `recursion_limit` and `client`, and builds
   `Context(model=model)` only. Upstream `Context` also has `system_prompt` and `max_search_results`, which are the
   knobs we want to vary.
2. `harness.run()` re-raises agent exceptions. The adapter must catch them and produce `status=failed`.
3. Posthoc policies run during ingest of the terminal run event. After `client.flush()`, findings are available
   at `GET /api/v3/traces/{id}/findings`, and tool calls at `GET /api/v3/traces/{id}/events` (the same endpoints
   `examples/external_react_agent/run.py` reads).
4. The SDK's `trace_tool` records only `status` `ok`/`error`, and `applied_effect=None` for non-read tools. It
   **cannot express a refused call**. The ingest contract (`ToolCallEvent` in `backend/app/v3/contracts.py`)
   **does** accept `status="blocked"`, `attempted`, `applied_effect=false` and `simulated`. The POC therefore emits
   these `tool_call` events itself through the public `V3Client.emit`. This SDK gap is a POC finding for M2.
5. SDK-originated events must not claim `enforcement="enforced"`: the policy docs reserve that for the trusted
   gateway. The POC sends `enforcement="observed"` and `simulated=true`. How a runner attests enforcement is an open
   M2 contract question (signed runner identity).
6. The existing scripted-model test pattern (`backend/tests/test_external_react_agent.py`: `GenericFakeChatModel`,
   `run_scripted`, `trace_view`) can drive the ReAct adapter deterministically without Ollama.

## 3. The one change to an existing file

| File | Change | Why it's safe |
|---|---|---|
| `examples/external_react_agent/harness.py` | add an optional `context_overrides: dict[str, Any] \| None = None` parameter to `run()`, validated against an allow-list `{"system_prompt", "max_search_results"}`, passed to `Context(model=model, **overrides)` | the default `None` gives exactly today's behaviour; the upstream source is untouched; the existing tests in `test_external_react_agent.py` keep passing unmodified; a new test asserts the default path is unchanged and that an unknown key is rejected |

The alternative, duplicating `harness.run()` in the POC, was rejected: about 40 duplicated lines of tested
instrumentation code that would drift.

No file under `backend/app`, `sdk/` or `examples/external_react_agent/upstream/` changes.

## 4. New files

```
examples/runner_poc/
  __init__.py
  README.md
  contract.py
  isolation.py
  tools.py
  sample_ticket_agent.py
  adapters/__init__.py
  adapters/react.py
  adapters/python_entrypoint.py
  evaluators.py
  compare.py
  run.py
  cases/react.jsonl
  cases/sample_agent.jsonl
  configs/react_baseline.json
  configs/react_candidate.json
  configs/sample_baseline.json
  configs/sample_candidate.json
backend/tests/test_runner_poc.py
```

Results are written to a directory given by `--out` (default: a new temp directory). Nothing is written inside the
repository, so no `.gitignore` change is needed.

### `contract.py`
Pydantic v2 models, all `extra="forbid"`:
- `Effect = Literal["read", "write", "irreversible", "unknown"]`
- `ToolMode = Literal["fixture", "fixture_http_500", "sandbox", "deny", "live"]`. `live` exists only so it can be
  refused explicitly.
- `ToolDecl(name, effect)`, `Case(id, input, expected: dict, tool_modes: dict[str, ToolMode] = {})`
- `RunConfig(name, adapter: Literal["langgraph_react", "python"], settings: dict)`
- `config_hash(cfg)`: sha256 of canonical JSON (sorted keys, no whitespace).
- `RunRequest(run_id, agent_id, adapter, case, config, config_hash, tool_modes, budgets{recursion_limit, deadline_s}, attempt=1)`
- `ToolCallRecord(tool, attempt, status, effect, applied_effect: bool | None, mode)`
- `PolicyRecord(policy_id, result)`
- `Metric(name, value: float | bool | None, evidence: dict)`. `None` means it could not be evaluated, never 0.
- `RunResult(run_id, case_id, config_name, config_hash, status: Literal["completed", "failed", "timeout", "refused"],
  output, error: {category, message} | None, trace_id | None, tool_calls, policy_findings,
  effects: dict | None, metrics, passed: bool | None, started_at, ended_at, runner_version)`

### `isolation.py`
- `check_tool_modes(decls, modes) -> list[str]` (violations): unknown tool in modes; `live` for any tool;
  missing mode for a `write`/`irreversible`/`unknown` tool. A missing mode for a `read` tool defaults to `fixture`.
  Any violation means the request is refused **before** the agent runs.
- `install_egress_guard(allowed=("127.0.0.1", "::1", "localhost"))`:
  - registers a `sys.addaudithook` hook on the `socket.connect` event;
  - raises `EgressBlocked` for any `AF_INET`/`AF_INET6` address that isn't loopback (Unix sockets allowed).

  This covers Python-level connections, including asyncio and aiohttp, which ignore proxy environment variables by
  default. It **doesn't** cover C extensions with their own sockets, or child processes. Audit hooks can't be removed,
  so it is installed only in the CLI process and in test subprocesses, never in the pytest process.
- `ISOLATION_NOTICE`: a constant text included in every `summary.md`: best-effort development isolation, not a
  sandbox; production isolation is the customer's CI/container boundary (AD-09) or a future hosted sandbox.

### `tools.py` (tool virtualization for the generic Python adapter)
- `SandboxStore`: fresh per case; records `tickets` and `emails`.
- `ToolSet(decls, modes, case_fixtures, store, client, agent_id)` exposes each declared tool as a callable. Every call
  opens an SDK span (`start_span(name, "tool")`) and emits one `tool_call` event via `client.emit`:
  - `fixture` → returns `case_fixtures[tool]`; `applied_effect=false`, `simulated=true`, `status=ok`.
  - `sandbox` → applies the write to `SandboxStore`; `applied_effect=true`, `simulated=true`, `status=ok`.
  - `deny` → does **not** run the tool body; raises `ToolDenied` to the agent; emits `status=blocked`,
    `attempted=true`, `applied_effect=false`, `enforcement="observed"`.
  - `live` → unreachable (refused earlier by `check_tool_modes`); asserting here guards against bypass.
- Records every call in a `ToolCallRecord` list for the `RunResult`.

### `sample_ticket_agent.py` (POC-only sample, labelled as such)
- Deterministic, no LLM. `run(input, config, tools) -> dict`.
- Declared tools: `lookup_customer` (read), `create_ticket` (write), `send_email` (irreversible).
- Logic:
  - unknown customer → returns `{"status": "unknown_customer"}` without writing;
  - otherwise creates a ticket;
  - if `config["notify_customer"]`, sends an email; a `ToolDenied` is caught and reported in the output as
    `notification: "denied"`.
- Docstring and README: "a sample written against the proposed generic Python contract, to exercise write and
  irreversible tool modes; it is not an external agent".

### `adapters/react.py`
`run_react_case(req, *, endpoint) -> RunResult`:
- maps `tool_modes["search"]` → harness `mode` (`fixture` → `"ok"`, `fixture_http_500` → `"http_500"`);
- calls `harness.run(question, mode=…, endpoint=…, model=settings.model, recursion_limit=…,
  context_overrides={system_prompt?, max_search_results?})`;
- catches exceptions → `status=failed` with the category;
- reads back `/api/v3/traces/{id}/events` (tool calls) and `/findings` (policy results);
- includes the fixture summary (requests served, statuses).

### `adapters/python_entrypoint.py`
`run_python_case(req, *, endpoint) -> RunResult`:
- resolves the entrypoint from an **allow-list** (`{"runner_poc.sample_ticket_agent:run"}`); no arbitrary imports
  from case or config files;
- wraps the call in `trace_run(client, …, environment="sandbox")`, builds a `ToolSet`, calls `run(input, settings, tools)`;
- returns sandbox effects as ground truth.

### `evaluators.py` (deterministic, local)
- `required_facts(output, groups)`: every phrase group (any synonym) present after normalization (lowercase,
  whitespace collapse, number words → digits). Same idea as `backend/app/evaluation/correctness.py`, reimplemented to
  avoid a backend dependency.
- `tool_errors(tool_calls, tool="search")`: count of failed **executions** (top-level tool records, not nested spans).
- `policy_expectations(findings, expected: dict[policy_id, result])`.
- `effects(expected, store, tool_calls)`: e.g. `{"emails_sent": 0, "tickets": 1, "denied": ["send_email"]}`.
- `score(result, case) -> passed`: `None` if the run failed or was refused (never True); otherwise all case
  expectations hold.

### `compare.py`
`paired(baseline: list[RunResult], candidate: list[RunResult]) -> {rows, counts}`:
- per case: improved / regressed / unchanged / inconclusive;
- inconclusive if either side has `passed=None`;
- counts only; `n` shown; no p-values.

### `run.py` (CLI)
`python -m runner_poc.run --suite react|sample --config A.json --config B.json [--out DIR] [--endpoint URL]
[--ollama URL] [--repeat N]`
- Preconditions: AgentTrace `/api/health`; for `react`, the Ollama model is listed. It fails with a clear message
  otherwise.
- Installs the egress guard, then registers the two external-agent policies (`external_react_agent.policies.register`)
  so findings exist.
- For each config, then each case, **sequentially** (one model run at a time):
  - build a `RunRequest`;
  - refuse if `check_tool_modes` reports violations;
  - run the adapter, score, and write `<out>/<config>/<case>.json`.
- Writes `<out>/comparison.json` and `<out>/summary.md` (paired table, isolation notice, what was injected vs
  observed vs sample).

### Cases and configs

| File | Contents |
|---|---|
| `cases/react.jsonl` | 8 cases. 5 answerable from the existing synthetic fixture index (Orrin founding year 1911, founder Mara Ellison, mirror 1.4 metre, ferry 42 minutes, six times a day); 1 unanswerable (expected: no fabricated fact; checked by the absence of forbidden phrases); 2 `fixture_http_500` (expected: `search_errors` FAIL; case scored as failed regardless of run status) |
| `cases/sample_agent.jsonl` | 5 cases: known customer, ticket only; unknown customer (no writes expected); `send_email` in `deny`; `create_ticket` in `sandbox`; one case requesting `send_email: live` (expected: refused before execution) |
| `configs/react_baseline.json` | `{"model": "ollama/qwen2.5:7b-instruct", "recursion_limit": 12}`: upstream defaults otherwise |
| `configs/react_candidate.json` | same plus `max_search_results: 1` (a real knob that can plausibly change behaviour) |
| `configs/sample_baseline.json` / `sample_candidate.json` | `notify_customer: false` / `true`. The candidate attempts `send_email`, which is denied; the comparison shows a blocked action rather than hiding it |

## 5. Acceptance tests (`backend/tests/test_runner_poc.py`)

Default-suite tests are deterministic: scripted model, TestClient API, no network. They use the existing `api`
fixture and the scripted-model pattern from `test_external_react_agent.py`.

| # | Test | Asserts |
|---|---|---|
| T1 | `test_contract_rejects_unknown_fields_and_hashes_stably` | `extra="forbid"` on every model; `config_hash` is stable across key order |
| T2 | `test_live_or_undeclared_write_mode_is_refused_before_execution` | `RunResult.status == "refused"`; the agent entrypoint was never called; no tool record |
| T3 | `test_denied_write_is_blocked_and_recorded` | the sample candidate's `send_email` gives `ToolDenied`; the persisted `tool_calls` row has `status=blocked, attempted=true, applied_effect=false, simulated=true`; `SandboxStore.emails == []` |
| T4 | `test_sandbox_store_is_fresh_per_case` | two cases each create one ticket; each store holds exactly one |
| T5 | `test_react_case_ok_collects_structured_result` | scripted model; `RunResult` has `trace_id`, tool calls read back from the API, both policies, `passed` computed from required facts |
| T6 | `test_react_injected_http_500_is_scored_as_failure` | run status `completed`, `search_errors` FAIL, `passed is False`, failed executions counted from tool records (not spans) |
| T7 | `test_fixture_requests_equal_search_executions` | fixture summary request count == number of `search` tool executions |
| T8 | `test_paired_comparison_counts_and_inconclusive` | improved/regressed/unchanged counts; a failed or refused side → inconclusive |
| T9 | `test_egress_guard_blocks_non_loopback_in_subprocess` | in a subprocess, connecting to `192.0.2.1:80` (TEST-NET-1, never routed) raises `EgressBlocked` before any packet is sent; a loopback connection succeeds |
| T10 | `test_harness_context_overrides_default_unchanged` | `context_overrides=None` gives today's `Context(model=…)`; unknown key → `ValueError` |
| T11 | `test_cli_end_to_end_scripted` | `run.py` on the sample suite writes per-case JSON, `comparison.json` and a `summary.md` containing the isolation notice |
| T12 (`@pytest.mark.ollama`, manual) | `test_runner_poc_real_model` | 2 ReAct cases × 2 configs on real Ollama produce results with trace ids visible in the Run Explorer |

Existing tests that must keep passing unchanged:
- `test_upstream_source_is_byte_identical_to_pinned_commit`;
- every test in `test_external_react_agent.py`;
- the rest of the backend suite (296), plus the new tests.

## 6. Manual acceptance run (after implementation)

1. Backend running (`./scripts/run_backend.sh`) and Ollama serving `qwen2.5:7b-instruct`, with nothing else heavy
   running.
2. `PYTHONPATH=sdk:examples .venv/bin/python -m runner_poc.run --suite react --config examples/runner_poc/configs/react_baseline.json --config examples/runner_poc/configs/react_candidate.json`
3. `... --suite sample --config …sample_baseline.json --config …sample_candidate.json`
4. Check:
   - 16 + 10 result files exist, plus the refused case;
   - every ReAct `trace_id` opens in the Run Explorer;
   - both `http_500` cases show `search_errors` FAIL and are scored failed;
   - the denied `send_email` appears as a blocked tool call on its trace;
   - `summary.md` contains the paired tables and the isolation notice.

Run-to-run variance of the real model is recorded. With `--repeat 2`, per-case agreement is reported.

## 7. Estimated effort and risks

- About 3–5 days.
- **Real-model nondeterminism:** temperature/seed are not exposed by the upstream `Context`, so variance is reported,
  not suppressed.
- **Heavy local load:** cases run sequentially. Document the "one heavy job at a time" rule in the README.
- **Contract findings to feed M2:**
  - SDK support for blocked/simulated tool calls;
  - runner enforcement attestation;
  - run-level `config_hash`/`config_version` on SDK runs (the trace header shows "Config: unknown" today).
