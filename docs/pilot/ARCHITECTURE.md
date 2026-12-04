# AgentTrace invite-only pilot: $0 architecture (P4)

Status: **proposed, not deployed.** Nothing in this document has been created at any provider. The owner decides
and performs every account, tunnel and DNS step (section 7).

Goal: about 5–10 invited developers try AgentTrace and give feedback. It is not a production service: no 24/7
availability, no high availability, no scale target. Constraints: **$0 of new infrastructure spending**, no payment
method anywhere, no purchased domain, and no weakening of authentication, authorization or data isolation.

## 1. Decision

**Option C, hybrid:**

| Part | Where | Why |
|---|---|---|
| Landing page and developer docs | free static hosting on a provider subdomain (GitHub Pages from this public repository, or Cloudflare Pages `*.pages.dev`) | always available, even when the app machine sleeps; no server; no secrets |
| The application (UI, API, worker, PostgreSQL) | the existing, tested dedicated Compose stack (S1.4) on **a machine the owner already has**, under its own compose project `agenttrace-pilot` | no new compute cost; exactly the tested architecture; data stays on hardware the owner controls |
| Public HTTPS reachability | **Tailscale Funnel** from that machine (public `https://<machine>.<tailnet>.ts.net`), forwarding to the edge on `127.0.0.1` only | no domain needed, no inbound port opened on the router or firewall, publicly trusted TLS certificate managed by Tailscale, stable host name (required by the OIDC redirect URI) |
| Sign-in | an OIDC provider with a free tier (recommended: Google, issuer `https://accounts.google.com`) **plus AgentTrace's own invitations** as the allowlist | existing OIDC code unchanged; the allowlist is enforced by AgentTrace, never delegated to the provider |
| Isolation between testers | **source-scoped members** (P4-C): each tester sees only the sources an administrator assigned them | one workspace, one database, one stack, without testers seeing each other's traces |

The application is reachable only while the machine is awake, Docker is running and Funnel is on. That is
acceptable for this pilot and is stated to testers (docs/pilot/PILOT_TERMS.md).

## 2. Options considered

### A. Free-tier cloud compute (rejected for now)

| Provider | Finding (sources in section 8) | Verdict |
|---|---|---|
| Oracle Cloud Always Free (Ampere A1) | Sign-up requires a credit or debit card for identity verification (temporary hold). Always Free A1 capacity was reportedly reduced in mid-2026 (reports say 2 OCPU / 12 GB total; older docs say 4 OCPU / 24 GB). Oracle documents that idle Always Free instances (95th-percentile CPU < 20% over 7 days) may be reclaimed. "Out of capacity" errors for A1 are widely reported. | **Rejected:** a payment card is a hard "no" in the constraints, and an idle-reclaimed pilot host could silently lose the database unless backups are perfect. Revisit only with explicit owner approval. |
| Other "free" PaaS compute | Typically sleeps on inactivity, has no persistent disk on the free tier, or needs a card; a background worker with leases and a persistent PostgreSQL rarely fits. | Not pursued: diverges from the tested Compose design. |

### B. Local machine with a secure tunnel (the app part of the decision)

| Tunnel | Finding | Verdict |
|---|---|---|
| **Tailscale Funnel** | Free Personal plan; Funnel is "available for all plans" (beta). Public ports 443, 8443 or 10000 only; TLS only; non-configurable bandwidth limits (no number published); certificate provisioned automatically for `<machine>.<tailnet>.ts.net`; needs MagicDNS, HTTPS certificates and the `funnel` node attribute (the CLI offers to enable them). **The Personal plan is described as suitable only for non-commercial use.** | **Recommended**, subject to the owner's decision on the non-commercial clause (section 7, decision 1). |
| Tailscale without Funnel (tailnet-only) | Testers join the owner's tailnet; nothing is on the public internet. Personal plan: up to 6 users (owner + 5). | Fallback if Funnel is not acceptable: more private, but ≤ 5 testers, each installing Tailscale. Same non-commercial clause. |
| Cloudflare Quick Tunnel (`trycloudflare.com`) | No account needed, but a **new random host name on every start**, no uptime guarantee, "testing and development" only, 200 in-flight requests. | **Rejected:** the OIDC redirect URI must be a fixed host name. |
| Cloudflare named tunnel | Stable name, but the hostname must be in a domain on Cloudflare. | **Rejected for now:** needs a domain (no purchase). Becomes the natural choice once `agenttrace.ai` is on Cloudflare. |
| Port forwarding on the router | Opens an inbound port to a home network; needs a domain or dynamic DNS and a certificate. | **Rejected:** unsafe inbound exposure. |

