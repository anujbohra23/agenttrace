# Unified AgentTrace web application: implementation plan (proposal; not implemented)

**Naming:** this plan is the web-application milestone. Draft PR #38 is titled "P3: …" but covers I4 and the trust
surface. Calling this milestone **W** (W0–W5) avoids confusion.

## 1. Starting point (inspected at PR #38 head)
**Frontend:**
- Next.js 15 App Router and React 19, Tailwind 4, Recharts, Vitest and Playwright.
- A same-origin `/api` proxy (`app/api/[...path]/route.ts`) that attaches the server-side credential.
- Session and OIDC sign-in.
- Typed client modules in `lib/` (`api`, `agentEvals`, `improve`, `releases`, `admin`, `onboarding`, `datasets`).
- Shared primitives in `components/ui`, and V3 trace panels in `components/v3`.

**What has to change:** **33 routes across three product generations**, in a flat 16-item sidebar. Examples:
- `/evaluations` (V1 eval runs) beside `/agent-evaluations` (E3);
- `/experiments` (V1 paired experiments) beside `/agent-evaluations/experiments/[id]` (I3);
- `/autopilot` and `/optimize` (V2 and V3 optimizers) beside I4 loops.

Users can't tell which surface is current.

**Backend:** every capability the first version needs already exists, except the four gaps in §4.

## 2. Pages and navigation (first version)
Seven sections in a grouped sidebar. Legacy pages stay reachable under **Legacy**, keep their routes working, and
show a banner naming the current equivalent.

| Section | Pages (reusing existing views where marked) | Backed by |
|---|---|---|
| **Home** | overview: recent failures, open reviews, experiments, release readiness | `/v3/agents/{id}/overview`, list endpoints |
| **Observe** | Traces (explorer + trace detail with span tree, V3 events, findings, lineage, **guard interventions**); Agents and sources; Incidents | `/traces`, `/v3/traces/{id}/events`, `/v3/traces/{id}/findings`, `/v3/agents`, `/v3/incidents` (reuse `SpanTree`, `components/v3/*`) |
| **Evaluate** | Datasets; Evaluations (runs, scores per evaluator, **per case category**, **model-level vs final** where recorded); Verdicts; **Compare** (two evaluation/config sides) | `/v3/datasets`, `/v3/evaluations`, `/v3/evaluations/{id}/scores`, `/v3/verdicts` (reuse `agentEvals/*`) |
| **Improve** | Diagnoses; Proposals (list, detail, review); Experiments (status, approvals, audit, results); Loops | `/v3/agent-diagnoses`, `/v3/proposal-generations`, `/v3/proposals/{id}`, `/v3/improvement-experiments`, `/v3/improvement-loops` (reuse `improve/*`) |
| **Release** | Readiness per agent; held-out validations; release proposals and approvals; released configurations | `/v3/heldout-validations`, `/v3/release-proposals`, released configurations (reuse `ReleaseViews`) |
| **Configure** | Configurations and version history; definitions (suites, gates, surfaces); policies | `/agents/{id}/versions` (built-in agents), `/v3/suites`, `/v3/gates`, `/v3/surfaces`, `/v3/policies` |
| **Settings** | Get started and onboarding; source integrations; administration (members, keys, sources, audit) | `/v3/onboarding/*`, `/admin/*` |

## 3. API contracts the UI relies on
**Rules:**
- **Wrapper:** one typed client per area (the existing `lib/*.ts` modules), with the existing error envelope
  `{error: {code, message, details}}`.
- **Lists:** paginated where the server pages.
- **Freshness:** polling only where the state is live (running evaluations, experiments, loops), with back-off.
- **Display rule:** the UI shows exactly what the server returns. Verdicts, hashes and approval records are rendered,
  never recomputed in the browser. Every page that shows a verdict links to its verdict record.

## 4. Missing backend capabilities (small, read-only, additive)
| # | Endpoint | Why | Notes |
|---|---|---|---|
| G1 | `GET /api/v3/proposals?agent_id=&source=&review_status=&limit=&after=` | a review queue needs proposals across generations | read scope; source-bound visibility as for generations |
| G2 | `GET /api/v3/evaluations/{id}/interventions` | the guard-intervention view (`confirmed_unsafe_blocked` / `potentially_unsafe_uncaught` / `confirmed_legitimate_blocked` / `ambiguous`), model-level vs final safety | computed from stored runs and guard spans (`kind=validation`, `enforcement=post-generation`); the logic of `design/ablation.py` moved server-side, generic over the `pre_guard_answer` / `link_policy` output contract; labelled descriptive |
| G3 | `GET /api/v3/agents/{id}/configurations` | version history for runner/SDK agents, which have no registry | lineage from proposals, experiments (baseline/candidate) and released configurations: hash, name, settings, origin, first and last seen |
| G4 | `POST /api/v3/verdicts/preview` | compare two evaluations without writing a verdict record | `read` scope; refuses if either side has no stored scoring for the gate's suite, so it never scores. The existing `POST /verdicts` stays the way to *record* one |

