# M2 PR 1: runner foundation

Status: **implemented** on branch `feat/m2-runner-foundation` (based on `feat/runner-poc` @ `64d4453`). Not pushed,
not merged, pending review. Date: 2026-11-18. Approved scope: per-case subprocess execution, an SDK tool-action
helper, repeats with provenance, isolation metadata, and installable packaging. No backend API, database or
migration changes.

## 1. What changed

| Area | Change |
|---|---|
| `runner/` (new package `agenttrace-runner` 0.1.0) | POC modules moved with `git mv` and extended:<br>• `contract` (RunRequest/RunResult/CaseOutput/Isolation);<br>• `isolation` (mode resolution, child environment, egress guard, isolation labels);<br>• `tools` (virtualization through the SDK `tool_action`);<br>• `interface` (operator-named entrypoint registries);<br>• `evaluators`, `compare`.<br>New: `process` (subprocess + process group + deadline + cleanup), `case_worker` (child), `executor` (parent), `repeats` (aggregation + advisory decision), `cli` / `__main__`, `pyproject.toml`, `README.md` |
| `sdk/agenttrace_sdk` (0.3.0 → 0.4.0, additive) | `tool_action(...)` / `ToolAction`; `trace_run(..., trace_id=, attributes=)` |
| `examples/external_react_agent/harness.py` (additive) | `run(..., trace_id=None, run_attributes=None)`. Defaults keep the original behaviour |
| `examples/runner_examples/` | the ReAct and sample entrypoints, cases and configs (moved from `examples/runner_poc/`), each with its own scorer |
| `examples/runner_poc/README.md` | now points to the package and to `runner-poc-results.md` |
| `backend/pyproject.toml` | test and lint config only: `../runner` on the pytest path and in ruff's first-party sources |
| `.github/workflows/ci.yml` | ruff also checks `../runner`; a new mypy step for the runner package |
| `backend/tests/` | `test_runner.py` (moved and rewritten), `test_runner_process.py`, `test_sdk_tool_action.py`, plus helper modules. `conftest.py` gains an additive `live_api` fixture (a real HTTP API on loopback, needed because case workers are separate processes) |

Unchanged: `backend/app/**`, database schema and migrations, `sdk/agenttrace_sdk/{client,tracing,langgraph,
langgraph_v3,redact}.py`, and `examples/external_react_agent/upstream/**` (byte-identity test passes).

## 2. New interfaces

**SDK**
```python
trace_run(client, name, *, ..., trace_id: str | None = None, attributes: dict | None = None)
with tool_action(name, *, effect, simulated: bool, arguments=None, attempt=1, version=None) as act:
    act.succeeded(result, applied_effect=None)   # read → applied False; others unknown unless stated
    act.blocked(reason)                          # attempted, not applied, enforcement="observed"
    act.failed(category, message, applied_effect=None)
# exception without an outcome → error; no outcome → unknown (never "ok"); never enforcement="enforced"
```

**Runner**
- `python -m agenttrace_runner run --registry M:ATTR --cases F --config A [--config B] [--repeats N]
  [--deadline-s S] [--grace-s S] [--pass-env NAME] [--isolation-declared container] [--endpoint URL] [--out DIR]
  [--keep-workdir]`
- `Entrypoint(name, version, agent_id, agent_version, display_name, source, run_name, tools, instrumentation,
  fn, scorer, make_client=None, prepare=None, external=False)`; `ToolDecl(name, effect, virtualization)`.
- `RunRequest` adds `evaluation_id`, `trace_id` (pre-allocated), `repeat_index`, `deadline_s`, `grace_s` and
  `run_attributes`.
- `RunResult` adds:
  - `timeout` status;
  - provenance (`evaluation_id`, `repeat_index`, entrypoint/agent/runner/SDK/Python versions, `platform`,
    `cases_hash`);
  - process facts (`pid`, `exit_code`, `signal`, redacted `stderr_tail`, `terminal_event_sent_by_runner`);
  - `isolation`;
  - child claims renamed `reported_effects` / `reported_fixture`;
  - `Metric.kind` (quality | safety | evidence).
- `Isolation(level: dev_guard | declared_container | hosted_sandbox, verified=False, mechanisms, declared_by,
  notes)`. The CLI refuses `hosted_sandbox`.

## 3. Security model and what the runner can and cannot do

**Can do (development guards):**
- Run each case in a new session and process group; enforce a deadline with SIGTERM, then SIGKILL; kill stragglers
  left in the group.
- Never forward `AGENTTRACE_RUNNER_*` credentials to agent code. Other variables pass only through an allow-list
  or an explicit `--pass-env`.
- Refuse, before spawning anything:
  - `live` tool modes;
  - write/irreversible/unknown tools without a declared mode;
  - tools it can't virtualize;
  - modes a tool's virtualization can't provide.
- Treat everything the child reports as an untrusted claim:
  - the result file is size-capped (1 MB) and strictly validated;
  - the trace id must match the pre-allocated one;
  - stderr tails are redacted;
  - raw logs are deleted unless kept explicitly.
- Never score a run that didn't complete, or whose evidence was incomplete, enforced by the executor independently
  of scorers.
- Close any trace the child left without a terminal event (timeout, crash, missing end event).

**Cannot do. These are not claimed, and are labelled in every result:**
- It is **not production-grade sandboxing.** Subprocess execution and the development network guard don't
  contain native code, `setsid()` escapes, filesystem access, memory/CPU exhaustion or hostile code.
  `isolation.verified` is always false. (The `sandbox` *tool mode* is a simulated in-memory store, not an isolation
  boundary.)