### C. Static hosting for landing page and docs

| Host | Finding | Verdict |
|---|---|---|
| GitHub Pages | Free plan: public repositories. This repository became public on 2026-12-03, so Pages can publish from it with the owner's existing account. | **Recommended** since the repository is public: no new account. Publish only the built `site/dist`, through a Pages workflow the owner reviews; enabling Pages is a repository setting the owner changes. |
| Cloudflare Pages | Free plan: 500 builds/month, unlimited bandwidth and requests, 20,000 files per site; direct upload of a built folder is possible. Needs a free Cloudflare account. | Alternative (was recommended while the repository was private). |

## 3. The application stack on the pilot machine

```
tester's browser / SDK / runner
   │  https://<machine>.<tailnet>.ts.net   (public TLS: Tailscale's certificate)
   ▼
Tailscale Funnel (tailscaled on the pilot machine)
   │  https+insecure://localhost:28443      (loopback only; origin certificate, self-signed)
   ▼
edge (nginx)  — published on 127.0.0.1:28443 only; HSTS, CSP, body limit, request rates
   ├── /api/*  → api     (FastAPI, auth mode oidc, profile "dedicated", member isolation "source")
   └── /*      → web     (Next.js; holds no API credential)
internal network, no published port:  api · worker · migrate · postgres (persistent volume agenttrace-pilot_*)
```

- **Unchanged from the dedicated deployment** (`deploy/dedicated/docker-compose.yml`):
  - the startup guards;
  - OIDC sessions (Secure, HttpOnly, `__Host-` cookies), CSRF origin checks and fresh re-authentication for admin
    actions;
  - source-bound keys with scopes and expiry;
  - ingestion quotas per key;
  - non-root, read-only, capability-dropped containers;
  - secrets from files;
  - an internal backend network.
- **Added by the pilot overlay** (`deploy/pilot/docker-compose.pilot.yml`):
  - **Exposure:** the edge is published on loopback only, and the plain-HTTP port is not published at all.
  - **Shared rate limits:** limits are set for one shared client address. Behind the tunnel every tester appears as
    the same address, and Funnel's forwarding headers are not documented, so the edge deliberately trusts no
    forwarded address.
  - **Logs and memory:** log rotation, and memory limits for a 16 GB machine.
- **Added by P4-C:**
  - **Source isolation:** `AGENTTRACE_MEMBER_ISOLATION=source`. Every non-admin member must have sources assigned,
    and every request from such a member is limited to those sources (section 5).
  - **Model switch:** `AGENTTRACE_MODEL_FEATURES=false` by default. Diagnosis and proposal generation say they are
    disabled; nothing fakes a model result.

### Isolation from development and benchmark data

- **Own compose project.** The pilot is compose project `agenttrace-pilot`, with its own volumes:
  `agenttrace-pilot_agenttrace_pgdata`. The development PostgreSQL (`agenttrace-postgres`, volume
  `agenttrace_agenttrace_pgdata`) and the P2 bench are different volumes that the pilot never mounts.
- **Own database.** The database URL can only point at the pilot's own internal `postgres` service; the preflight
  checks this.
- **Fresh data only.** The pilot database starts empty. Nothing is copied into it, including held-out datasets,
  benchmark records and development traces.
- **Own secrets.** Pilot secrets live in `~/.agenttrace-pilot/secrets` (0700), outside the repository, and are
  separate from `.secrets/` (development) and any smoke-test secrets.

## 4. Sign-in and invite-only access

Access requires both checks:
1. **A verified identity** at the OIDC provider. The provider must send `email` and `email_verified`.
2. **An AgentTrace invitation** for that verified email: single use, expiring, revocable, and audited when accepted.
   An identity without an invitation or membership gets "no access to this workspace" (403). This is the allowlist,
   and it is enforced by AgentTrace itself.

