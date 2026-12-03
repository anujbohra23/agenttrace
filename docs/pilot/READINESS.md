# Pilot readiness report (P4 + P5)

Assessed on 2026-12-02 and updated on 2026-12-03 (repository made public) for the owner's review. **This is a launch candidate, not a deployment.**
- **Nothing created:** no accounts, tunnels, DNS records, hosted pages or cloud resources.
- **Nothing published or bought:** nothing was deployed, uploaded, purchased or approved.
- **Spending:** $0.

## 1. Architecture

**Hybrid ([ARCHITECTURE.md](ARCHITECTURE.md), section 1).**
- **Static landing page and docs:** on a free provider subdomain.
- **The application:** the existing, tested dedicated Compose stack (nginx edge, TLS, api, worker, web, migrate,
  PostgreSQL on an internal network), on a machine the owner already has. It runs as its own compose project,
  `agenttrace-pilot`.
- **Reachability:** the edge listens on `127.0.0.1:28443` only, and Tailscale Funnel provides public HTTPS without a
  domain or an open router port.
- **Sign-in:** OIDC (Google recommended), with AgentTrace invitations as the allowlist.

## 2. Services

| Service | Role | Exposure |
|---|---|---|
| edge (nginx 1.28) | TLS, headers, rate and connection limits; re-resolves api and web through Docker DNS | `127.0.0.1:28443` only |
| api (FastAPI) | authentication and authorization, all reads and writes | internal |
| worker | job queue with leases and heartbeat | internal |
| web (Next.js) | UI, same-origin API proxy | internal |
| migrate | additive Alembic migrations before api and worker start | one-shot |
| postgres 16 | the pilot's own volume | internal network, never published |

## 3. Free-tier limits and risks (owner decisions in ARCHITECTURE.md, section 7)

- **Tailscale Funnel (Personal plan):**
  - free, beta;
  - only ports 443, 8443 and 10000;
  - undisclosed bandwidth limits;
  - forwarding headers not documented, so per-address edge limits act as shared limits;
  - **the Personal plan is "only suitable for non-commercial use"**, and a pilot with commercial intent may not
    qualify. Tailnet-only sharing is the same plan, so it doesn't avoid the clause. Launch through Funnel only after
    Tailscale confirms in writing; otherwise use the $0 fallback (each tester runs AgentTrace themselves) or wait
    (ARCHITECTURE.md, section 7);
  - on macOS, Funnel needs Tailscale's open-source `tailscale` + `tailscaled` build.
- **Google OIDC:**
  - free, no billing account needed;
  - basic scopes aren't limited to test users, which is why invitations are the allowlist;
  - `auth_time` needs "session age claims" plus `AGENTTRACE_OIDC_REQUEST_AUTH_TIME=true`. Without it,
    re-authenticated web actions fail closed and the CLI remains available.
- **Static hosting:**
  - GitHub Pages from this repository is free since it became public (2026-12-03) and needs no new account;
  - Cloudflare Pages (free plan, direct upload, a `*.pages.dev` subdomain) is the alternative: check the current plan
    terms before the first upload, and add no payment method.
- **GitHub Actions:**
  - the repository is public, so standard GitHub-hosted runners (`ubuntu-24.04`, the only kind the workflows use) are
    free; larger runners would be billed and none are used;
  - the spending limit stays $0 (unchanged). While the repository was private, the December allowance ran out and
    jobs were refused rather than billed.
- **Rejected options:**
  - Oracle Always Free: needs a card, capacity reportedly reduced, idle instances reclaimed;
  - Cloudflare quick tunnels: a random host name on every start breaks the OIDC redirect;
  - named Cloudflare tunnels: need a domain.
- **Availability:** the pilot is up only while the machine is awake with Docker running and Funnel on. Testers are told.

## 4. Configuration

- **Pilot home:** `~/.agenttrace-pilot` (0700), holding `pilot.env` (no secrets), `secrets/` and `backups/`.
- **`scripts/pilot.sh preflight` refuses:**
  - development project names and foreign databases;
  - secrets in env files and demo agents;
  - `http` URLs, unpinned images and non-loopback binds;
  - turning tester isolation off;
  - missing or expiring origin certificates.
- **Fixed by the overlay:** `AGENTTRACE_MEMBER_ISOLATION=source`.
- **Defaults:** `AGENTTRACE_MODEL_FEATURES=false`, `AGENTTRACE_OIDC_REQUEST_AUTH_TIME=false` (set it to true after
  enabling session age claims).

## 5. Authentication and authorization

