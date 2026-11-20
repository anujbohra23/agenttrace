# S1.3a: administration backend (members, invitations, API keys, audit)

Status: **implemented** on branch `feat/s1-3a-admin-backend` (based on `main` @ `2b9319d`). It's committed locally,
not pushed and not merged, pending review. Date: 2026-11-20.

> **Scope.** These are backend APIs, services, the CLI and audit for one dedicated deployment (one workspace). There's
> **no UI** (S1.3b and S1.3c) and no shared tenancy (S2). The admin API exists **only in `oidc` mode**. In `local`
> and `token` mode it returns 404 `admin_requires_oidc`, and the CLI (`python -m app.admin`, `python -m app.keys`)
> stays the tool.

## 1. Authorization layers (all server-side)

| Layer | What it enforces |
|---|---|
| `required_scope` (`v3/auth.py`) | Every `/api/admin` path maps to the **`admin`** scope, reads included. Only the human `admin` role holds it (`ROLE_SCOPES`). It isn't in `SCOPES`, so **no API key of any type can hold it**, legacy keys included, and `_key_principal` refuses it explicitly. Cookie-authenticated writes pass the S1.1 same-origin (CSRF) check first. |
| `require_admin` (`api/routes_admin.py`) | oidc mode, an oidc principal, and the admin role with a user id |
| `admin_service` | Inside a per-workspace advisory lock: the actor is **re-read** as an active admin, plus fresh authentication, self-protection, the last-admin rule and optimistic `expected_role` |

**Refusal audit:** an authenticated caller refused at an admin endpoint is written to the audit log as
`admin.access_denied`. That covers a non-admin user, any API key, and a valid session with a foreign Origin.
Unauthenticated requests aren't audited.

## 2. Fresh authentication (OIDC `auth_time`)

Creating or rotating API keys, changing roles, **re-enabling** users and inviting **admins** all require that the
provider authenticated the user within `AGENTTRACE_ADMIN_REAUTH_WINDOW_S` (default 900 s).

- **The provider's time is stored on the session.** The ID token's `auth_time` goes into `auth_sessions.auth_time`.
  Rotation carries it over and never refreshes it. A token without `auth_time` gives `NULL`, which is **never
  fresh**. A non-numeric `auth_time`, or one in the future, makes the ID token invalid.
- **Reauthentication flow:**
  1. `GET /api/auth/login?reauth=1&next=…` sends `max_age=0` and `prompt=login` to the provider, and stores the
     attempt's start time with `max_age`.
  2. The callback then **requires** an `auth_time` that is no earlier than the attempt (60 s clock leeway) and within
     `max_age`.
  3. If the provider didn't authenticate again, it returns 401 `reauth_failed` or `reauth_not_fresh`. The existing
     session stays as it was, still not fresh.
- **The check is on the backend.** A stale session gets 403 `reauth_required` with
  `details.reauth_url = /api/auth/login?reauth=1`, and the refusal is audited.
- **Exempt actions:** disabling users, revoking keys and revoking invitations are protective, so they never wait for
  freshness. Non-admin invitations don't need it either.
- **The CLI is exempt:** it requires shell access to the server, which already implies database access. Its actions
  are audited as `cli:<os user>`.

## 3. Rules

- **No self-service:** nobody changes their own role or disables or enables themselves (403 `self_change`). Only
  admins reach the service.
- **Last active admin:** demoting or disabling the only active admin is refused (409 `last_admin`), and that applies to
  the CLI too.
  - All membership changes take `pg_advisory_xact_lock(hashtext('agenttrace.memberships:<ws>'))`, then re-read the
    actor's role.
  - Two admins demoting or disabling **each other** at the same moment can't both succeed.
  - An admin demoted while waiting for the lock is refused (`actor_not_admin`).
- **Concurrent edits:** `expected_role` gives 409 `stale_role` if the role changed meanwhile.
- **Invitations:**
  - one pending invitation per email (a new one supersedes the old one, which is audited);
  - an email that already belongs to a member gets 409 `already_member`;
  - **admin invitations need `confirm_admin: true` plus fresh authentication**;
  - acceptance at sign-in is audited (`invitation.accepted`).
- **Disabling** revokes every session of the user in the same transaction. Re-enabling doesn't revive old sessions:
  the user signs in again.
- **Keys:**
  - validation is the S1.2 `app.keys.create_key`: types, scope ceilings, reserved sources, and a reason for
    non-expiry;
  - in oidc mode a key with `approve` is refused (`keys_cannot_approve`);
  - rotation keeps the bindings (grace period of 0–168 h);
  - revocation is immediate.

## 4. Audit (`admin_audit_events`)

**Columns:** `id`, `workspace_id`, `at`, `actor` (`user:<id>` / `cli:<name>` / `key:<name>`), `action`, `outcome` (`ok`
/ `refused`), `target_type`, `target_id`, `details`.

