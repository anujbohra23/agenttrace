# S1.2: source-bound API keys

Status: **implemented** on branch `feat/s1-2-source-bound-keys` (based on `main` @ `71628d8`). Committed locally, not
pushed, not merged, pending review. Date: 2026-11-19.

> **Scope.** Source binding separates **clients within one dedicated deployment** (one customer). It's **not**
> shared-SaaS tenant isolation; that's S2 (workspace columns, re-keying, PostgreSQL RLS). Key management is
> **CLI-only** here; the API and UI are S1.3.

## 1. The six cross-client vulnerabilities and how each is closed

| # | Before S1.2 | Now |
|---|---|---|
| V1 | Any client could append events (spans, tool calls, handoffs, state changes, links, metrics, agent-reported evaluations, the run's end) to any non-server trace id | **Trace ownership.** A trace belongs to the source of the event that created it (`traces.source`, now enforced; `owner_key_id` for audit), including placeholders created by out-of-order events. With a bound key, every event for an existing trace must come from its owner source. Otherwise it's refused per event (`not_trace_owner`), whatever its type, including **late** events. A trace with no recorded owner (legacy) is refused. A colliding trace id never merges data: the first source owns it, and the other's events are refused and recorded under the other's source |
| V2 | Any client could mark another client's trace **incomplete**: an invalid event naming its trace id (even before the trace existed), or a `telemetry_gap` metric | AD-16 completeness counts **only rejections sent under the trace's owner source**, before and after the trace exists. Another client's refusals are kept for audit but never degrade the owner. A gap report is an event like any other, so only the owner can send one |
| V3 | A client could use another's `source` and pre-claim its `(source, event_id)` ledger entries | **Source authorization.** The batch `source` must be one the key is bound to, otherwise the whole batch is refused (403) and nothing is applied: no trace, no ledger entry |
| V4 | Legacy V2 ingest had no source: any key could add spans to any SDK trace | V2 batches take an optional `source`. Without it, the key's **only** authorized source is used; a key bound to several sources gets 422. The same ownership rule applies (409 `not_trace_owner`). New V2 traces are claimed with a conditional update, so a concurrent create of the same id can't merge two clients |
| V5 | Any ingest key could overwrite another agent's SDK registration | `agent_registrations.owner_source`. Only the owning source may re-register; a registration owned by another source, or with no recorded owner, gets 409 `not_registration_owner`. Registration takes an optional `source`, with the same single-source derivation. `allowed_agents` applies to registration and ingest |
| V6 | Any key with `read` could read every trace | The **`read_own`** scope (for `sdk` and `runner` keys) allows exactly trace detail, V3 events and findings, for traces owned by the key's sources. Anything else gets the **same 404** as a nonexistent trace; there's no listing |

### Concurrent creates of the same trace id

Ownership is checked twice: before the event is applied, and again on the row actually used, inside the event's
savepoint. Under READ COMMITTED, another source can commit the same trace id between those two points; the second
check refuses that event. If both sources insert at once, PostgreSQL's primary key makes one wait and fail, and that
failure is reported as `not_trace_owner`. V2 inserts with `ON CONFLICT DO NOTHING` and then claims the trace with
`UPDATE … WHERE source IS NULL`. A losing V2 request gets 409, and its whole transaction is rolled back.
`test_source_bound_concurrency.py` exercises every case on real PostgreSQL with separate connections:
- 25 rounds of simultaneous V3 creates;
- a deterministic check-then-act interleaving (it fails without the second check, as verified before the fix was
  committed);
- a create blocked on another's uncommitted insert, observed through `pg_stat_activity`;
- HTTP races mixing V2 and V3 in all four combinations.

In every case exactly one source owns the trace, and spans, tool calls, ledger entries and run metadata all come from
that source.

## 2. Keys

| Type | Scopes (ceiling) | Bound to |
|---|---|---|
| `sdk` | `ingest`, `read_own` (default both) | ≥ 1 explicit source, optional agents |
| `runner` | `ingest`, `read_own` (default both) | ≥ 1 explicit source (the entrypoints it runs), optional agents |
| `service` | `read`, `operate`, `approve` (default `read`); **never `ingest`** | no sources |
| `legacy` | any (unchanged) | **unbound** (keys from before S1.2, and the Compose development key) |

- **Type ceilings:** a key's effective scopes are its stored scopes **limited by its type's ceiling**, so a stored
  scope beyond the type is never honoured. In `oidc` mode keys still can't approve (S1.1).
- **Secrets:** `atk_` + 256 bits from `secrets`. Only the SHA-256 is stored; a 12-character prefix identifies the
  key. The secret is printed **once**.
- **Expiry:** 90 days by default (`AGENTTRACE_KEY_DEFAULT_EXPIRY_DAYS`). A non-expiring key needs
  `--no-expiry --reason "…"`; the reason is stored (`expiry_override`), logged, and shown as `NON-EXPIRING (reason)`
  in every listing. Expired and revoked keys get 401. `last_used_at` is updated at most once a minute.
- **Validation:** sources and agents use the ingest contract's name pattern, and reserved sources (`in_process*`,
  `agenttrace.*`, `server:*`) can never be bound.
