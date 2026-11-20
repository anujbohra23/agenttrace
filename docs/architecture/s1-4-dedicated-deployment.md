# S1.4: secure dedicated deployment

Branch `feat/s1-4-dedicated-deployment`, stacked on S1.3c. This is the smallest secure single-customer deployment for an
initial design partner. It's **not** multi-tenant SaaS (S2). The operations guide is `docs/deploy/dedicated.md`.

## What it adds

| Area | Change |
|---|---|
| Startup guards | `AGENTTRACE_DEPLOYMENT_PROFILE=dedicated`: the API **and** the worker (exit 4) refuse to start, naming every problem, if the auth mode isn't `oidc`, `OIDC_ALLOW_INSECURE_LOCALHOST` is set, the public URL isn't `https`, the client secret or database URL doesn't come from a **file**, the database password is a development default or shorter than 16 characters, source binding is off, demo agents are on, CORS lists `*` or any non-https origin, or the body limit is above 32 MiB. The development profile checks nothing (unchanged). |
| Secrets | `AGENTTRACE_DATABASE_URL_FILE` (new) and `AGENTTRACE_OIDC_CLIENT_SECRET_FILE`, both Docker secrets; PostgreSQL uses `POSTGRES_PASSWORD_FILE`. `scripts/dedicated_secrets.sh` generates a 64-hex-character database password and the URL, never overwrites and never prints a secret. |
| TLS edge | `deploy/dedicated/`: nginx (`nginx-unprivileged:1.28.0-alpine`, non-root, read-only, no capabilities): http→https redirect, TLS 1.2+, HSTS, `server_tokens off`, an access log **without query strings, headers or bodies**. `/api/` goes straight to the API (SDK keys and browser sessions on one origin); `/` goes to the UI. |
| Rate limits | edge, per client address (429): `/api/auth/*` 30/min burst 20 · `/api/admin/*` 120/min · ingestion 1200/min · others 1800/min · 64 connections |
| Body limit | edge `client_max_body_size 8m`, plus API `BodyLimitMiddleware` (dedicated default 8 MiB; none in development). `Content-Length` is checked before reading; a chunked body is read at most limit + 1 bytes, then refused or replayed: memory stays bounded. |
| Ingestion quotas | per API key, events per minute and per day (dedicated defaults 6,000 and 2,000,000; none in development). Atomic: `UPDATE … WHERE events + n <= limit`, never overshooting under concurrency (tested with 20 parallel requests). A refused batch gets 429 with `Retry-After`, is **not applied and not counted**. An unauthorized batch is refused before it's counted. Applies to V3 and V2 ingestion. New additive table `ingest_quota_usage`, migration `7f8ec58f8e5e`. |
| Demo agents | `AGENTTRACE_DEMO_AGENTS`: off by default in oidc mode, and required off in dedicated deployments. The 16 write routes that start built-in demo-agent work (executions, evaluations, experiments, replays, Autopilot, optimizers, refund and workflow runs, promotions and rollback of built-in configurations) answer 403 `demo_disabled`, matched on the request path. A test checks every listed route exists. `/api/auth/me` reports `features.demo_agents`, and the UI hides the demo-only screens. |
| API headers | every API response: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` |
| Logs | **Findings fixed:** (1) uvicorn's access log recorded the OIDC callback's query string (one-time code and state) in every mode since S1.1; a filter now strips query strings from access-log lines. (2) nginx's **error** log prints the raw request line, query included, for rate-limited or failed requests, so a rejected callback would have logged its code and state. The `= /api/auth/callback` location logs no errors; the API still logs callback failures by error code. The smoke test rate-limits callbacks carrying a marker code and checks it appears in no log. |
| Provider TLS | `AGENTTRACE_OIDC_CA_FILE` adds a CA (a private enterprise CA, or the smoke test's) to the public CAs. Verification is never disabled. |
| Containers and network | Only the edge publishes ports. PostgreSQL, migrate, api and worker share an **internal** network (no route out, no published database port). Every container is non-root with a read-only root filesystem and `no-new-privileges`, and drops all capabilities (PostgreSQL keeps those its entrypoint needs). One-shot additive migrations run before the API and worker start. |
| CI | The Compose job also runs `scripts/dedicated_smoke.sh`. The new workflow `e2e-oidc.yml` runs the OIDC browser suites (S1.3b/c) on relevant path changes, weekly, and on demand before releases. |

## Validation (local, 2026-11-20)

| Check | Result |
|---|---|
| `test_dedicated_deployment.py` | **28 passed**: guards (10 unsafe settings, weak passwords, the API and worker refusing), the body limit (`Content-Length` and chunked), every demo route refused and existing, quotas (whole-batch refusal, nothing counted, concurrency, V2, unauthorized batches uncounted, none in development), headers, CA bundle, access-log redaction |
| **TLS deployment smoke** (`scripts/dedicated_smoke.sh`, the real stack with images built from this branch) | **10 of 10 checks** in 62 s: only the edge publishes ports, the network is internal, containers are non-root and read-only; redirect, HSTS, CSP, TLS 1.1 refused; the startup guards (http URL, demo agents, worker in token mode exiting 4) and `alembic check`; CLI bootstrap and OIDC sign-in through TLS with a Secure HttpOnly `__Host-` cookie; an admin creating source-bound keys (no-store), cross-site writes and demo routes refused; the **real SDK over TLS** (own run delivered, another source refused, impersonation refused, `read_own` returning 200 and 404); quota 429 with `Retry-After`, 9 MB body 413, `/api/auth` rate limited (20 × 200, 25 × 429); no secret or OIDC code in any container log |
| Development Compose smoke with the same images | **11 of 11 checks** (unchanged behaviour) |

## Remaining deployment risks

- **Single host:** no high availability, and backups are a documented manual `pg_dump` (no automation).
- **Coarse edge limits:** rate limits are per client address and local to one edge process. A partner behind one NAT
  address shares a budget; tune `nginx.conf`.
- **Certificate renewal** is the operator's job (an ACME client or the partner's CA), followed by restarting `edge`.
- **The identity provider** must honour `max_age` and `prompt=login` and send `auth_time` and `email_verified`
  (documented checklist). If it doesn't, sensitive admin actions fail closed.
- **Secret file permissions:** with non-swarm Compose, secret files are 0644 inside a 0700 directory, so the host
  directory is the boundary. A secrets manager is future work.
- **PostgreSQL** keeps the capabilities its entrypoint needs, so it doesn't drop all of them.