- It **can't verify** that it runs inside a container. `declared_container` is an operator statement.
- It **can't deny** an unmodified agent's network tool in-process. It can only redirect it to a fixture, or refuse
  to run it.
- It **can't prove enforcement** to AgentTrace. Refusals are reported as `enforcement="observed"`.
- It doesn't run live write tools under any configuration.

## 4. SECURITY BLOCKER before any external customer pilot: server-side enforcement trust

> **Update 2026-11-19:** addressed by AD-16 on branch `feat/ad16-enforcement-trust`, pending review
> (`ad16-enforcement-trust.md`). This section describes the gap as it existed in M2 PR 1.

AgentTrace's ingest (`backend/app/v3/ingest.py`, `_apply`, `tool_call` branch) stores the client-supplied
`enforcement` value as-is. This SDK never sends `enforced`, but a modified or malicious client could, and the UI,
policies and incidents would then present a client claim as server-side enforcement.

Before any customer pilot, a server PR must:
1. accept `enforced` only from the trusted in-process gateway, and downgrade or reject it from every SDK or runner
   source (with a test);
2. introduce an explicit, authenticated `runner_reported` level once runner identity exists;
3. close or mark spans left `running` when a runner closes a trace (today they stay open).

This PR documents the gap and doesn't change backend behaviour, as approved.

## 5. Remaining blockers for the production runner MVP

1. The server-side enforcement-trust fix (§4).
2. Runner identity and authentication: a runner-scoped token, held by the parent only, with results bound to the
   runner id and version.
3. Durable result storage: an authenticated, idempotent results-upload endpoint with `workspace_id` from day one,
   server-side recomputation of metrics from persisted evidence, and server-side comparison.
4. Real isolation for customer use: run the runner inside the customer's CI container or job (document a
   reference configuration with network policy), and optionally memory/CPU limits on Linux. Hosted sandboxes remain
   a separate RFC.
5. Tool virtualization for unmodified agents beyond library redirection: a runner-local recording/fixture proxy,
   with HTTPS limitations documented.
6. Gating policy: when, if ever, an advisory decision may block a CI check (repeats, budgets, flaky-case handling).
7. Tenancy, OIDC/roles and the M1 PR 2–4 items, before any multi-tenant exposure.

## 6. Validation (actual results, 2026-11-18, macOS arm64, Python 3.12.12)

| Check | Result |
|---|---|
| `pytest -m "not ollama"` (full backend suite) | **334 passed, 6 deselected, 0 skipped, 0 failed** (7 min 28 s): 296 pre-existing + 38 new (13 process, 8 SDK, 17 runner). No case-worker process left running afterwards |
| `pytest -m ollama` (Ollama `qwen2.5:7b-instruct` + API from the branch) | 5 passed, 1 failed: `test_real_research_agent_run` hit `ToolTimeoutError: search_documents exceeded its 5.0s timeout`. **Rerun alone: passed** (31 s). This branch doesn't change `backend/app` or the research agent. **Reproduced and pre-existing on `main`:** with fresh Ollama/API starts and the full `-m ollama` set, it failed 2 of 2 times on unmodified `main` (`54ae3d5`) and 2 of 3 times on this branch, with the identical error, and passed whenever run alone. The cause is **unproven** (a slow first retrieval call is a hypothesis only) |
| New real-model test `test_runner_real_model` | passed: real ReAct agent, 2 cases × 2 configs × 2 repeats in subprocesses. r01 passed 2/2 in both configs; r07 (injected HTTP 500) passed 0/2 (tool failure detected) in both; every case stable; advisory decision PASS (no change; CI [0, 0]) |
| `ruff check app tests ../examples ../sdk ../runner` | all checks passed. No pre-existing file was reformatted |
| `mypy` (backend) / `mypy` (runner package) | no issues (114 files) / no issues (13 files). Pre-existing SDK findings are followed silently (§1) |
| actionlint 1.7.12 on `ci.yml` | no findings |
| Packaging | `pip wheel` builds `agenttrace_sdk-0.1.0` and `agenttrace_runner-0.1.0`; installed into a clean venv, `agenttrace-runner run --help` works; the wheel contains only the 13 package modules |
| GitHub Actions | **not run.** The branch has not been pushed |

Bugs found and fixed during this PR:
- `tool_action` sent `arguments: null` when no arguments were given, which ingest rejects. It now always sends an
  object.
- The runner treated events rejected by ingest as delivered (`DeliveryReport.errors` vs `batches_failed`). Any
  delivery error now makes the evidence incomplete and the run not scorable.

Pre-review fixes (separate commit, 2026-11-18):
- **Oversized arguments.** `bounded()` truncates oversized values into a *string*, which ingest rejects for
  `arguments`. `tool_action` now always sends an object. The server applies its own size limit when storing.
- **Evidence cross-check.** Every tool action the runner virtualized must appear in the tool calls AgentTrace
  persisted. A missing one adds an `evidence_mismatch` metric, and the run is not scorable.
  - Both sides come from the agent process, so this catches lost or rejected telemetry, not a hostile agent that
    suppresses both.
  - Rejected telemetry (`delivery_failed`) and missing records (`evidence_mismatch`) are each covered by a test
    showing the run is never scored.
- **Isolation wording.** Every description now says explicitly that subprocess execution and the development
  network guard are **not production-grade sandboxing**. It also clarifies that the `sandbox` tool mode is a
  simulated in-memory store, not an isolation boundary.
- **Known, out of scope:** the existing `trace_tool` decorator has the same latent oversized-arguments issue
  (pre-existing; not changed here).