**Google, specifically:**
- **Not an allowlist on its own.** With only the basic `openid email profile` scopes, Google does *not* restrict
  sign-in to the OAuth app's test users. Any Google account can authenticate, so the AgentTrace invitation is the
  gate.
- **Free.** Creating the OAuth client needs a Google Cloud project, but no billing account.
- **Re-authentication is a known risk** (to verify in staging). AgentTrace requires `auth_time` for actions that need
  a recent sign-in: creating keys, inviting admins and changing roles. Google documents `auth_time` as an opt-in
  "session age" claim requested through the OIDC `claims` parameter. Set `AGENTTRACE_OIDC_REQUEST_AUTH_TIME=true`
  (P4-C) and enable session age claims in the Google Auth Platform. If `auth_time` still doesn't arrive, those
  actions **fail closed**: they're refused, never allowed. The administrator then uses the CLI instead
  (`./scripts/pilot.sh admin …`, docs/pilot/OPERATIONS.md).

**Roles:**
- **Administrators** (the owner): workspace-wide. They invite, assign sources, revoke and read the audit log.
- **Pilot developers:** `operator` role, **source-scoped**. They read and operate only within their assigned
  sources, and they create, rotate and revoke SDK and runner keys only for those sources.
- **Approvals:** no pilot developer gets `approver`. Release approval stays with the owner under the existing rules,
  and a self-approval is always labelled a development exception.

## 5. Isolation between testers (P4-C)

Every evaluation, dataset, diagnosis, proposal, experiment, validation and release record carries a `source`; traces
carry their owning source.

**For a source-scoped member:**
- **Allowlist (deny by default).** Only an explicit allowlist of API routes is served, and each route filters by the
  member's sources. Any other route is refused with 403 `outside_member_scope`.
  - **Covered:** traces, evaluations, datasets, scores, verdicts, comparisons, diagnoses, proposals, experiments,
    configuration history, release readiness reads and own-source keys.
  - **Not covered** (refused): administration, legacy V1/V2 features, policies and incidents, executions and demo
    agents.
- **Other testers' records** are answered exactly like records that don't exist (404 or empty lists). Counts and
  totals include only visible records.
- **Keys** a member creates are bound to a subset of the member's own sources. Sources are assigned by an
  administrator only, so a member can never claim another tester's source name.
- **Writes a scoped member may make:** datasets and their versions, scoring suites, gates and their versions, scores and
  verdicts, diagnosis requests (only when model features are on), and their own SDK and runner keys. Each write names a
  source and is refused (403 `source_not_assigned`) outside the member's sources.
- **Not yet available to scoped members (this version):** creating surfaces, human-authored or generated proposals,
  improvement experiments and loops, held-out validations and release proposals, and reviewing anything. These routes
  have not been audited for per-source filtering, so they stay behind the deny-by-default rule. Testers can *read*
  those records for their own sources; an administrator can perform the steps for them. Release reviews need a
  second person anyway, and testers never approve their own changes.
- **Tests:** `backend/tests/test_member_scope_p4c.py` checks two testers against each other on every allowed list
  and detail route, and requests every other API route as a scoped operator and a scoped approver, expecting a refusal
  before the route runs. `scripts/pilot_smoke.sh` repeats the essential checks against the real pilot stack.
- **Administration:** `admin invite --sources a,b`, `admin set-sources --email … --sources a,b` (CLI), or the
  Administration page (needs a recent sign-in). Changes take effect on the member's next request and are audited
  (`member.sources_changed`, `member_key.*`).

## 6. Reliability for a pilot (P4-B)

- **Restarts:** restart policies, health checks and readiness. The worker leases jobs and recovers interrupted ones.
- **Persistence:** the PostgreSQL volume persists, and `stop` never removes volumes.
- **Backups:** `./scripts/pilot.sh backup` writes a consistent `pg_dump` (custom format), owner-only, with a SHA-256
  checksum, into the pilot home. `restore` loads a backup into a **new** project and verifies it before anything is
  switched.
- **Drills:** `scripts/pilot_smoke.sh` runs the whole pilot stack disposably with a test identity provider. It
  covers API and worker restarts, an interrupted job, backup and restore, and a failed-deployment recovery.
- **Not covered:** high availability, off-machine replication and monitoring beyond health checks. Backups are
  copied off the machine by the owner (section 7, decision 4).