- **CLI:**
  ```
  python -m app.keys create --name orders-agent --type sdk --sources orders-prod [--agents orders] [--expires-days 90]
  python -m app.keys create --name ci-runner --type runner --sources orders-prod,orders-ci
  python -m app.keys create --name dashboards --type service --scopes read
  python -m app.keys rotate --key <id|name> [--grace-hours 24]   # new secret, same bindings; old one expires after grace
  python -m app.keys revoke --key <id|name>                      # immediate
  python -m app.keys list                                        # prefix, type, scopes, sources, agents, expiry, last use, state
  ```

**When binding is enforced** (`AGENTTRACE_REQUIRE_SOURCE_BINDING`):
- by default it's **on in `oidc` mode** and **off** in `local`/`token` development;
- when on, an unbound `legacy` key is refused for `ingest` and `read_own`. Reads with `read` are unaffected;
- **a bound key is always enforced,** in any mode;
- `local` mode (no keys) and unbound keys where binding is off behave exactly as before.

## 3. AD-16 interaction

- **Unchanged:** HTTP is never trusted; reserved sources are refused (and can't be bound); the server-owned guard runs
  **first**; enforcement claims stay unverified; gateway references from clients are discarded.
- **Completeness now means** "no known gaps **reported under the owner's source**". Another client can't make a
  trace look incomplete, and the owner's own rejected events and gap reports still mark it incomplete.
- **The owner's late events** are accepted and trigger the AD-16 auditable re-evaluation as before.

## 4. Known limitations (accepted for S1.2)

- **Trace-id squatting.** A trace belongs to whichever source creates it first. A client that learns another client's
  trace id **before** that client sends it can create it first, and the rightful client's events are then refused
  (a denial of service for that one trace, never a merge or a modification). Trace ids are 128-bit values generated by
  the client (the SDK uses `secrets`), so squatting requires a leak of the id or a predictable generator. The refused
  events are visible as `not_trace_owner` rejections under the rightful source. Mitigation is to keep using random
  ids. Server-assigned or source-namespaced ids would remove the problem but change the wire contract (a later phase).
- **Rejection spam.** Every refused event is stored in `ingest_rejections` for audit, with no per-key quota or rate
  limit. An authorized key can therefore grow that table (≤ 1000 events, ≤ 64 KB each, per batch). It can't affect
  another source's telemetry. Rate limiting and retention for rejections belong to the deployment hardening work,
  not S1.2.
- **Other limits:** not tenant isolation (S2). Key lifecycle events go to key columns and logs, not an audit table,
  and there's no API or UI (S1.3). `service` keys may approve in `token` mode (still refused in `oidc` mode).
  Traces with no recorded source are read-only for bound keys.

## 5. Runners and future evaluation uploads

- **A runner** uses a `runner` key bound to the sources of the entrypoints it runs. Its end-of-run event and gap
  reports then pass ownership, because the runner already sends them under the entrypoint's source. Its read-back
  uses exactly the three `read_own` routes.
- **The future results-upload endpoint** (M2) should accept a result only if every referenced trace is owned by one
  of the uploading key's sources and has complete telemetry, with attribution taken from the key.

## 6. Changed files

| File | Change |
|---|---|
| `backend/alembic/versions/e90b93c3638f_s1_2_source_bound_api_keys.py` | **additive:** `api_keys` gains type (existing rows become `legacy`), `allowed_sources`, `allowed_agents`, `key_prefix`, `expires_at`, `expiry_override`, `last_used_at`, `created_by`, `rotated_from`; `traces.owner_key_id`; `agent_registrations.owner_source`; index `ix_ingest_rejections_trace_source` |
| `backend/app/db/models.py` | the columns above |
| `backend/app/core/config.py` | `require_source_binding`, `key_default_expiry_days`, `source_binding_required()` |
| `backend/app/v3/auth.py` | key types and scope ceilings; `read_own` (3 routes); expiry; last use; the binding switch; the principal carries the bindings |
| `backend/app/v3/ingest.py` | `KeyBinding`, `IngestForbidden`, `resolve_source`; source and agent authorization; per-event ownership after the AD-16 guard, re-checked on the row used (race-safe); owner-scoped completeness; `owner_key_id` on creation |
| `backend/app/v3/contracts.py`, `v3/registry.py` | optional registration `source`; registration ownership |
| `backend/app/api/routes_v3.py`, `routes_traces.py`, `routes_v3_policy.py`, `api/deps.py` | the binding from the server-side key record; V2 source binding and ownership with a race-safe claim; `ensure_trace_readable` (404) |
| `backend/app/keys.py` | `create`, `rotate`, `revoke --key`, an extended `list` (`ensure` unchanged) |
| Tests | **new** `backend/tests/test_source_bound_keys.py` (31 adversarial tests) and `test_source_bound_concurrency.py` (7 PostgreSQL race tests). `test_auth_oidc.py`: the machine-key test now uses a bound key **and** asserts that an unbound key is refused for ingest in `oidc` mode |

No SDK, runner or frontend changes. The V3 SDK already sends `source`, and the runner already uses its entrypoint's
source.

## 7. Validation (local, 2026-11-19; GitHub CI results are in the pull request)

- **Backend:** `pytest -m "not ollama"` gave 516 passed, 6 deselected. That includes 31 tests in
  `test_source_bound_keys.py` and 7 in `test_source_bound_concurrency.py`. ruff and mypy are clean (125 files).
- **Pre-push review findings:**
  - The concurrency test found a real check-then-act race in V3 ingestion: a concurrent create could let one
    source's run metadata land on another source's trace. It's fixed by the second ownership check (section 1).
  - The deterministic test fails without that check.
- **Migration:** round trip on a disposable copy of the dev database, `464cfa1ccdb9 → e90b93c3638f → 464cfa1ccdb9 → head`.
  - A content hash of the historical tables was identical at every step.
  - A pre-existing key became `legacy`, unbound and non-expiring.
  - `alembic check` was clean. The dev database itself was not migrated.
- **Live:** a running API (token mode, disposable database) with two V3 SDK clients holding separate `sdk` keys.
  All 14 checks passed:
  - registration ownership;
  - delivery of each client's own runs;
  - every injected event refused as `not_trace_owner`;
  - source impersonation refused (403);
  - a V2 batch into the other client's trace refused (409);
  - `read_own` read-back with `complete` telemetry and only the owner's spans and metrics;
  - the same 404 for another client's trace as for a nonexistent one;
  - no listing.

  Revocation was effective on the next request, and no secret appeared in the server log.
- **Frontend (no changes):** Vitest 47 passed; typecheck and lint are clean.
