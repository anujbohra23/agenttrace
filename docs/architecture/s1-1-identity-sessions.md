# S1.1: identity and sessions

Status: **implemented** on branch `feat/s1-1-identity-sessions` (based on `main` @ `99adc7b`). Committed locally, not
pushed, not merged, pending review. Date: 2026-11-19.

This is the first PR of milestone S1 (authenticated single-tenant deployments for design partners). **Not included**
(later PRs):
- source-bound API keys and trace ownership (S1.2);
- the UI sign-in pages and role-aware UI (S1.3);
- quotas and the authenticated deployment profile with TLS, plus disabling built-in demo agents (S1.4);
- shared multi-tenancy, RLS and the S2.2 re-keying (S2).

## 1. Modes

| `AGENTTRACE_AUTH_MODE` | Who can call the API | Status |
|---|---|---|
| `local` (default) | loopback only, no login | **unchanged** (development) |
| `token` | requests with a scoped API key | **unchanged** |
| `oidc` (new) | **people**, signed in via an OpenID Connect provider (server-side session cookie); **machine clients**, via scoped API keys | new |

**In `oidc` mode:**
- **Users never get `ingest`:** telemetry needs an API key.
- **Approvals require a signed-in user:** a key with `approve` is refused.
- **The shared development `web-proxy` key is refused:** configuring it on the UI can't bypass sign-in.
- **API keys are refused on proxied browser requests:** the UI proxy marks every request it forwards with
  `x-agenttrace-client: web`, and strips any browser copy. So a key of **any** name configured on the proxy can't
  stand in for a user's session. Direct machine clients aren't affected, and `token` mode ignores the marker.
- **Startup guard:** a misconfigured deployment refuses to start (`validate_auth_settings`). The issuer and public URL
  must be https, and the client id and secret are required.
  - `AGENTTRACE_OIDC_ALLOW_INSECURE_LOCALHOST` permits `http://localhost`, for testing only.
  - It's **refused unless both the issuer and the public URL are localhost URLs**, so it can't be enabled on a real
    deployment.

## 2. Architecture

```
browser ──► UI /api proxy (same origin) ──► FastAPI
              forwards only the two          /api/auth/login     → provider (state, nonce, PKCE S256)
              sign-in cookies, both ways     /api/auth/callback  → code exchange (Authlib) + ID token check (joserfc)
                                             /api/auth/logout    → server-side revocation
                                             /api/auth/me
                                             every other route: session → role → scope, or API key → scope
```

**Libraries, no custom cryptography:**
- **Authlib 1.9.9:** the OAuth 2.0/OIDC client, the authorization URL with S256 PKCE, the code exchange and client
  authentication;
- **joserfc 1.8.0:** JWS verification against the provider's JWKS and the claims registry;
- **httpx2:** the HTTP client Authlib's integration uses;
- **`secrets` and `hashlib`:** random tokens and their SHA-256;
- **`hmac.compare_digest`:** the state comparison.

**Checks the relying party performs:**
- **Discovery:** the discovered `issuer` must equal the configured issuer (mix-up protection), and the endpoints must
  be https.
- **ID token:**
  - the signature, using asymmetric algorithms only (`alg=none` and HMAC with a public key are rejected);
  - `iss`, `aud` (must contain the client id; with several audiences, `azp` must be the client id), `nonce` (bound to
    the login attempt), `exp`/`iat` (60 s leeway) and `sub`;
  - an unknown `kid` triggers one JWKS refresh.
- **Login attempt:**
  - state, nonce and the PKCE verifier are stored server-side (`login_attempts`), bound to the browser by the hash of
    a short-lived `__Host-agenttrace_login` cookie;
  - it's **single use** (deleted before any check, so a replay fails) and expires after 10 minutes;
  - a callback without the matching cookie is refused (login CSRF).
- **Access:**
  - identity is `(issuer, subject)`; email is display data only;
  - access comes from a membership, or from an invitation for a **verified** email (`email_verified`), consumed once;
  - otherwise 403 `no_access`, and **no session is created**.
