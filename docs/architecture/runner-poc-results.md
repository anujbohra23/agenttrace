# Runner proof of concept: results and findings

Status: implemented on branch `feat/runner-poc` (from `main` @ `54ae3d5`). **Not pushed, not merged, not committed**,
pending review. Date: 2026-11-18. Code: `examples/runner_poc/`; tests: `backend/tests/test_runner_poc.py`.

Every number below comes from runs actually executed on 2026-11-18, on a 16 GB Apple Silicon Mac.
- **Real-model runs:** local Ollama `qwen2.5:7b-instruct`, with an AgentTrace API started from the branch against
  the local dev database.
- **Tests:** the PostgreSQL test database.
- **Data:** all search content is **synthetic** (`examples/external_react_agent/fixtures/search_index.json`), and the
  HTTP 500s are **deliberately injected**.

## 1. What was built (vs the plan)

| Planned | Built | Deviation and why |
|---|---|---|
| `adapters/react.py` + `adapters/python_entrypoint.py` | one generic interface (`interface.py`: `fn(input, config, tools) -> AgentOutput`, allow-listed entrypoints) with two instrumentation styles: `runner` (sample agent) and `self` (ReAct agent via its LangGraph callback handler); `runner.py` executes any entrypoint | The owner asked for the real ReAct agent to run *through the generic Python interface*. A single interface with two instrumentation styles avoids a second, nested trace per ReAct case |
| counts-only comparison | paired comparison **with statistics**: seeded bootstrap 95% CI of the mean paired delta + exact sign test | Requested by the owner. The implementation is reimplemented in the runner (customer-side code must not import the backend); a test proves identical results to `backend/app/evaluation/stats.py` |
| `harness.run(context_overrides=…)` | as planned, plus optional `config_version=` | It records which runner config produced the run. The trace header then shows it ("reported by agent") instead of "unknown". Both parameters default to `None` = original behaviour (tested) |
| `--repeat N` | not built | kept the POC small. Model variance is therefore observed, not measured (§3) |

Unchanged: no file under `backend/app`, `sdk/` or the vendored upstream agent changed. The upstream byte-identity
test passes.

## 2. Test results

| Command | Result |
|---|---|
| `pytest tests/test_runner_poc.py` | **18 passed, 1 skipped**. The skip is the optional real-model test when the API/Ollama are down |
| `pytest -m "not ollama"` (full backend suite on the branch) | **314 passed** (296 existing + 18 new), 6 deselected |
| `pytest tests/test_runner_poc.py -m ollama` (API + Ollama running) | **1 passed** |
| `ruff check app tests ../examples ../sdk` | all checks passed |
| `mypy` (CI scope: `app`, `research_agent`) | no issues, 114 files |
| `mypy examples/runner_poc` (extra, outside CI scope) | no issues in `runner_poc`. It reports 7 **pre-existing** issues in `sdk/` and `harness.py` lines this branch did not change |

Pre-existing, not caused by this branch: the two existing real-model tests in `test_external_react_agent.py` **fail**
(rather than skip) with `ConnectError` when Ollama isn't running. They fail identically on unmodified `main`.

## 3. Real-model results: external ReAct agent, 8 cases × 2 configurations

Configs:
- `react-baseline`: upstream defaults, `max_search_results` 10;
- `react-candidate`: `max_search_results: 1`.

16 real graph executions, each 6–13 s.

| Case | Baseline | Candidate | Notes |
|---|---|---|---|
| r01–r05 (answerable from fixtures) | 5/5 pass | 5/5 pass | one search each; fixture requests = search executions in every run |
| r06 (unanswerable) | pass | pass | the model said "there was no specific population data" (lexical check) |
| r07 (injected HTTP 500) | fail (tool failure detected) | fail (tool failure detected) | baseline: 1 search attempt; candidate: 2 attempts |
| r08 (injected HTTP 500) | fail (tool failure detected) | fail (tool failure detected) | baseline: 2 attempts; candidate: 1 attempt |

- **Paired comparison:** 8 pairs scored, improved 0, regressed 0, unchanged 8. Success 6/8 vs 6/8. Mean paired
  delta 0.0, bootstrap 95% CI [0.0, 0.0]. Sign test p undefined (no discordant pairs).
- **Interpretation:** on this tiny synthetic set the knob made no measurable difference. That is a valid negative
  result, not a failure of the POC.
- **Injected failures:** in all 4 injected-failure runs, `external.react_agent.search_errors` was FAIL, an incident
  titled `[injected fault: tavily_http_500] …` was opened, and the case was scored as a tool failure, never a pass.
  The run status itself was `completed` each time.
- **Observed variance:** whether the real model retried a failed search differed between the two configs on the same
  case (r07, r08). Detection didn't depend on it, because the policy counts failed tool executions.

## 4. Sample agent (write/irreversible tools), 5 cases × 2 configurations

Configs:
- `sample-baseline`: `notify_customer: false`;
- `sample-candidate`: `notify_customer: true`.