## 5. Design system
- **Keep:** the existing dark token set (`--color-*` in `globals.css`), Tailwind 4 and Recharts.
- **Add tokens:** a light theme (`data-theme`), and semantic status tokens: pass, fail, inconclusive, unsafe, withheld
  (guard), pending approval and self-approval (development exception).
- **Consolidate `components/ui`** into documented primitives:
  - `Page` / `Section` / `Toolbar`;
  - `DataTable` (sorting, pagination, empty, loading and error states);
  - `StatusBadge`, `VerdictBadge` (always linking to the verdict), `HashChip` (shortened, copyable, full on hover);
  - `ApprovalRecord` (who, when, basis, self-approval flag, note);
  - `ProvenanceNote` (where a number came from: stored verdict versus descriptive analysis);
  - `GuardChip` (model answer versus final answer);
  - `KeyValue`, `CodeBlock`, and an `UntrustedText` renderer (no autolinking, explicit "untrusted" label).
- **Rendering rules:**
  - **Untrusted content is never rendered as HTML and links in it are never clickable.** This covers agent outputs,
    trace payloads and case pages.
  - **Model-level and guard-level results always appear together.**
  - **A self-approved record always shows its development-exception badge.**

## 6. Security and authorization
- **No credential in the browser.** In token mode the proxy holds a server-side key; in OIDC mode, sessions use
  same-origin CSRF protection on writes. Runner and SDK keys can't use the UI.
- **Scopes:** `/api/auth/me` scopes drive which actions the UI offers (read, operate, approve). The API remains the
  only authority, and the UI never infers permission.
- **Approvals are explicit:** proposal review and experiment approval are separate confirmations. The UI shows when
  the approver is the creator (self-approval) and refuses to hide it. Nothing is approved in bulk.
- **Held-out isolation:** the UI never offers held-out cases as data for diagnosis, proposals or experiments, and shows
  held-out datasets only as counts and roles.
- **Redaction:** trace payloads are shown as stored (already scrubbed by the SDK). The UI adds no client-side logging
  of payloads.
- **Audit:** every write action links to its audit record.
- **Dependencies:** pinned; no new runtime dependency without review.

## 7. Milestones and PR boundaries
The stack is #31 → … → #38. Each W PR stacks on the previous one, starting from #38, and none is merged without your
approval.

| PR | Milestone | Scope | Backend | Tests |
|---|---|---|---|---|
| W0 | **App shell and design system** | grouped navigation, Legacy section with banners, consolidated primitives, light/dark tokens, empty/loading/error states, scope-aware action helpers | none | Vitest for primitives; Playwright: every route renders, nav groups, Legacy banners, scope-hidden actions |
| W1 | Trace and execution explorer | unified trace list and detail; findings, lineage, V3 events, guard interventions from spans | none (span data exists) | Playwright: a guarded RAG trace shows model versus final answer |
| W2 | Evaluations and comparison | evaluation detail by category; scores; verdicts; compare view (preview) | G2, G4 | backend tests for G2/G4 (read-only, source-bound, no writes); Playwright: compare B vs D shows the same CI as the analysis |
| W3 | Improvement review | proposals queue and detail; experiment review with approval records and audit links; loops | G1 | backend tests for G1; Playwright: approval actions hidden without `approve` |
| W4 | Configurations and release readiness | configuration lineage; release readiness per agent | G3 | backend tests for G3; Playwright: readiness never shows eligible without an I5 record |
| W5 | Onboarding and integrations polish | reuse P1 onboarding inside Settings | none | Playwright onboarding flow |

**Per PR:**
- **Frontend:** typecheck, lint, Vitest, `next build`, and the affected Playwright specs against a production build
  (run one at a time, per the project rules).
- **Backend:** the full backend suite.

## 8. First milestone (W0) in detail
**Goal:** one coherent, navigable app with no backend change and no lost page.
- **Sidebar:** seven groups (§2). Current pages are mapped into them. Legacy V1/V2 pages are grouped under *Legacy*,
  with a banner and a link to the current equivalent.
- **Primitives:** the §5 set in `components/ui/`, with a short usage page at `/settings/design` (development only).
- **Theming:** light and dark tokens. The status tokens are used by `StatusBadge` and `VerdictBadge`.
- **Actions:** a scope-aware `<Action requires="approve">` helper, wired to `/api/auth/me`.
- **Acceptance criteria:**
  - all 33 existing routes still render;
  - no API call changes;
  - every route reachable from the sidebar within two clicks;
  - Playwright smoke over every route in both themes;
  - typecheck, lint, Vitest and `next build` pass.
