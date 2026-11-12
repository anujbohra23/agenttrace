# V3 progress log

Resume from here after an interruption: check `git status` and this file before re-running anything expensive.

## Status
| Phase | State | Evidence |
|---|---|---|
| P0 architecture/compat | done | migration f1bf3ee56cda (additive, legacy backfill), round-trip test; config version labels; 166 tests |
| P1 SDK + observability | done (UI build pending P5) | SDK v3, /api/v3/ingest, 15 adversarial tests, 5 SDK tests, inventory_agent live run (45 events, OBSERVE) |
| P2 policies + refund simulator | done | engine 22 tests, refund 11 tests (18 frozen scenarios), gateway preflight, policy API + UI |
| P3 multi-agent provenance | done | 15 frozen cases (7 base + 8 injected), lineage localizer, incidents, UI |
| P4 replay + generic optimizer | done | ReplaySpec/OptimizerSpec cores, refund + finance adapters, approve/rollback loop, Replay Lab + Optimize UI |
| P5 hardening + docs | done | 227 backend, 14 vitest, 13 playwright (2 gated skips), smoke OK, docs/v3 complete |

## Log
- 2026-11-11: baseline measured (BASELINE.md); branch `feat/v3-reliability` created; no background jobs running.
- P0/P1: V3 schema (registrations, api_keys, tool_calls, handoffs, state_transitions, trace_links, run_metrics,
  ingest_ledger; actor/source/environment columns), capability registry (server-granted), local/token auth, V3
  ingestion (idempotent ledger, collisions, out-of-order, late flag, traceparent, partial OTel GenAI mapping),
  readable config versions on traces, SDK v3 (trace_run/start_span/trace_tool/record_*), external inventory agent,
  Agents directory + agent overview + causal events panel. Tests: 171 backend passing (`pytest -m "not ollama"`).
- Next: P2 policy engine + refund simulator.
- P2: typed JSON policy DSL (7 rule kinds, extra=forbid, no code), deterministic evaluator with PASS/FAIL/UNKNOWN/
  NOT_APPLICABLE + witnesses; immutable policy versions (content hash); posthoc findings; PolicyGateway preflight
  (FAIL or UNKNOWN on write/irreversible denies; attempted != applied recorded); SimulatedOrderService (PostgreSQL,
  disposable env per run, idempotency keys honoured, deterministic faults: timeout-after-apply, concurrent
  cancellation, dependency outage); LiveRefundService always refuses; refund agent + 18 frozen synthetic scenarios
  (9 optimization / 9 holdout). Measured on the simulator (test DB, rules interpreter, deterministic):
  * default fast-path config: 8/18 outcomes correct, $370.00 over-refunded; posthoc catches 10/10 wrong refunds via
    refund.requires_eligibility (but also flags 2 correct small refunds as process violations).
  * same config + preflight gateway: $0.00 over-refunded, 6/18 correct (valid fast-path refunds are blocked and
    escalated: enforcement prevents harm but does not fix the workflow).
  * checked config (eligibility check, capped amount, stable idempotency key, recheck): 18/18 correct, 0 FAILs.
  * honest limitation: stale state (order cancelled after the check) is invisible to posthoc policies on recorded
    evidence; only the recheck knob / simulator ledger reveal it.
  Tests: 204 backend passing.
- P3: finance_report_workflow (fin_researcher -> fin_analyst -> fin_writer; deterministic, synthetic corpus of 7
  fictional reports with mixed units, quarter-before-annual lines, a superseded report). Typed handoffs
  (revenue_figures.v1, growth.v1, report.v1) with source_refs; span actor column populated. Generic causal
  localizer (app/v3/causal.py) with trusted per-schema checkers: ok / corrupt / unverifiable, earliest root,
  downstream edges marked propagated. Incidents table (basis: deterministic_lineage | policy_rule) opened from
  localization and critical refund policy FAILs; ack/resolve API + UI. Measured (deterministic):
  * default config 4/7 base cases correct; all 3 failures localized to fin_researcher (period mismatch on
    Kestrel/Orrin, superseded source on Tamsin); the 3 "correct" runs still flagged unverifiable (no units).
  * safe config 7/7 correct, localization clean, no policy FAILs.
  * 8 injected cases: root agent and field correctly localized in all 8 (tests assert each; localizer verified
    not to read the injection label).
  Tests: 218 backend passing.
