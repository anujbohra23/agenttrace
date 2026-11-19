# M1 PR 3: Docker containerization and development deployment

Status: **implemented** on branch `feat/m1-pr3-containers` (based on `main` @ `4987d7c`). Pending review, not merged.
Date: 2026-11-19. This document supersedes the PR-3 section of `m1-implementation-plan.md`.

> **Development only. Not for external or multi-user use.**
>
> Before AgentTrace is exposed to anyone beyond the developer on this machine, it needs:
> 1. **real user authentication:** sessions or OIDC with per-user identities. The shared web key is a service
>    credential, not a user login;
> 2. **TLS** on every exposed endpoint;
> 3. **tenant isolation:** workspace-scoped data and keys, enforced in the database;
> 4. **source-bound API keys:** per-key source binding, the cross-client trace-isolation blocker from AD-16;
> 5. production secret management, and a database password that isn't a shared development default.
>
> None of these is provided by this PR.

## 1. Architecture

```
browser ──► web (Next.js standalone, :3000 on 127.0.0.1)
              │  same-origin /api/* → server-side proxy (app/api/[...path]/route.ts)
              │  adds "Authorization: Bearer <web-proxy key>" read from a Docker secret
              ▼  network "web" (web + api only)
            api (uvicorn, token auth, :8000 on 127.0.0.1) ──┐
            worker (python -m app.worker_main) ─────────────┼── network "default" ──► postgres (:5433 on 127.0.0.1)
            migrate (one-shot: alembic upgrade head + key) ─┘                     ollama (optional profile)
            host Ollama via host.docker.internal:11434 (default)
```

| Service | Image / command | Starts after | Health check | Notes |
|---|---|---|---|---|
| `postgres` | `postgres:16-alpine` (unchanged) | — | `pg_isready` | the only service without a profile; same volume as source mode |
| `migrate` | backend: `alembic upgrade head && python -m app.keys ensure …` | postgres healthy | — | one-shot; must exit 0 |
| `api` | backend: `uvicorn app.main:app` | migrate succeeded | `GET /api/health` (liveness) | token auth; `AGENTTRACE_WORKER_ENABLED=false` |
| `worker` | backend: `python -m app.worker_main --lanes interactive,batch` | migrate succeeded | `python -m app.worker_health` (heartbeat-file age) | stop grace 60 s (drain 30 + cancel 10 + margin) |
| `web` | web: `node server.js` | api healthy | `GET /` | network `web` only: cannot reach PostgreSQL |
| `ollama` | `ollama/ollama:0.18.2` | — | `ollama list` | profile `ollama`; CPU-only; off by default |

**Startup order:** postgres healthy → `migrate` exits 0 → api and worker start → web once api is healthy. Two guards
back this up: the worker refuses an out-of-date schema (exit 2), and `/api/ready` returns 503 while the schema is behind.
Readiness (`/api/ready`) is for people and scripts; container health checks use liveness, so a database outage
doesn't restart the API.

## 2. Authenticating the web container (security design)

**No network-based trust.** The approved plan's trusted-CIDR idea was dropped as you asked, because every container on
that network would have been trusted. Instead the design uses **explicit server-side credentials** on the existing token
mode:

1. **Token mode in containers.** The backend image defaults to `AGENTTRACE_AUTH_MODE=token`, so a container never runs
   the loopback-only `local` mode. Every `/api` request needs a scoped API key. `/api/health` and `/api/ready` stay
   public, as before.
2. **One named key for the web proxy.** `scripts/compose_secrets.sh` generates `web-proxy` (256 bits) into
   `.secrets/web_api_key` (gitignored).
   - The directory is 0700. The file is 0644, because non-swarm Compose bind-mounts secret files with their host
     permissions and the non-root container users must read it.
   - The one-shot `migrate` service runs `python -m app.keys ensure`. It stores **only the SHA-256 hash**, as for every
     key, and prints neither the secret nor its hash.
   - It is idempotent. A changed secret **rotates**: the old key is revoked, and a revoked secret can never be
     re-activated.