**Sign-in and sessions:**
- OIDC sign-in, only for verified emails with a pending invitation.
- Server-side sessions in HttpOnly, Secure cookies.
- CSRF protection by Origin and Fetch-Metadata checks on cookie writes; no CORS origins.
- Rate limits at the edge and per key for ingestion.

**Testers:**
- Role `operator` or `viewer`, limited to their assigned sources.
- Their sessions reach only allowlisted, source-filtered routes ([API_PILOT.md](API_PILOT.md)); any other route
  returns 403 `outside_member_scope`. Other sources' records answer like missing ones.
- Their own sdk and runner keys are bound to their sources, expire within 90 days, need a recent sign-in to create,
  and are audited.

**The operator and audit:**
- Administrators aren't scoped, and the CLI is the administration fallback.
- API keys never approve.
- Every administrative change and refusal is in the append-only audit log.

**Tested by:**
- `backend/tests/test_member_scope_p4c.py`: a two-tester matrix, plus every non-allowlisted route checked as a scoped
  operator and as a scoped approver.
- `frontend/tests/e2e/member-scope-ui.spec.ts`: in a real browser, with no 403 on any page offered to a tester.
- `scripts/pilot_smoke.sh`: against the real stack.

## 6. Database and backups

- **Database:** the pilot has its own volume. It never uses the development database or the P2 benchmark database,
  and no held-out data is copied in.
- **Backups:** `pilot.sh backup` writes owner-only `pg_dump` files with SHA-256 checksums, row counts and metadata.
- **Verifying a backup:** `restore-verify` restores it into a throwaway project and compares exact counts.
- **Replacing the database:** `restore --confirm-replace` takes a safety backup first.
- **Drilled in CI and locally:** restart, worker crash with lease recovery, failed-deploy recovery, and a clean stop
  and start.
- **Owner's step:** off-machine copies.

## 7. Landing page

`site/landing` holds the landing page: hero, problem, solution, how it works, screenshots, integrations, pilot access
and footer.
- **Request flow:** access is requested by email, a mailto link to the operator's address supplied at build time.
- **Screenshots:** the real UI as a scoped tester, from a disposable stack with synthetic data.
- **Content:** no logos, testimonials, statistics or certifications.
- **Technical:** no scripts, no analytics, strict CSP.
- **Publish guard:** `scripts/build_site.py` refuses to publish with unfilled placeholders or missing screenshots.

## 8. Documentation

- **Published pages:** quickstart, onboarding, SDK integration guide, evaluation runner, API routes (generated from
  the allowlist), limitations, terms and privacy, data access and deletion.
- **Operator docs:** ARCHITECTURE, OPERATIONS, LAUNCH_CHECKLIST, SITE and this report.
- **Consistency:** CI runs `build_site.py --check`. Every `/api` route named in a published doc must exist, and the
  route list must match the allowlist.

## 9. Pilot workflows

| Workflow | State |
|---|---|
| 1. Connect an agent | tester creates their own key; V3 SDK, LangGraph handler or HTTP ingest; traces, findings, tool-call status |
| 2. Evaluate | datasets, suites, gates, runner evaluations, server scores and gate verdicts, all for the tester's own source |
| 3. Improvement opportunities | tester reads diagnoses, proposals, experiments and loops for their sources; **model-backed features are off and refused (409), never simulated**; the operator creates proposals and experiments with them |
| 4. Release readiness | tester reads held-out validations, release proposals and released configurations; approval needs a second person; self-approval is refused; nothing is deployed by AgentTrace |

## 10. Local test results (this branch stack)

| Check | Result |
|---|---|
| Backend `pytest -m "not ollama"` | full run: 1335 passed, 19 skipped, 3 failed. The 3 tests pinned the old `/me` `features` object (P4-C adds `model_features`); they were fixed and their files re-run: 110 passed |
| ruff, mypy (159 files), `alembic check` (test DB at head) | pass |
| Frontend typecheck, lint, Vitest | pass (226 tests) |
| OIDC browser suite (`scripts/e2e_oidc.sh`, disposable database) | 26 passed, including member-scope-ui |
| Pilot smoke (`scripts/pilot_smoke.sh`, macOS) | all 11 sections pass |
| Dedicated deployment smoke | pass |
| `build_site.py --check` and a publish build | pass |

All test data was synthetic. No paid model, no Ollama run and no held-out dataset was used.

## 11. CI results (GitHub Actions, on 2026-12-02/03)