- **Return path** (`next`): only same-origin relative paths; `//host`, absolute URLs, backslashes and `javascript:`
  fall back to `/`.

**Sessions** (`auth_sessions`):
- **Token:** 256-bit, random; only its SHA-256 is stored.
- **Cookie:** `__Host-agenttrace_session`, with HttpOnly, Secure, SameSite=Lax, Path=/ and no Domain.
- **New on every sign-in,** so there's no fixation.
- **Lifetime:** absolute 12 h and idle 2 h, both configurable.
- **Families:** every token from one sign-in shares a `family_id`.
- **Rotation every 15 min:**
  - it happens **once**: concurrent requests serialize on a row lock and re-check, so a session never forks into two
    live tokens;
  - the new token keeps the original absolute expiry;
  - the previous token stays valid for 30 s (concurrent requests), then stops;
  - the new cookie is delivered by middleware on whatever response the request produced.
- **Logout** (POST, same origin only) revokes **every token in the family**, including one still in its grace window,
  and clears the cookie.
- **A new sign-in** revokes any session the browser already held (`replaced`).
- **Disabling a user** revokes all their sessions at once, and a disabled user's session is refused even before that.

**Cross-site request protection** for cookie-authenticated writes, in the backend itself:
- `Origin` must equal `AGENTTRACE_PUBLIC_URL`;
- `Sec-Fetch-Site: cross-site` or `same-site` is refused;
- a missing `Origin` on a write is refused;
- the UI proxy's Host allow-list and cross-site refusals (M1 PR 3) also stay.

**Roles** (`memberships.role`):

| Role | Scopes |
|---|---|
| `viewer` | `read` |
| `operator` | `read`, `operate` |
| `approver` | `read`, `approve` (not a superset of operator, so running and approving can be separated) |
| `admin` | `read`, `operate`, `approve` |

Approval-type actions are recorded as `user:<id>`, with any self-declared name kept only in the reason (per M1 PR 3).

**Deployment administration** (`python -m app.admin`):
- `bootstrap`: one organization and workspace per deployment; a second workspace is refused until S2;
- `invite --email --role`;
- `disable-user`;
- `list`.

**Database:** migration `464cfa1ccdb9`, additive only. Seven new tables (`organizations`, `workspaces`, `users`,
`memberships`, `invitations`, `auth_sessions`, `login_attempts`) with named constraints. Existing data isn't touched;
it stays in workspace `default` (S2 assigns it).

## 3. Changed files

| File | Change |
|---|---|
| `backend/app/auth/oidc.py`, `auth/sessions.py`, `auth/__init__.py` | **new**: relying party, sessions, login attempts |
| `backend/app/api/routes_auth.py` | **new**: login, callback, logout, me |
| `backend/app/admin.py` | **new**: deployment administration CLI |
| `backend/app/v3/auth.py` | `oidc` mode: session principal, roles, cross-site checks; machine keys unchanged except for the two `oidc` restrictions; `attributed_actor` covers users |
| `backend/app/core/config.py` | `oidc` mode settings; `validate_auth_settings`; `oidc_client_secret` (env or file) |
| `backend/app/main.py` | startup guard; auth router; rotated-cookie middleware |
| `backend/app/db/models.py`, `alembic/versions/464cfa1ccdb9_…py` | 7 tables (additive) |
| `backend/pyproject.toml`, `backend/constraints.txt` | `authlib>=1.9`, `httpx2>=2.16` (already pinned); constraints regenerated by `scripts/refresh_constraints.sh` (+5 pins, nothing else changed) |
| `frontend/lib/server/apiProxy.ts` | forwards and returns only the two sign-in cookies |
| Tests | `backend/tests/test_auth_oidc.py` (54), `backend/tests/oidc_fake.py` (fake provider over httpx2), `backend/tests/oidc_fake_server.py` (the same over real HTTP, for the live check), `frontend/tests/unit/apiProxy.test.ts` (+5), `frontend/tests/e2e/auth-oidc.spec.ts` (opt-in live browser test) |