3. **A server-side proxy instead of the rewrite.** `app/api/[...path]/route.ts` (Node runtime) replaces the
   `next.config` rewrite and:
   - reads `AGENTTRACE_API_URL` and the key file **per request**, so one image serves any target and rotation applies
     at once;
   - adds the bearer key server-side. The key is not a `NEXT_PUBLIC_*` variable, is never inlined into client code and
     never appears in a response;
   - drops the browser's own `Authorization` and `Cookie`, plus client `Host`/forwarding headers;
   - refuses `.`/`..` segments and encodes segments, so only `/api/<path>` on the configured API is reachable;
   - rewrites redirects to the internal host into relative URLs, and never returns `Set-Cookie`;
   - **fails closed:** a missing or malformed key file returns 500 `proxy_misconfigured`, never an unauthenticated
     request;
   - **serves only this UI's own origin**, because it holds a credential:
     - a `Host` allow-list (DNS rebinding): `localhost`, `127.0.0.1` and `[::1]` on any port, plus
       `AGENTTRACE_WEB_ALLOWED_HOSTS`. Others get 403 `host_not_allowed`;
     - `Sec-Fetch-Site: cross-site` is refused for every method. Writes are also refused with a foreign or `null`
       `Origin` or `Sec-Fetch-Site: same-site` (CSRF), with 403 `cross_site_request`. Non-browser clients without
       these headers still work;
     - CORS response headers are stripped, so no other origin can read a response;
     - segments that decode to `/`, `\`, or a control character are refused (400), and bodies are capped at 8 MB (413).
4. **Source mode is unchanged.** Without a key file the proxy adds nothing, exactly like the former rewrite, and the
   API stays in `local` mode with loopback only.
5. **AD-16 is unaffected.** HTTP ingest is untrusted whatever key is used: reserved sources stay 422, enforcement
   claims stay unverified, and client gateway references are discarded (tested with the web key).

6. **A shared key is not a user identity.** The `web-proxy` key has every scope (`read`, `ingest`, `operate`,
   `approve`), because the UI offers approvals and rollbacks. It's one credential for whoever can use the UI.
   - **What gets recorded:** in token mode, approval-type actions (promotions, rollbacks, Autopilot rejections) are
     attributed to the **authenticated key**: `actor = key:web-proxy`. The name a client sends (`"actor": "alice"`) is
     kept only in the reason, labelled `[self-declared actor 'alice': not authenticated …]`. So the audit log can't
     suggest that a person was authenticated.
   - **Unchanged:** `local` mode still records the declared name. The V3 routes already used the authenticated
     principal.

**Residual risk.** Anyone who can use the web UI at `127.0.0.1:3000` (the same machine) holds the web key's scopes,
including `approve`. That's the same as anyone on loopback in `local` mode today.
- **Not exposed:** other containers on the Compose networks get **nothing** from the API without the key (tested from
  a separate container: 401), and other websites in the user's browser are refused by the Host and Origin checks.
- **Still missing:** per-user sessions and per-key source binding remain required (see the box at the top).

## 3. Images

| Image | Base | Contents | Runs as |
|---|---|---|---|
| `agenttrace-backend:dev` | `python:3.12-slim-bookworm`, 3 stages (deps, models, runtime) | venv with CPU-only torch (`torch==<pinned>+cpu`) and the constraints-pinned dependencies, with torch's C++ headers and test binaries removed; MiniLM and cross-encoder models baked into `/opt/hf` (offline at runtime: `HF_HUB_OFFLINE=1`); `backend/{app,alembic,alembic.ini}`, `examples`, `sdk`, `evals/datasets`. No tests, `.env`, `.secrets`, `.git` or docs | uid 10001 |
| `agenttrace-web:dev` | `node:24-alpine` (the same major as CI), 3 stages | Next.js standalone output (`NEXT_OUTPUT=standalone`, set only in the image build) and static assets | `node` |

The build fails if any `nvidia-*` or `triton` package is installed. Containers run with a read-only root filesystem,
`no-new-privileges`, all capabilities dropped and tmpfs for `/tmp`, plus `/run/agenttrace` for the worker heartbeat
(explicit owner and mode, because Compose mounts short-syntax tmpfs as root 0755).

## 4. Configuration, secrets, volumes, networks

- **Environment:** containers get an explicit `environment` from `docker-compose.yml`, never the host's `.env`
  `AGENTTRACE_*` values (those point at `127.0.0.1`). Compose interpolates `.env` for ports and passwords.
- **Secrets:** the web key is a Docker secret file. The PostgreSQL password stays the documented development default
  (`agenttrace_local`, overridable in `.env`), because the shared volume was initialized with it. It appears in the
  containers' environment (`docker inspect`): development only.
- **Volumes:**
  - `agenttrace_pgdata` (existing; shared with source mode);
  - `agenttrace_results` (`evals/results`);
  - `agenttrace_ollama` (optional profile).
  Models live in the image.
- **Networks:** `default` (postgres, migrate, api, worker, ollama) and `web` (web, api). Every published port binds to
  `127.0.0.1`.
- **Ollama:**
  - Default is host Ollama via `host.docker.internal` (already on the provider allow-list; `host-gateway` makes it
    resolve on Linux).
  - The optional `ollama` profile needs `AGENTTRACE_COMPOSE_OLLAMA_URL=http://ollama:11434` and
    `AGENTTRACE_COMPOSE_EXTRA_PROVIDER_HOSTS=["ollama"]`. The new `extra_provider_hosts` setting accepts **only
    single-label service names**, never a dotted domain, an IP address or a URL.
  - On macOS, Docker can't use the Metal GPU, so the container is several times slower.

