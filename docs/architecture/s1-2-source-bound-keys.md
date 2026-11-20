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

## 4. Runners and future evaluation uploads

- **A runner** uses a `runner` key bound to the sources of the entrypoints it runs. Its end-of-run event and gap
  reports then pass ownership, because the runner already sends them under the entrypoint's source. Its read-back
  uses exactly the three `read_own` routes.
- **The future results-upload endpoint** (M2) should accept a result only if every referenced trace is owned by one
  of the uploading key's sources and has complete telemetry, with attribution taken from the key.

## 5. Changed files

| File | Change |
|---|---|
| `backend/alembic/versions/e90b93c3638f_s1_2_source_bound_api_keys.py` | **additive:** `api_keys` gains type (existing rows become `legacy`), `allowed_sources`, `allowed_agents`, `key_prefix`, `expires_at`, `expiry_override`, `last_used_at`, `created_by`, `rotated_from`; `traces.owner_key_id`; `agent_registrations.owner_source`; index `ix_ingest_rejections_trace_source` |
| `backend/app/db/models.py` | the columns above |
| `backend/app/core/config.py` | `require_source_binding`, `key_default_expiry_days`, `source_binding_required()` |
| `backend/app/v3/auth.py` | key types and scope ceilings; `read_own` (3 routes); expiry; last use; the binding switch; the principal carries the bindings |
| `backend/app/v3/ingest.py` | `KeyBinding`, `IngestForbidden`, `resolve_source`; source and agent authorization; per-event ownership after the AD-16 guard; owner-scoped completeness; `owner_key_id` on creation |
| `backend/app/v3/contracts.py`, `v3/registry.py` | optional registration `source`; registration ownership |
| `backend/app/api/routes_v3.py`, `routes_traces.py`, `routes_v3_policy.py`, `api/deps.py` | the binding from the server-side key record; V2 source binding and ownership with a race-safe claim; `ensure_trace_readable` (404) |
| `backend/app/keys.py` | `create`, `rotate`, `revoke --key`, an extended `list` (`ensure` unchanged) |
| Tests | **new** `backend/tests/test_source_bound_keys.py` (26 adversarial tests). `test_auth_oidc.py`: the machine-key test now uses a bound key **and** asserts that an unbound key is refused for ingest in `oidc` mode |

No SDK, runner or frontend changes. The V3 SDK already sends `source`, and the runner already uses its entrypoint's
source.

## 6. Validation (run locally on 2026-11-19; CI has not run this branch)

- **Backend:** `pytest -m "not ollama"` gave 504 passed, 6 deselected (26 of them new in `test_source_bound_keys.py`).
  ruff and mypy are clean (125 files).
- **Migration:** round trip on a disposable copy of the dev database, `464cfa1ccdb9 → e90b93c3638f → 464cfa1ccdb9 → head`.
  - A content hash of traces, spans, jobs, findings, tool calls, registrations, rejections and keys was identical at
    every step.
  - A pre-existing key became `legacy`, unbound and non-expiring.
  - `alembic check` reported no differences after each upgrade.
  - The dev database itself was not migrated.
- **Frontend (no changes):** Vitest 47 passed; typecheck and lint are clean.
- **Not run:** Playwright and the live OIDC browser flow (no UI change), Ollama tests, compose smoke.