## 7. Decisions and actions for the owner (nothing here has been done)

1. **Tunnel:** accept Tailscale Funnel under the Personal plan's non-commercial-use statement for an unpaid,
   invite-only product pilot, **or** choose tailnet-only (≤ 5 testers), **or** wait for a domain on Cloudflare (named
   tunnel). This is a terms-of-use judgement for you, not a technical one. **If Tailscale doesn't confirm, run the
   first test tester-hosted** (the tester runs AgentTrace on their own machine): no $0 tunnel has been verified to
   carry both the browser sign-in and the SDK/runner API traffic (table below).
   - **What Tailscale's pages say (checked 2026-12-03):** "Tailscale Funnel is available for all plans", but the
     Personal plan "is only suitable for non-commercial use of Tailscale". The pricing FAQ doesn't define commercial
     use or mention pilots with outside users. Tailnet-only sharing is the same Personal plan, so it does **not** avoid
     the clause.
   - **Recommendation:** if AgentTrace is, or may become, a commercial product, treat the pilot as commercial use. Ask
     Tailscale support in writing (free) whether an unpaid, invite-only pilot on the Personal plan is permitted, and
     launch through Funnel only with a "yes". Don't upgrade or add a payment method to get around it.
   - **$0 fallback without Tailscale:** testers run AgentTrace themselves (the dedicated or Compose stack on their own
     machine, with their own data). There is no shared server, so isolation between testers is physical. The cost is
     a heavier setup for each tester, and you see their results only when they share them. Cloudflare quick tunnels
     stay rejected: their host name changes on every start, which breaks the OIDC redirect URI.
   - **If the pilot machine is a Mac:** Tailscale's macOS variant table lists Funnel only for the open-source
     `tailscale` + `tailscaled` CLI build, not the App Store or Standalone apps; the Funnel page contradicts itself on
     this. Check with `tailscale funnel status` on the variant you install, before inviting anyone.
   - **Other $0 public-access services (terms and limits checked 2026-12-03; none set up):**

     | Service | Terms for this use | Limits that matter | Verdict |
     |---|---|---|---|
     | zrok free (NetFoundry) | Self-service agreement (Nov 2021): no non-commercial clause; bars reselling and making the service available to anyone other than your end users; "as-is", no SLA, may be discontinued | 5 GB a day (rolling 24 h; shares are disabled when exceeded); 2,000 requests per 5 min per IP, 7,500 per share; reserved shares give a stable name. Free accounts get an anti-phishing interstitial that, by default, is served to **every User-Agent**; no documented header skips it (only `OPTIONS` requests and accounts granted a skip, e.g. by adding a card). Where TLS terminates is not documented: assume NetFoundry's frontend sees plaintext | **Not verified for $0**: the SDK and runner would likely receive the HTML interstitial instead of the API. Use only if a dry run proves sign-in, SDK ingest and the runner all work without a card |
     | ngrok free | Terms (2026-03-02): no ban on commercial use of the service | 1 GB out and 20,000 HTTP requests a month; interstitial for browsers; one stable dev domain | Not suitable: the UI polls every few seconds, so one tester could use the monthly request quota in about a day |
     | Cloudflare Tunnel | Quick tunnels "are for testing and development"; named tunnels need "a domain on Cloudflare" | quick tunnels: random host name per start, 200 in-flight requests | Rejected: quick tunnels break the OIDC redirect and are for testing; a named tunnel needs a domain you already own |
     | Tailscale Funnel | Personal plan "only suitable for non-commercial use"; no free business plan (custom-domain tailnets get a 14-day trial) | ports 443, 8443, 10000; TLS terminates on your machine | Preferred technically (TLS terminates on your machine; relays can't decrypt; stable `*.ts.net` name; Funnel is in beta and has non-configurable bandwidth limits), **only** with Tailscale's written confirmation |

   - **Client addresses:** without the PROXY protocol (documented only for Funnel's TCP forwarding), the edge sees
     connections from the local Tailscale client, not the visitor's address. That is why edge rate limits are sized
     as shared limits (section 3).
2. **Identity provider:** Google (free, no billing; auth_time behaviour to be verified) or another OIDC provider
   you already use.
3. **Static hosting:** GitHub Pages from this (now public) repository, publishing only the built site; or Cloudflare
   Pages direct upload (free account).
4. **Backups off the machine:** where encrypted copies go (an external disk you own, or storage you already pay for).
   No new paid storage is assumed.
5. **Model features:** keep them off (default), or enable them with Ollama on the same machine. This is $0, but
   heavy: one job at a time, and not while Playwright or builds run.
6. **Pilot contact address:** the email shown on the landing page and in the terms, for access and deletion requests.
7. **Go / no-go** after the staging checklist in docs/pilot/LAUNCH_CHECKLIST.md.

## 8. Sources (checked 2026-12-02, Tailscale re-checked 2026-12-03; free tiers change, so re-check before acting)

- Tailscale (2026-12-03): https://tailscale.com/docs/features/tailscale-funnel (last validated 2026-01-20; beta, all
  plans, ports 443/8443/10000, non-configurable bandwidth limits, macOS variants);
  https://tailscale.com/docs/concepts/macos-variants (2026-01-05; Funnel row);
  https://tailscale.com/docs/reference/tailscale-cli/funnel (2026-01-26; `https+insecure://localhost:<port>`,
  `--proxy-protocol` for TCP forwarding); https://tailscale.com/pricing?plan=personal (FAQ: non-commercial use).