## 5. Deployment modes

1. **Source mode (unchanged):** `scripts/run_backend.sh`, `run_worker.sh`, `run_frontend.sh`;
   `npm run build && npm run start`.
2. **Containers with host Ollama:** `./scripts/compose_secrets.sh && docker compose --profile app up -d --build`.
3. **Containers with CPU-only Ollama:** add `--profile ollama` and the two settings above.

`docker compose up -d` without a profile defines and starts only PostgreSQL, exactly as before. Its Compose config
hash is unchanged, so an existing `agenttrace-postgres` container is not recreated.

## 6. Changed files

| File | Change |
|---|---|
| `.dockerignore`, `frontend/.dockerignore` | **new**: build-context hygiene (no `.env*`, `.secrets`, `.git`, environments, caches, tests, results) |
| `backend/Dockerfile`, `frontend/Dockerfile` | **new** (§3) |
| `docker-compose.yml` | additive: the `app` and `ollama` profiles, networks, secrets, volumes. `postgres` is functionally unchanged (only its container name and port are overridable, with the same defaults) |
| `backend/app/keys.py` | **new**: `python -m app.keys ensure / revoke / list` |
| `backend/app/worker_health.py` | **new**: container health check |
| `backend/app/execution/worker.py` | heartbeat touches `worker_heartbeat_file` when set |
| `backend/app/core/config.py` | `extra_provider_hosts` (single-label names only), `worker_heartbeat_file` |
| `frontend/app/api/[...path]/route.ts`, `frontend/lib/server/apiProxy.ts` | **new**: the server-side proxy (§2) |
| `backend/app/v3/auth.py`, `api/routes_replay_registry.py`, `api/routes_autopilot.py` | `attributed_actor`: in token mode, promotions, rollbacks and rejections are recorded as the authenticated key; the self-declared name goes in the reason, labelled. `local` mode is unchanged |
| `frontend/next.config.ts` | rewrite removed (the proxy replaces it); standalone output only when `NEXT_OUTPUT=standalone` |
| `frontend/playwright.config.ts` | optional `PLAYWRIGHT_BASE_URL` (no local server is started when set) |
| `frontend/tests/e2e/v3.spec.ts`, `integrity.spec.ts` | seeded-data lookups go through same-origin `/api` instead of `:8000`; unique event ids so the spec can re-run against one database. Assertions are unchanged |
| `scripts/compose_secrets.sh`, `scripts/compose_smoke.sh` | **new** |
| `.github/workflows/ci.yml` | new `compose-smoke` job (no new third-party actions) |
| Tests | `backend/tests/test_container_auth.py` (13), `frontend/tests/unit/apiProxy.test.ts` (17), `frontend/tests/e2e/proxy-credentials.spec.ts` (1) |
| Docs | this file, `README.md`, `.env.example`, `m1-implementation-plan.md` status |

## 7. Validation (actual results, 2026-11-19, macOS arm64, Docker Desktop 29.2.1 with an 8 GB VM)