**Actions:** `key.created`, `key.rotated`, `key.revoked`, `invitation.created`, `invitation.revoked`,
`invitation.accepted`, `member.role_changed`, `user.disabled`, `user.enabled`, `admin.access_denied`.

- **A successful change and its audit row commit in one transaction.** If writing the audit row fails, the change is
  rolled back (tested).
- **A refusal is durable without committing the refused change.** The request transaction is rolled back, then the
  refusal is written in its own transaction. The test covers a refusal injected after partial work (an invitation
  already superseded): only the refusal row survives.
- **Append-only:** a PostgreSQL trigger refuses `UPDATE` and `DELETE`, and there's no update or delete path in code.
- **Secret-free:** `details` is checked before it's stored. Keys such as `secret`, `key_hash`, `token`, `session`,
  `nonce` and `state`, or any `atk_…` value, are refused. Key events carry id, name, the 12-character prefix, type,
  scopes, sources, agents, expiry, `non_expiring` and the non-expiry reason, so **non-expiring keys stand out in the
  audit**.
- **History is not invented:** the log starts at this migration.

## 5. API (`/api/admin`, oidc mode, admin only; every response is `Cache-Control: no-store`)

| Method | Path | Fresh auth |
|---|---|---|
| GET | `/members`, `/invitations`, `/keys`, `/sources`, `/audit?action&actor&target_id&outcome&before&limit` | – |
| PATCH | `/members/{user_id}` `{role, expected_role?}` | ✓ |
| POST | `/members/{user_id}/disable` | – |
| POST | `/members/{user_id}/enable` | ✓ |
| POST | `/invitations` `{email, role, days=7, confirm_admin=false}` | admin role only |
| POST | `/invitations/{id}/revoke` | – |
| POST | `/keys` `{name, type, sources, agents?, scopes?, expires_days?, no_expiry_reason?}` returns `{key, secret}` | ✓ |
| POST | `/keys/{id}/rotate` `{grace_hours=24}` returns `{key, secret}` | ✓ |
| POST | `/keys/{id}/revoke` | – |

- **Secrets:** a key's secret appears **only** in the create or rotate response. It's never in a listing, the audit
  log, the logs or any later response (tested).
- **`/api/auth/me`** adds `scopes` and `can_admin`, which are for display only, plus `session`: `expires_at`,
  `idle_expires_at`, `auth_time`, `fresh`, `fresh_until`, `reauth_window_s`, `reauth_url`. The S1.1 fields are
  unchanged.

## 6. CLI

`python -m app.admin` gains `enable-user`, `set-role`, `revoke-invitation` and `audit`. `invite` and `disable-user`
now go through the service. `python -m app.keys create|rotate|revoke` go through the service. `ensure` (the Compose
development key) audits a creation or rotation. CLI refusals are audited as well.

## 7. Migration `63ba4f313a1e` (additive)

- **New:** the `admin_audit_events` table, with 3 indexes and the append-only trigger and function.
- **New nullable columns:** `auth_sessions.auth_time`, `login_attempts.max_age`, `users.disabled_by`,
  `memberships.updated_at` / `updated_by`, `invitations.revoked_by`.
- **Existing rows** get NULL. Sessions from before the migration therefore aren't fresh until the next sign-in.

## 8. Validation (local, 2026-11-20; CI not run on this branch yet)

- **Backend:** `pytest -m "not ollama"` gave **554 passed**, 6 deselected. That includes 38 new tests in
  `test_admin_api.py`. ruff and mypy are clean (128 files).
- **Mutation checks:**
  - Disabling the in-lock admin re-check makes 3 concurrency tests fail.
  - Removing the advisory lock makes both "admins act on each other" race tests fail on every run.
- **Migration:** round trip on a disposable copy of the dev database, `e90b93c3638f → 63ba4f313a1e → e90b93c3638f → head`.
  - A content hash of the historical tables, plus seeded S1.1 identity rows, was identical at every step.
  - The new columns are NULL on existing rows.
  - The trigger refused UPDATE, and the downgrade removed the table and the function.
  - `alembic check` was clean. The dev database itself was not migrated.
- **Frontend (no changes):** Vitest 47 passed; typecheck and lint are clean.

## 9. Known risks and limits

- **`admin.access_denied` volume:** any authenticated caller can add refused rows, with no rate limit. A cross-site
  page can do the same through a signed-in victim's browser; those rows are recorded as `csrf_rejected`.
- **Fresh authentication depends on the provider:** it must honour `max_age` / `prompt=login` and send a truthful
  `auth_time`. A provider that never sends `auth_time` makes every sensitive action impossible, which fails closed.
  This should be documented per provider in S1.4.
- **Audit pagination:** `before` is strictly earlier than the cursor, so events sharing exactly the same timestamp as
  a page boundary could be skipped. The UI (S1.3c) should page by `(at, id)`.
- **Invitations are not emailed:** the admin shares the sign-in URL.
- **The append-only trigger** doesn't stop a database superuser (`TRUNCATE`, or dropping the trigger).
