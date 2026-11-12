# V3 architecture decisions

**ADR-1: V3 layer beside V1/V2, not a rewrite.** V1/V2 tables, routes, the optimizer graph and tests stay as they are.
V3 adds tables (additive migrations) and services under `backend/app/v3/`. V2 research Autopilot keeps working; V3's
generic optimizer wraps the research agent through an adapter instead of replacing the V2 graph.

**ADR-2: Capabilities are granted by the server, not by the agent.** An agent *declares* capabilities at
registration, but its *effective* capability is the minimum of what it declares and what trusted server-side code
provides. REPLAY requires a replay adapter installed in this repository; OPTIMIZE also requires an optimizer adapter
with typed knobs. An SDK payload can never grant itself REPLAY or OPTIMIZE.

**ADR-3: One event model, three ingestion paths.** The V3 event types are span, tool_call, handoff, state_transition,
link, metric and evaluation. Built-in agents write them in-process through the tracer and the V3 recorder; SDK v3 sends
batches to `POST /api/v3/ingest`; V2 SDK payloads (`/api/ingest/traces`) are still accepted. Every event carries
`(source, event_id)` for idempotency and a `schema_version`.

**ADR-4: The policy engine is a typed JSON rule language evaluated by a pure function.** There is no eval, Jinja or
imported code. Outcomes are PASS / FAIL / UNKNOWN / NOT_APPLICABLE, and every evaluation produces a witness that
references persisted spans and fields. *Posthoc* findings are computed from traces. *Preflight* enforcement happens
only inside the trusted `PolicyGateway`, which sensitive simulated tools call before acting.

**ADR-5: Simulators, not live integrations.** The refund and multi-agent reference agents act only on PostgreSQL-backed
simulator environments (`sim_*` tables), each with its own fixture hash. Every replay gets a fresh disposable
environment. The "live" refund path is a stub that always refuses, so tests can prove replays never reach it.

**ADR-6: A generic optimizer core with adapters.** `OptimizerAdapter` declares knobs (typed, bounded, with a safety
impact), protected invariants, case partitions, `reproduce`, `propose` and `evaluate`. The core handles validation,
deduplication, target replay, successive halving, held-out checks, the policy and recommendation, and persistence (it
reuses the `autopilot_*` tables, keyed by `agent_id`). The core contains no agent-specific branches.

**ADR-7: Local auth model.** `AGENTTRACE_AUTH_MODE=local` (the default) accepts unauthenticated requests only from
loopback. `token` mode requires API keys with scopes `ingest`, `read`, `operate` and `approve`; keys are stored as
SHA-256 digests. This is a single workspace (`default`); multi-tenancy is out of scope and documented as such.

**ADR-8: Unknown stays unknown.** Missing provenance is backfilled as `legacy_unknown`, missing evidence yields an
UNKNOWN policy verdict, an unfaithful replay is INCONCLUSIVE, and missing token counts stay null.

## ADR-9: Fail-closed release gates, separate from quality (2026-11-12)
Quality improvement, safety compliance and deployment eligibility are separate verdicts. Safety invariants are
absolute (`max_total=0`), so "less unsafe than the baseline" is not enough; unknown evidence blocks. Enforcement
lives in `registry.promote`, so no client (UI, API, script) can bypass it; rollback stays ungated. Alternative
rejected: relative safety gates (they let a $100 over-refund pass because the baseline was $370).

## ADR-10: Shared contracts, not a forced single search (2026-11-12)
All optimizers share adapters, job control, events, cancellation, the release record and the promotion path.
The research agent keeps its V2 LangGraph search and replays (see OPTIMIZER.md for the blockers). Grid jobs
auto-resume from persisted per-case results; model-backed V2 jobs keep manual resume.