| Check | Result |
|---|---|
| Backend `pytest -m "not ollama"` | **397 passed, 6 deselected, 0 failed** (384 before + 13 in `test_container_auth.py`) |
| ruff / mypy | clean (mypy: 120 files) |
| Frontend typecheck / lint / Vitest | exit 0 / exit 0 / **36 passed** (19 before + 17 proxy security tests) |
| Source-mode production build (`npm run build`) | OK, default output (no standalone), proxy route present |
| `scripts/compose_smoke.sh`, run as a user would (`up --build`) | **all checks passed** (11 after the review commit; 69 s with prebuilt images, stack healthy 18 s after `up`) |
| Real-server probe of the proxy (`next start` + an echo upstream, 26 crafted requests) | see §2: dot segments are normalized by Next.js (404); encoded `/`, `\`, NUL and absolute-URL segments return 400; a foreign or rebinding-style Host returns 403; cross-site POST/GET return 403; a 9 MB body returns 413; same-origin UI requests are forwarded with the key and without browser credentials |
| Playwright against the **containerized** UI (`PLAYWRIGHT_BASE_URL`) | `proxy-credentials` + `integrity` + `v3`: **9 passed, 2 skipped** (they need seeded demo data), on two consecutive runs |
| Playwright against **source mode** (`run_backend.sh`, local auth, `next start`; disposable database copy) | same specs: **10 passed, 1 skipped**; a queued execution completed through the proxy with the in-process worker |
| Compose without a profile | only `postgres`. The `postgres` config hash is **identical** for `main`'s compose file and this one, so the container isn't recreated |

**The smoke test checks** (`scripts/compose_smoke.sh`, isolated project `agenttrace-smoke` with its own container names,
ports, secrets and volumes, all removed afterwards):
1. api, worker and web become healthy.
2. `migrate` exits 0 before api and worker start (container timestamps).
3. Readiness through the web proxy: ready, schema current, `can_process_jobs`, a separate worker.
4. The API returns 401 without a key, with a wrong key, and **from another container on the Compose network**. The web
   proxy is authenticated. It refuses a foreign `Host`, cross-site reads and writes, and encoded slashes, while
   same-origin UI requests work.
5. The key appears in none of the HTML, the 14 JS assets or the API response headers. Neither image's filesystem or
   environment contains `.env`, `.secrets`, the key, `.git` or a password.
6. `scripts/v3_smoke.sh` passes end to end **through the web proxy** (reads and writes, no client credentials).
7. A queued execution is COMPLETED by the separate worker container (attempt 1, from the registry).
8. Published ports are loopback-only, and api, worker and web are non-root.
9. With a V3 optimization **in flight**, `docker compose stop worker` drains:
   - the job finished within the grace period (COMPLETED);
   - the worker exited 0 in 2 s, and the registry shows it stopped;
   - readiness now reports no worker.

**Health checks, seen failing for real during development.**
- **Worker:** the first smoke run caught a tmpfs permission bug (the heartbeat file couldn't be written), and the worker
  correctly reported **unhealthy**. Fixed with an explicit tmpfs owner and mode.
- **Web proxy:** after its secret file was deleted, the proxy **failed closed** (500 `proxy_misconfigured`) rather than
  forwarding unauthenticated requests.

**Image sizes and build times** (measured locally):

| Image | Unpacked | Compressed | Cold build | Rebuilds |
|---|---|---|---|---|
| `agenttrace-backend:dev` | **2.23 GB** (torch 688 MB before trimming; trimming headers and test binaries saved ~230 MB) | **566 MB** | **100 s** | 81 s after a dependency change (warm pip cache); 46 s with no layer change (export) |
| `agenttrace-web:dev` | **352 MB** | **87 MB** | **52 s** | 42 s (new Node base, warm npm cache) |

**Not run, or not verifiable here:**
- **`actionlint`:** couldn't be run on the new job, because downloading the binary was not permitted in this session.
  The workflow parses as valid YAML. GitHub Actions hasn't run, since the branch isn't pushed.
- **The containerized Ollama profile:** not started (it would download the model and use about 6 GB).
- **Real-model and Playwright tests:** the `-m ollama` tests and the other Playwright specs (`autopilot`, `workflow`)
  need Ollama and seeded data and weren't run. Those two specs also still call `127.0.0.1:8000` directly, so they work
  in source mode only.

## 8. Remaining limitations

- **Development only.** No TLS, no production secret management, and no resource isolation beyond memory limits.
- **Web port = full access.** Anyone who can reach `127.0.0.1:3000` gets the web key's scopes, including `approve`.
  That's equivalent to loopback in `local` mode. Real user sessions are a later milestone (M5).
- **PostgreSQL password:** the shared development default, visible in the container environment.
- **Shared volume:** the app profile uses the same PostgreSQL volume as source mode, so `migrate` upgrades that
  database. Back it up first (`docker exec agenttrace-postgres pg_dump -U agenttrace agenttrace > backup.sql`).
- **Two copies of the models:** the API and worker containers each load the retrieval models.
- **Memory limits:** api 2 GB, worker 3 GB, web 512 MB, ollama 6 GB. On a 16 GB Mac, keep host Ollama and one batch
  worker, and don't run the stack, `next build` and Playwright at the same time.
- **Port conflicts:** source mode and the app profile both use ports 8000 and 3000; run one at a time.
- **Not addressed here:** per-key source binding and cross-client trace isolation (the pilot blocker from AD-16).