- Tailscale Funnel: https://tailscale.com/kb/1223/funnel. Ports 443/8443/10000, TLS only, beta, bandwidth limits,
  "available for all plans", requirements (MagicDNS, HTTPS certificates, `funnel` node attribute).
- Tailscale Funnel CLI: https://tailscale.com/kb/1311/tailscale-funnel. `tailscale funnel --bg --https=443 <target>`,
  `https+insecure://`, `off` and `reset`.
- Tailscale plans: https://tailscale.com/pricing and https://tailscale.com/blog/pricing-v4. The Personal plan is free
  with up to 6 users and is described as for non-commercial use.
- Oracle Always Free: https://docs.oracle.com/iaas/Content/FreeTier/resourceref.htm (idle reclamation, resources);
  https://www.oracle.com/cloud/free/faq/ (card verification hold). The 2026 reduction in A1 capacity comes from press
  reports (for example, InfoQ, July 2026); confirm on your own account.
- Cloudflare Quick Tunnels: https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/trycloudflare/
- zrok (2026-12-03): https://zrok.io/pricing/ (free tier, interstitial, reserved shares);
  https://netfoundry.io/docs/zrok/myzrok/service-limits (rolling 24-hour bandwidth, per-IP and per-share rate limits);
  https://netfoundry.io/netfoundry-self-service-agreement/ (terms, "Last Updated: November 2021"; it incorporates the
  NetFoundry Terms of Use, Privacy Policy and Support Terms, https://netfoundry.io/terms-and-privacy-policy/, which add
  no usage restriction; no separate Service Description or acceptable-use policy was found);
  https://raw.githubusercontent.com/openziti/zrok/main/CHANGELOG.md (v2.0.3: with no User-Agent list configured "all
  User-Agents receive" the interstitial; v0.4.43: `OPTIONS` bypasses it; v2.0.1: per-account skip grants). The public
  sharing page of the zrok docs rendered empty, so TLS termination and OAuth behaviour remain undocumented.
- Tailscale Funnel (2026-12-03): https://tailscale.com/kb/1223/funnel ("available for all plans"; ports 443, 8443,
  10000; "relay servers do not decrypt the traffic"; beta; non-configurable bandwidth limits).
- ngrok (2026-12-03): https://ngrok.com/tos (2026-03-02) and https://ngrok.com/docs/pricing-limits/free-plan-limits.
- Cloudflare Tunnel prerequisites (2026-12-03): https://developers.cloudflare.com/tunnel/get-started/ ("A domain on
  Cloudflare").
- Tailscale terms (2026-12-03): https://tailscale.com/terms (2026-08-25; section 2.1 "personal use or internal
  business purposes (as applicable depending on your Plan)").
- Cloudflare Pages limits: https://developers.cloudflare.com/pages/platform/limits
- GitHub Pages availability: https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages
- Google OAuth app audience (test users; basic scopes not restricted): https://support.google.com/cloud/answer/15549945
- Google session age claims (`auth_time`): https://developers.google.com/identity/siwg/security-bundle