## 4. Live browser check (how to reproduce)

`E2E_OIDC=1`. The steps:
1. A fresh database: migrate, then `python -m app.admin bootstrap --org Acme --workspace acme` and
   `python -m app.admin invite --email alice@example.com --role operator`.
2. `python -m tests.oidc_fake_server 8090` (from `backend/`).
3. The backend with `AGENTTRACE_AUTH_MODE=oidc`, `AGENTTRACE_OIDC_ISSUER=http://127.0.0.1:8090`,
   `AGENTTRACE_OIDC_CLIENT_ID=agenttrace-test`, `AGENTTRACE_OIDC_CLIENT_SECRET_FILE=…` (the fake provider's secret),
   `AGENTTRACE_PUBLIC_URL=http://localhost:3002` and `AGENTTRACE_OIDC_ALLOW_INSECURE_LOCALHOST=true`.
4. The UI with `AGENTTRACE_API_URL` pointing at that backend.
5. `E2E_OIDC=1 PLAYWRIGHT_BASE_URL=http://localhost:3002 npx playwright test tests/e2e/auth-oidc.spec.ts`.

## 5. Validation (actual results, 2026-11-19, macOS arm64, Python 3.12.12)

| Check | Result |
|---|---|
| Backend `pytest -m "not ollama"` (with a fresh venv for this branch, which reproduced `main`'s constraints exactly before Authlib was added) | **469 passed, 6 deselected, 0 failed** (415 before + 54 in `test_auth_oidc.py`) |
| ruff / mypy | clean (mypy: 125 files) |
| Vitest / typecheck / lint / build | **46 passed** (41 + 5 cookie tests) / pass / pass / pass |
| **Live browser check** (Chromium → Next.js proxy → uvicorn in `oidc` mode → the fake provider over HTTP; disposable database) | `auth-oidc.spec.ts` and `proxy-credentials.spec.ts`: **2 passed**. Unauthenticated: 401. The session cookie is HttpOnly, Secure, SameSite=Lax and Path=/, and unreadable from `document.cookie`. The login cookie is consumed. Signed-in API access works, a cross-site write gets 403, and logout leaves 1 session, 1 revoked |
| Local mode through the changed proxy (`run_backend.sh` + `next start`, disposable copy of the dev database) | `proxy-credentials`, `integrity`, `v3`: **11 passed, 1 skipped** (unchanged from `main`); a queued execution completed |
| Migration on a disposable copy of the dev database (brought to `d3e8b52f7a10` first) | upgrade to `464cfa1ccdb9` adds exactly the 7 tables; a hash of traces, spans, jobs, findings, tool calls, audit events, keys and active configs is **identical** before, after the upgrade and after the downgrade; `alembic check` is clean; downgrade, then re-upgrade, OK. The copy was dropped and the dev database stayed at `a48957aba872` |
| Constraints | `scripts/refresh_constraints.sh`: +5 pins (Authlib 1.9.9, cffi 2.1.1, cryptography 50.0.2, joserfc 1.8.0, pycparser 3.12); nothing else changed |

**What the 54 backend tests cover:**
- **Sign-in:** PKCE, state and nonce in the redirect; the cookie attributes; only hashes stored; a new token per
  sign-in.
- **Rejected ID tokens, never leaving a session:**
  - a wrong issuer, audience or nonce, and a missing nonce;
  - several audiences without `azp`;
  - expired, or missing `iat` or `sub`;
  - `alg=none`, or another signing key.
- **Rejected callbacks and provider failures:**
  - a state mismatch, then a replay;
  - a callback without the browser binding (login CSRF);
  - an expired attempt;
  - a provider error, or a missing code;
  - a token-endpoint error, no `id_token`, or a PKCE failure;
  - a discovery issuer mismatch.
- **Access:** no invitation means no access; invitations need a verified email and are used once.
- **Sessions:** absolute expiry, idle timeout and revocation; disabling a user; rotation (new cookie, absolute expiry
  kept, 30 s grace for the old token); logout revokes the chain **in both directions** (a bug found by these tests and
  fixed); logout is refused cross-site.
- **API access:**
  - same-origin enforcement on writes (no, foreign or http Origin; cross-site or same-site fetch metadata);
  - a role matrix for every role and scope;
  - sessions can't ingest;
  - approvals are attributed to `user:<id>`;
  - unauthenticated and bogus cookies get 401.
- **Machine keys:** they keep working, can't approve in `oidc` mode, and the `web-proxy` key is refused.
- **Safe redirects, the startup guard (7 configurations), the admin CLI, and `local`/`token` modes unchanged.**

**Bugs found and fixed during development:**
- **Logout left an older rotated token alive.** Revocation only followed the rotation chain *forward*, so a token
  rotated *from* (still in its grace window) survived logout. The chain is now revoked in both directions, with a
  regression test.
- **Authlib's HTTP client is `httpx2`.** Authlib 1.9's httpx integration runs on `httpx2` (a separate, already-pinned
  package); the plain-`httpx` fallback is deprecated. This module uses `httpx2` directly for discovery and JWKS too,
  and declares it as a direct dependency.

## 5a. Pre-push security review (second commit)

| # | Finding | Fix | Regression test |
|---|---|---|---|
| 1 | Two concurrent requests could both rotate a session: two live successor tokens, one unlinked, which logout's chain walk could miss | rotation re-reads the session under a row lock and rotates once; `family_id` on every token; logout and disable revoke by family | real two-thread race (one live token afterwards); logout from a middle token revokes all three tokens of a twice-rotated family |
| 2 | Signing in again in a browser that held a session left the previous session alive | the previous session is revoked on sign-in (`replaced`) | a second account signs in in the same browser; the first token gets 401 |
| 3 | `AGENTTRACE_OIDC_ALLOW_INSECURE_LOCALHOST` could be set on a non-local deployment | refused unless the issuer and public URL are both localhost | 3 configurations refused |
| 4 | A full-scope key with a name other than `web-proxy`, configured on the UI proxy, would have authenticated anonymous browser requests | the proxy marks forwarded requests; in `oidc` mode the backend refuses any API key on a marked request | backend: a renamed key gets 403 when proxied and works directly; token mode is unaffected. Vitest: the marker is always set and a browser can't change or remove it |
| — | ID tokens with a future `nbf` | already rejected by joserfc | new parametrized case |

**Reviewed and unchanged:**
- issuer, audience, `azp`, signature, nonce, state, PKCE S256, expiry and redirect validation;
- users can't ingest, and keys can't approve in `oidc` mode;
- the proxy returns only the sign-in cookies; responses never carry tokens; logs carry user ids only;
- the migration is additive, with identical data hashes.

**Noted:** `POST /api/autopilot/jobs/{id}/reject` maps to the `operate` scope (as before), so an operator or an
`operate` key can reject a recommendation. It's not a promotion, and nothing changes for it here.

## 6. Remaining limitations (by design for S1.1, or for later PRs)

- **No sign-in UI yet** (S1.3). People start sign-in at `/api/auth/login`; UI pages show the API's 401 until then.
- **API keys aren't bound to sources yet** (S1.2): the AD-16 cross-client blocker remains until then.
- **Authenticated deployment profile:** no TLS profile, quotas or demo-agent switch yet (S1.4). `oidc` mode refuses
  non-https URLs except for explicit localhost testing.
- **Single workspace per deployment.** No row-level tenant isolation (S2). Existing data stays in workspace
  `default`.
- **Session store:** sessions live in PostgreSQL. There's no cross-instance cache, so each authenticated request
  reads one session row, with a `last_seen_at` write at most once a minute.
- **Provider logout:** signing out of AgentTrace doesn't sign the user out of their identity provider (no RP-initiated
  logout); the provider's own session can start a new AgentTrace session.
- **Identity linking:** a user is identified by `(issuer, subject)`. Changing providers creates new identities, and
  an admin re-invites.
