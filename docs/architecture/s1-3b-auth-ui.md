# S1.3b: authentication and session UI

Branch `feat/s1-3b-auth-ui` (based on `main` @ `bb1dec9`, with S1.3a merged). It's the first of three stacked
changes: S1.3b, then S1.3c, then S1.4.

> **FastAPI stays the authority.** The UI disables what the API would refuse, and says why. It never grants anything:
> every action is authorized by the backend, and a page that skips the UI check gets the same 403 (tested in a real
> browser).

## What it adds

| Piece | Behaviour |
|---|---|
| `/signin` | One button: a top-level navigation to `/api/auth/login?next=…` (OIDC code + PKCE, all in the backend). It explains every outcome (signed out, expired, no access, disabled, not bootstrapped, re-authentication failed, provider errors) by stable code, never by details. In development modes it says there's no sign-in. |
| Safe return | `next` is reduced to a same-origin relative path (`safeNext`). `//host`, absolute URLs, backslashes, `/api/*` and `/signin` all become `/`. The backend applies its own rule again. |
| `AuthGate` | In oidc mode a signed-out visitor goes to `/signin?next=<page>`, and pages and navigation aren't rendered. Local and token mode are unchanged. |
| Session end | Any API 401 raises one event; in oidc mode the **"Your session has ended"** dialog offers "Sign in again" back to the same page. `/me` is re-checked on window focus, never on a timer: polling would keep an idle session alive forever. |
| Re-authentication | An API `reauth_required` (S1.3a) raises the **"Confirm it's you"** dialog: `/api/auth/login?reauth=1&next=<page>` (`max_age=0`, `prompt=login`). |
| User menu | Name, email and role, plus "Sign out" (POST `/api/auth/logout`, then `/signin?reason=signed_out`). |
| Role-aware actions | `Button scope="operate" \| "approve"` disables the button with the reason ("Requires the operator role (you are viewer)"). Applied to the 27 action buttons that call operate or approve APIs. Development modes defer to the API: the browser can't see the proxy key's scopes. |
| Error messages | `lib/api.ts` gives clear text for 401 (session ended or not signed in) and for 403 (`csrf_rejected`, `reauth_required`, `forbidden`); other errors keep the API's message. |
| Development indication | A badge in the sidebar: "Development mode (local): no sign-in, loopback only" or "(token): API keys, no user sign-in". |
| Security headers | `middleware.ts` gives every page a fresh **nonce CSP**: `script-src 'self' 'nonce-…' 'strict-dynamic'`, `default-src 'self'`, `connect-src 'self'`, `frame-ancestors 'none'`, `object-src 'none'`, `base-uri 'none'`, `form-action 'self'`, and styles `'self' 'unsafe-inline'`. Plus `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy: same-origin`, `COOP same-origin` and `Permissions-Policy`. Pages render per request so each response carries its own nonce. `'unsafe-eval'` is added only for `next dev`. |
| Backend | A browser navigation (`Accept: text/html`) whose sign-in fails gets **303 to `/signin?error=<code>`**. API clients still get the JSON error (unchanged S1.1 contract). |

## Security finding fixed in this change

**The UI proxy refused the OIDC callback whenever the user clicked "Sign in".** The proxy refuses every cross-site
request (M1 PR 3, S1.1). But a provider's redirect back to `/api/auth/callback` is a cross-site navigation:
`Sec-Fetch-Site: cross-site`, unless the user typed the login URL, which is what the S1.1 browser test did.

The fix lets exactly one request type through cross-site: a `GET` top-level navigation (`Sec-Fetch-Mode: navigate`,
destination `document`) to `/api/auth/callback`. That endpoint is protected by single-use state, the nonce and the
browser-bound login cookie. Script fetches, frames, other methods, other auth endpoints and every other API path are
still refused cross-site (unit tested).

## Validation (local, 2026-11-20)

| Check | Result |
|---|---|
| Vitest | **72 passed** (47 before, 24 in `auth.test.tsx`, and 1 proxy test) |
| typecheck, lint, production build | pass. Every page is dynamic, with the middleware active |
| Backend `test_auth_oidc.py` + `test_admin_api.py` | **114 passed**, including the new browser-redirect test |
| **Browser, oidc mode** (production UI → proxy → backend in oidc mode → fake provider over HTTP; disposable database) | `auth-ui.spec.ts` (4) and S1.1's `auth-oidc.spec.ts` (1): **5 passed**, twice in a row. Covered: sign-in returning to `/runs?status=FAILED`; the CSP and headers present with **no CSP violations** on 5 pages; a viewer seeing "Run in sandbox" disabled with the reason, while the same request from the page gets 403; a session revoked elsewhere leading back to sign-in and then the same page; sign-out showing its notice; an uninvited user getting `/signin?error=no_access` |
| **Browser, local mode** (production UI with the new CSP; disposable copy of the dev database) | `proxy-credentials`, `integrity`, `v3`, `workflow`: **15 passed, 1 skipped**. 1 wasn't run: the playground workflow needs Ollama, which wasn't running |

### How to reproduce the oidc browser run

1. Use a fresh database at head. Run `python -m app.admin bootstrap --org Acme --workspace acme`, then invite
   `root@example.com` (admin), `alice@example.com` (operator) and `viewer@example.com` (viewer).
2. Start the fake provider: `python -m tests.oidc_fake_server 8091` (from `backend/`).
   `POST /_test/identity {"email"}` chooses who signs in next.
3. Start the backend with:
   - `AGENTTRACE_AUTH_MODE=oidc`
   - `AGENTTRACE_OIDC_ISSUER=http://127.0.0.1:8091`
   - `AGENTTRACE_OIDC_CLIENT_ID=agenttrace-test`
   - `AGENTTRACE_OIDC_CLIENT_SECRET_FILE=…` (the fake provider's secret)
   - `AGENTTRACE_PUBLIC_URL=http://localhost:3021`
   - `AGENTTRACE_OIDC_ALLOW_INSECURE_LOCALHOST=true`
4. Build the UI (`npm run build`) and start it with `next start -p 3021` and `AGENTTRACE_API_URL` pointing at the
   backend.
5. Run `E2E_OIDC=1 E2E_IDP_URL=http://127.0.0.1:8091 PLAYWRIGHT_BASE_URL=http://localhost:3021 npx playwright test tests/e2e/auth-oidc.spec.ts tests/e2e/auth-ui.spec.ts`.

## Limits

- **Re-authentication loses unsaved form input.** The user repeats the action after signing in again; the dialog
  says so.
- **Pages that poll the API keep an open tab's session active.** This was already true before S1.3b. The idle timeout
  applies once tabs are closed.
- **Styles allow `'unsafe-inline'`.** It's needed by component inline styles and the chart library. It can't run
  script under this policy.