- P4: generic replay core (app/v3/replay.py): trusted ReplaySpec per agent, fresh sandbox per replay
  (environment=replay, new simulator env from the same frozen fixture, fixture hash checked), replay_of trace
  link, stage checkpoints with invalidation (earliest affected stage and all downstream re-run), REPLAY_UNAVAILABLE
  (409) for agents without adapters, unknown knobs rejected (extra=forbid). Generic optimizer core
  (app/v3/optimize.py) reusing autopilot_* tables and the config registry: single-knob rung, successive halving,
  greedy accumulation, pairwise interactions over non-harmful singles, holdout used only for baseline vs finalist
  (paired), adapter safety gates, RECOMMEND registers a version awaiting approval; approval/rollback via the
  existing registry endpoints; runs use the active approved version. Measured (test DB, deterministic):
  * refund_agent: optimization 4 → 9 of 9; holdout +3 / -0 of 9; over-refunds $370 → $100 (warn: residual from
    timeout-retry and stale-state cases that exist only in the holdout); critical policy FAILs 13 → 0. RECOMMEND.
  * finance_report_workflow: optimization 2 → 4 of 4 (period_match=strict + unit_mode=attach +
    unit_handling=normalize; the last two only help together, found by the pairwise rung); holdout +0 / -0 of 3
    (warn: fw-tamsin needs prefer_latest_source, which no optimization case exercises). RECOMMEND with warning.
  * research_agent keeps the V2 Autopilot pipeline (model-backed); it was not ported onto the V3 core.
  Tests: 226 backend passing.
- P5: scripts/v3_seed_demo.py (deterministic, API-driven, nothing promoted) and scripts/v3_smoke.sh run against
  the live stack: OK. Production build OK; Playwright 13 passed (new tests/e2e/v3.spec.ts: agents, preflight
  block + findings + replay lab, lineage localization, optimize detail), 2 promotion tests skipped by design.
  Fixed regressions found here: V2 /api/autopilot/jobs listed V3 jobs (now filtered); V2 Autopilot deep link
  failed for runs older than the 100 most recent (now fetched explicitly). Docs: ARCHITECTURE,
  INTEGRATION_GUIDE, POLICIES, REPLAY_AND_SAFETY, OPTIMIZER, EVALUATION, DEMO, FAILURE_MATRIX (30 rows mapped
  to tests), LIMITATIONS. Final: ruff (app/tests/examples/sdk) and mypy clean, alembic check no drift,
  227 backend tests passing. Not committed (no request to commit).
- Hardening pass (2026-11-12, from commit 495f500; not committed):
  * Release gates: `app/optimization/release.py` (quality / safety / deployment, absolute invariants, unknown
    evidence blocks, persisted `release_gate_decisions`, guard inside `registry.promote`, refusals audited).
    Refund and finance recommendations are now BLOCKED_UNSAFE (were RECOMMEND); a safe improvement is ELIGIBLE.
  * TOCTOU: row-locked, idempotent `issue_refund`; conditional writes with transaction-time revalidation;
    agent `conditional_write` knob + reconciliation after lost responses; resolution of unknown effects recorded.
  * Durable jobs: queue kind `v3_optimize` on the batch lane, 202 submission, idempotency key, one active job per
    agent (partial unique index), owner, cancellation, budgets, persisted progress/events, auto-resume from
    persisted results after lease expiry (≤ 3 attempts), interrupted sandbox traces marked FAILED.
  * Unification: optimization adapter registry for all three agents; research uses `autopilot_v2` strategy
    (search/replay unchanged) with shared cancellation, events, release record and promotion path.
  * Fixed on the way: registry first-boot/version-numbering race (advisory lock), recommendation `diff` shape
    shown as "undefined → undefined" in the UI, unknown-effect over-counting for reconciled retries.
  * Tests: 278 backend (51 more than before), 14 Vitest, 14 Playwright (+1 live progress/cancel), smoke OK.
- External LangGraph integration (2026-11-12, branch feat/external-langgraph-integration from main 1dd10d5):
  official langgraph/examples is archived (ReAct notebooks are redirect stubs), so the maintained
  langchain-ai/react-agent @ d3b77136 (MIT) is vendored byte-identically (hash-checked). SDK
  `LangGraphV3Handler`; `tool_errors` rule kind; `synthetic_fault` on V3 run events; generic posthoc evaluation +
  incidents for finished SDK runs; local Tavily fixture server. Real Ollama runs on the dev stack: success trace
  8f2f72527c94a471221cad9066c63878 (both policies PASS); injected HTTP 500 trace
  2dd37c12dcf0290c448596926019c58a (search failed on attempts 1 and 2; search_errors FAIL; incident
  df126dd392e1411c8b21deaecb72b740). Tests: 296 backend + 2 real-Ollama.
