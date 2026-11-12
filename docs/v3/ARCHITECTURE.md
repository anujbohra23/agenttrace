# AgentTrace V3 architecture

V3 adds an agent-reliability layer beside the V1 (observability/evaluation) and V2 (replay/Autopilot) code.
Nothing in V1/V2 was removed; V3 reuses the trace store, job tables, config registry and UI shell.

```
            SDK v3 (any Python agent)          built-in agents (in-process)
                 │ POST /api/v3/ingest              │ Recorder → same ingest path
                 ▼                                  ▼
   ┌──────────────────────────── ingestion (app/v3/ingest.py) ─────────────────────────────┐
   │ schema 3.x · per-event validation · 64 KB/event, 1000/batch · (source,event_id) ledger │
   │ duplicates/collisions · out-of-order placeholders · late flag · redaction · traceparent │
   └───────────────────────────────────────────────────────────────────────────────────────┘
        traces/spans (+actor, source, environment, workflow_id) · tool_calls · handoffs
        state_transitions · trace_links · run_metrics            (PostgreSQL, additive migrations)
                 │                      │                         │
     policy engine (pure)      causal localizer (pure +     capability registry
     app/v3/policy/engine.py   trusted checkers)            app/v3/capabilities.py
     posthoc findings ·        app/v3/causal.py             OBSERVE / REPLAY / OPTIMIZE
     PolicyGateway preflight   → incidents                  = min(declared, installed adapters)
                 │                      │                         │
                 └──────────────┬───────┘             ┌───────────┴───────────┐
                                ▼                     ▼                       ▼
                         incidents table      replay core             optimizer core
                                              app/v3/replay.py        app/v3/optimize.py
                                              (ReplaySpec)            (OptimizerSpec) → autopilot_* tables
                                                     │                       │      → config registry (approve/rollback)
                                              sandbox environments: sim_* tables (refund), frozen corpus (finance)
```

## Components

| Area | Module | Notes |
|---|---|---|
| Event contract | `app/v3/contracts.py` | Pydantic models, discriminated by `type`; unknown fields ignored and counted |
| Ingestion | `app/v3/ingest.py` | one savepoint per event; a bad event never poisons the batch |
| Registry | `app/v3/registry.py` | built-in + SDK registrations; legacy V2 agents back-filled as OBSERVE |
| Capabilities | `app/v3/capabilities.py` | trusted adapters installed from code (`app/v3/adapters_install.py`) |
| Auth | `app/v3/auth.py` | `local` (loopback only) or `token` (sha256-hashed keys, scopes read/ingest/operate/approve) |
| Policies | `app/v3/policy/` | typed JSON DSL, deterministic evaluator, immutable versions, gateway |
| Simulator | `app/v3/sim/order_service.py` | disposable PostgreSQL environments; `LiveRefundService` always refuses |
| Causal | `app/v3/causal.py`, `app/v3/incidents.py` | lineage checks per handoff schema; incidents carry their `basis` |
| Replay | `app/v3/replay.py` | stage checkpoints, invalidation, `replay_of` links, REPLAY_UNAVAILABLE |
| Optimizer | `app/v3/optimize.py` | bounded search, holdout pairing, safety gates, approval-only promotion |
| Reference agents | `examples/refund_agent`, `examples/finance_workflow`, `examples/inventory_agent` | all synthetic |
| API | `app/api/routes_v3*.py` | under `/api/v3` |
| UI | `frontend/app/{agents,policies,incidents,optimize}`, `components/v3/*` | trace page gains findings, lineage, causal events, replay lab |

## Data model additions (migrations `f1bf3ee56cda`, `1dacc4165212`, `3bb4cb52c1bd`)

All additive. Existing traces were back-filled with `environment='legacy_unknown'` and a `source`
derived from how they were recorded; the migration round-trip is tested (`tests/test_v3_migration.py`).

* `agent_registrations`, `api_keys`, `ingest_ledger`
* `tool_calls` (effect, attempted vs applied_effect, enforcement, idempotency key, simulated)
* `handoffs` (typed fields with unit and source_ref), `state_transitions` (captured vs inferred), `trace_links`, `run_metrics`
* `policy_versions` (immutable, content-hashed), `policy_findings` (posthoc/preflight, witness)
* `sim_environments`, `sim_orders`, `sim_ledger`, `sim_effect_attempts`
* `incidents` (dedupe key, basis: `policy_rule` | `deterministic_lineage` | `ai_diagnosis`)

## Observed facts vs diagnoses

Everything V3 computes (policy findings, lineage localization, simulator ground truth) is a deterministic
function of recorded evidence and is labelled as such in the API (`kind: observed_rule_evaluation`,
`basis: deterministic_lineage`). The V1/V2 LLM failure investigator remains separate and is presented as a
hypothesis. When evidence is missing, the answer is UNKNOWN / unverifiable, never PASS.
