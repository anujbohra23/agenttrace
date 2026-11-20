# S1.3c: administration dashboard

Branch `feat/s1-3c-admin-ui`, stacked on S1.3b. It's UI only: it reuses the S1.3a API (`/api/admin`, oidc mode,
admins only), and no security rule is re-implemented in Next.js.

## Screens (`/admin?tab=…`; the tab is in the URL, so re-authentication returns to it)

| Tab | What an admin can do | Enforced by the backend (S1.3a) |
|---|---|---|
| Members | List members with their role, state and last sign-in. Change a role (granting admin asks for confirmation); disable (confirmation: their sessions end) or enable. **Their own row offers no changes.** | Fresh authentication for role changes and enabling; no self-change; last active admin; `expected_role` (the UI sends the role it displayed) |
| Invitations | Invite by email with a role and validity; inviting **admin** needs an explicit confirmation checkbox. List every invitation with its state; revoke pending ones. | `confirm_admin` plus fresh authentication for admin invitations; one pending invitation per email; existing members refused |
| API keys | Create (`sdk` / `runner` / `service`): sources (with suggestions from `/admin/sources`), optional agents, and scopes **limited to the type**, with `approve` never offered. Expiry is in days, or "Never expires" with a **required, recorded reason** and a warning. List every key: prefix, type, scopes, **source bindings** (an `UNBOUND` legacy key is flagged), agents, expiry (**`NON-EXPIRING: reason`** flagged; expiring within 14 days highlighted), last use and state. Rotate (grace hours) or revoke (confirmation). | S1.2 validation; fresh authentication for create and rotate; secrets returned only once |
| Audit log | Newest first; filter by action and outcome; **Load more** follows the API's opaque `(at, id)` cursor until it ends | Append-only, secret-free, stable cursor |
| Refused access | Exact counts per actor, reason and 10-minute window; counts above the in-full bound are highlighted | Grow-only counts (S1.3a flood bound) |

**One-time secret.** After create or rotate, a modal shows the secret, a copy button, and a "Done" that stays disabled
until "I have stored this secret" is ticked. The secret lives only in that component's React state. It's never put in
a URL, localStorage, sessionStorage, the console or a later request, and closing the modal discards it. This is
tested: browser storage spies, the DOM after closing, reload, and the listing response.

**Re-authentication.** A `reauth_required` answer shows S1.3b's "Confirm it's you" prompt. After signing in again the
admin returns to the same tab and repeats the action.

**Navigation.** The "Administration" link appears only for admins (`can("admin")`; never in local or token mode).
Others who open `/admin` see "Administrators only", and the API answers 403 regardless.

## Validation (local, 2026-11-20)

| Check | Result |
|---|---|
| Vitest | **80 passed** (8 new in `admin.test.tsx`: secret never in storage, DOM or console after closing; form validation and scope ceilings; flags for non-expiring and unbound keys; no self-change and `expected_role` sent; cursor paging) |
| typecheck, lint, production build | pass |
| **Browser, oidc mode** (production UI, backend in oidc mode, fake provider, disposable database) | `admin-ui.spec.ts` (5), plus `auth-ui` (4) and `auth-oidc` (1): **10 passed**, twice in a row on the same stack. Covered: an admin invites, the invitee signs in, a role change applies on the invitee's next request; key created with the secret shown once (not in the page, storage, the reload or the listing), ingest with it gives 202, rotation (both secrets work during the grace period), revocation then 401; a stale sign-in getting the prompt and the action working afterwards; a viewer seeing no admin UI while the API returns 403; denials and audit visible; a disabled user's open tab ending its session |

**Note for SDK users (found by the browser test).** Machine clients must call the **API's own origin**. The UI proxy
never forwards a browser's `Authorization` header, so a key sent through it arrives as a cookie-only request, which
can't ingest. S1.4's TLS edge routes `/api/` straight to the API, so in a deployment the SDK and the browser share the
public origin.