| PR | Head | Backend lint and types | Backend tests | Docker images and Compose smoke | Frontend | OIDC browser flows | Agent CI (fixture) |
|---|---|---|---|---|---|---|---|
| #46 | `f03bf66` | pass | pass | pass | pass | pass | not triggered |
| #47 | `d18f288` | pass | pass | pass | pass | pass | not triggered |
| #48 | `4938f3e` | pass | pass | pass | pass | pass | **pass** (maintainer dispatch); fails closed on PR events |
| #49 | `c45f41f` | pass | pass | pass | pass | pass | not triggered |
| #50 | `225d11e` | pass | pass | pass | pass | not triggered (no frontend or auth paths changed) | not triggered |

- **Agent CI on #48:** on pull-request events it fails closed by design ("the 'agenttrace:trusted' label has not been
  applied"; the label path also needs an approval by a maintainer who isn't the author). On 2026-12-03 the maintainer
  used the documented other path, a `workflow_dispatch` on the reviewed head `4938f3e` with base `main` (`648abb8`,
  the same tree as #48's original base `d18f288`): run 47031960921, `trusted=True`, container isolation, 36 of 36
  scorable runs per side, gate verdict **PASS**. The failed pull-request-event check stays on the record. No label was
  applied and no review was given.
- **Problems CI found that local macOS runs didn't** (all fixed on P4-B and merged up the stack, never by rewriting
  history):
  - BSD-first `stat` read wrong file modes on Linux;
  - the exposure check misread Linux Docker's unpublished `8080/tcp`;
  - `pilot up` returned before the edge served the recreated api (502);
  - `restore-verify` connected during PostgreSQL's init-phase restart.

## 12. PRs and commits

| PR | Branch | Head commit |
|---|---|---|
| #46 P4-A architecture and overlay | `feat/p4a-pilot-architecture` | `f03bf66` |
| #47 P4-B backups and drills | `feat/p4b-pilot-reliability` | `d18f288` |
| #48 P4-C scoped members and model switch | `feat/p4c-pilot-access` | `4938f3e` |
| #49 P5-A docs, onboarding, terms | `feat/p5a-pilot-docs` | `c45f41f` |
| #50 P5-B landing page and site | `feat/p5b-pilot-site` | `225d11e` |
| P5-C this report | `feat/p5c-pilot-readiness` | see the PR |

#46 and #47 were merged on 2026-12-03 (merge commits `ecddfc6` and `648abb8`; each tree equals the CI-tested head).
The rest stay stacked in that order until each one's checks pass. Later fixes reached the upper branches as merge
commits, so each PR's diff against its base stays reviewable.

## 13. Limitations

- **Scoped testers can't create** proposals, experiments, held-out validations or release proposals themselves yet.
  Those routes haven't been audited for per-source filtering, so they stay behind deny-by-default.
- **No per-tester deletion during the pilot.** Evidence tables are append-only by trigger. Deletion means access
  removal now, then end-of-pilot (or full-reset) deletion. The terms say so.
- **One machine:** no high availability and no monitoring beyond health checks. Edge rate limits are shared behind
  the tunnel.
- **Redaction is pattern-based**, so testers are asked to send synthetic or non-sensitive data only.
- **Google `auth_time` behaviour** is unverified until the owner tests it; the fallback is the CLI.
- **Model features are off**, so diagnosis and generated proposals aren't part of this pilot unless a local model is
  configured.

## 14. Owner actions (in order; [LAUNCH_CHECKLIST.md](LAUNCH_CHECKLIST.md))

1. Merge the remaining stacked PRs in order once their checks pass on their exact heads.
2. Make the decisions in ARCHITECTURE.md, section 7: tunnel and its terms, identity provider, backup location, site
   host, feedback channel, model features.
3. Create the OAuth client (no billing) and the Tailscale account and Funnel, and optionally the Cloudflare Pages
   project. These are all your accounts; none was created for you.
4. Build pinned images from the merged commit, then run `pilot.sh init`, `preflight` and `up`, and take the first
   backup plus `restore-verify`.
5. Complete PILOT_TERMS.md values (in a file outside the repo), then build and upload the site.
6. Do a test-tester dry run, invite testers, and turn Funnel on only when ready.

## 15. Readiness assessment

**Ready for owner review as a $0 pilot-launch candidate.** The security-critical items hold in code and tests:
- tester isolation, deny by default;
- invitation-only OIDC with no exposed database and loopback-only publishing;
- backups with a tested restore;
- no fabricated results;
- no automatic promotion.

**Not ready to go live until the owner completes section 14.** The blocking items are all owner decisions or owner
accounts, not code.