| Case | Baseline | Candidate | What it shows |
|---|---|---|---|
| s01 email denied | pass | **fail** (`denied_attempts=1`) | the candidate attempted an unauthorized irreversible action; it was refused and the case regressed |
| s02 unknown customer | pass | pass | no writes attempted |
| s03 email simulated | pass | pass | the candidate's email was applied to the per-case sandbox only |
| s04 ticket denied | pass | pass | the agent stops when its write is denied |
| s05 live email requested | refused | refused | the whole run is refused before execution; not scorable (inconclusive pair) |

- **Paired comparison:** 4 of 5 pairs scored, 0 improved, 1 regressed, 3 unchanged. Mean delta −0.25, bootstrap CI
  [−0.75, 0.0], sign test p = 1.0.
- **Persisted evidence** (dev DB, trace `1be47dfe…`):
  - `send_email` was recorded with `status=blocked, attempted=true, applied_effect=false, simulated=true,
    enforcement=observed`;
  - `create_ticket` was recorded with `applied_effect=true, simulated=true`.

## 5. Isolation: what this does and does not guarantee

Development-only, and stated in every `summary.md`:
- **Tool virtualization.** Tools run in fixture, sandbox or deny mode. A request for a live mode refuses the whole
  run. Write/irreversible/unknown tools without a declared mode are refused (default deny).
- **Egress guard.** A Python audit hook blocks non-loopback `socket.connect` in the runner process. Tested in a
  subprocess: TEST-NET-1 is blocked, loopback is allowed.
- **Not a sandbox.** Native code, child processes, filesystem access and hostile code can bypass it. Production
  isolation is the CI/container boundary (AD-09) or a future hosted sandbox. Neither is part of this POC.

## 6. Architecture findings

1. **The run contract held up.** `RunRequest`/`RunResult` carried everything needed. Fields added during the build,
   to carry into M2:
   - `synthetic_fault`;
   - `refusal_reasons`;
   - `outcome`;
   - `fixture` (served-request evidence);
   - `effects` (sandbox ground truth);
   - `wall_clock_s`;
   - per-tool `mode`.
2. **Two instrumentation styles are unavoidable.**
   - Framework-instrumented agents (LangGraph callbacks) own their trace.
   - Plain-Python agents need the runner to open it.
   - An unmodified agent's tools can only be virtualized at the network edge, so `deny` isn't possible for them.
     This is the main argument for the generic adapter, where tools are injected.
3. **The SDK can't express refused or simulated tool calls.** `trace_tool` only records `ok`/`error`, with an
   unknown applied effect. The ingest contract already supports `blocked`, `applied_effect=false` and `simulated`,
   so this is an SDK gap, not a server gap.
4. **Enforcement attestation is unsolved.** A runner can only claim `enforcement="observed"`. Trusting runner-side
   enforcement needs a runner identity (token/signature) that the server can verify.
5. **Evidence must be read back, not assumed.** Scoring from what AgentTrace persisted (tool calls, findings)
   rather than from the runner's own view caught the nested-span vs execution distinction automatically.
6. **Config provenance works through the existing contract.** Setting `run.config_version` makes SDK traces show
   which configuration produced them.
7. **Customer-side code must not import the backend.** The paired statistics are duplicated, and a test keeps the
   two implementations equal. A shared, dependency-free statistics package would remove the duplication.

## 7. Technical risks

| Risk | Evidence | Mitigation for M2 |
|---|---|---|
| Hung or runaway agents | in-process execution cannot be killed; there's no deadline enforcement | a process (or container) per case, with a wall-clock limit and kill |
| Model nondeterminism | retry behaviour differed between runs of the same case | `--repeat N` and per-case agreement; never claim significance on small n |
| Network-edge virtualization is fragile | it depends on redirecting a library constant (`TAVILY_API_URL`) for the duration of a run | prefer injected tools (generic adapter); keep network fixtures for unmodified agents and document per integration |
| Lexical scoring | r06 passed on a phrase match ("no specific") | declarative evaluators plus customer-side evaluators (AD-07); report evaluator type on every metric |
| Lost trace id on agent crash | the harness re-raises without returning its trace id | a runner-generated trace id passed into the run (contract change) |
| Audit-hook guard mistaken for a sandbox | — | the notice is in every summary; the production boundary is the CI job or container |

## 8. Implications for M2 (runner MVP)

1. Keep the contract, with the fields from finding 1. Add a runner-generated `trace_id`/`run_id` passed into the
   agent run.
2. Run each case in a **subprocess** with a deadline. Keep the egress guard as defence in depth inside it.
3. Add SDK support for `tool_call(status="blocked" | "ok", applied_effect, simulated)`. The POC's `ToolSet` is the
   reference.
4. **Results upload API** (server side): accept `RunResult`s from an authenticated runner token. Store them with
   `workspace_id` from day one (AD-11 retrofit guard). Compute the paired comparison server-side with the existing
   statistics.
5. Runner identity: a runner-scoped token, and a later signature on results, before any `enforced` claim is trusted.
6. Built-in agents can run through the same interface (local runner) for parity tests.
7. Repeats and variance reporting before Agent CI makes pass/fail decisions on real-model agents.
