# Operating a dedicated AgentTrace deployment (S1.4)

This is the smallest secure deployment for **one design partner**: one host, one workspace, TLS, people signing in with
the partner's identity provider, and machines using source-bound API keys. It is **not** a managed multi-tenant SaaS
(no tenant isolation between customers, no high availability, no managed backups).

The stack (`deploy/dedicated/docker-compose.yml`):

```
internet ── :443/:80 ── edge (nginx: TLS, HSTS, rate limits, 8 MB body limit)
                          ├── /api/*  → api   (FastAPI, oidc mode, profile "dedicated")
                          └── /*      → web   (Next.js UI)
           internal network (no route out, no published port):
                          api · worker · migrate · postgres
```

## 1. Prerequisites

- **Host:** a Linux host with Docker Engine 24+ and Compose v2.24+, 4 vCPU and 8 GB RAM minimum, and a DNS name
  (for example `agenttrace.partner.example`).
- **TLS:** a certificate and key for that name, as `tls_cert.pem` (full chain) and `tls_key.pem`. Your normal CA or
  ACME client issues and renews them. After a renewal, replace the files and run
  `docker compose … restart edge`.
- **Images:** pinned images built from a reviewed commit:
  - `docker build -f backend/Dockerfile -t <registry>/agenttrace-backend:<commit> .`
  - `docker build -t <registry>/agenttrace-web:<commit> frontend`
- **An OIDC application at the identity provider:**
  - Type: confidential web application, authorization-code flow (PKCE is used as well).
  - Redirect URI: `https://<host>/api/auth/callback`. Scopes: `openid email profile`.
  - The provider must send **`email` and `email_verified`**: invitations match verified emails only.
  - The provider must **honour `max_age` and `prompt=login` and return `auth_time`**. Creating or rotating API keys,
    changing roles, re-enabling users and inviting admins need an authentication within the last 15 minutes. A
    provider that never sends `auth_time` makes those actions impossible: this fails closed.
  - Token endpoint authentication: `client_secret_basic` (the default), or set `AGENTTRACE_OIDC_TOKEN_AUTH_METHOD`.
  - If the provider uses a private CA, mount it and set `AGENTTRACE_OIDC_CA_FILE`. It's added to the public CAs;
    verification is never disabled.

## 2. Secrets

```bash
./scripts/dedicated_secrets.sh /srv/agenttrace/secrets   # generates postgres_password and database_url; never prints them
# then add:
#   /srv/agenttrace/secrets/oidc_client_secret   the provider's client secret
#   /srv/agenttrace/secrets/tls_cert.pem         certificate chain
#   /srv/agenttrace/secrets/tls_key.pem          private key
chmod 644 /srv/agenttrace/secrets/*   # the containers' non-root users must read them; the directory stays 0700
```

- **Secrets come from files only.** No secret is passed in an environment variable or baked into an image, and the
  API refuses to start otherwise (see section 4).
- **The database password** is 64 hex characters. The URL containing it reaches the API, worker and migrations
  through `AGENTTRACE_DATABASE_URL_FILE`, and PostgreSQL gets the password through `POSTGRES_PASSWORD_FILE`.
- **Backups and rotation:** back up the secrets directory with the database backups. To rotate the database password:
  1. set the new one in PostgreSQL;
  2. update both files;
  3. restart `api` and `worker`.

## 3. Configuration (`.env` next to the compose file, no secrets in it)

```dotenv
AGENTTRACE_BACKEND_IMAGE=registry.example/agenttrace-backend:abc1234
AGENTTRACE_WEB_IMAGE=registry.example/agenttrace-web:abc1234
AGENTTRACE_PUBLIC_URL=https://agenttrace.partner.example
AGENTTRACE_PUBLIC_HOST=agenttrace.partner.example
AGENTTRACE_OIDC_ISSUER=https://login.partner.example
AGENTTRACE_OIDC_CLIENT_ID=agenttrace
AGENTTRACE_SECRETS_DIR=/srv/agenttrace/secrets
# optional: AGENTTRACE_INGEST_EVENTS_PER_MINUTE=6000  AGENTTRACE_INGEST_EVENTS_PER_DAY=2000000
```

## 4. What refuses to start (startup guards)

The API and the worker run with `AGENTTRACE_DEPLOYMENT_PROFILE=dedicated`. Both refuse to start, naming every problem,
when any of these holds:
- the auth mode isn't `oidc`;
- `OIDC_ALLOW_INSECURE_LOCALHOST` is set;
- the public URL isn't `https`;
- the OIDC client secret or the database URL isn't read from a file;
- the database password is a development default or shorter than 16 characters;
- source binding is disabled;
- the built-in demo agents are enabled;
- CORS lists `*` or any non-https origin;
- the body limit is above 32 MiB.

The worker exits with code 4.

## 5. First start and the first administrator

```bash
cd deploy/dedicated
docker compose --env-file .env up -d                     # migrate runs first; api/worker start only after it succeeds
docker compose --env-file .env ps                        # all healthy
docker compose --env-file .env exec api python -m app.admin bootstrap --org "Partner" --workspace partner
docker compose --env-file .env exec api python -m app.admin invite --email admin@partner.example --role admin
```

The administrator signs in at `https://<host>/` and does everything else in **Administration**:
- invite people;
- set roles;
- create source-bound API keys for each instrumented agent and runner (see `docs/architecture/s1-2-source-bound-keys.md`);
- read the audit log.

**SDK clients** use `https://<host>` as their endpoint with their key.

## 6. Limits (defaults)

| Limit | Where | Default |
|---|---|---|
| Request body | edge `client_max_body_size` and the API (`AGENTTRACE_MAX_REQUEST_BYTES`) | 8 MB → 413 |
| Sign-in and identity (`/api/auth/*`) | edge, per client address | 30/min, burst 20 → 429 |
| Administration (`/api/admin/*`) | edge | 120/min, burst 40 |
| Ingestion (`/api/v3/ingest`, `/api/ingest/*`) | edge | 1200/min, burst 300 |
| Everything else | edge | 1800/min, burst 300; 64 connections per address |
| Events per API key | API (`ingest_quota_usage`) | 6,000/min and 2,000,000/day → 429 with `Retry-After`; a refused batch isn't applied or counted |

- **Edge limits** are per client address. A partner sending all SDK traffic through one NAT address shares the
  ingestion budget: raise `rate=` in `nginx/nginx.conf` if needed.
- **SDK behaviour:** the SDK retries 429 with backoff, then reports the batch in its `DeliveryReport`.

## 7. Upgrades and migrations

1. Back up first: `docker compose exec -T postgres pg_dump -U agenttrace -Fc agenttrace > backup-$(date +%F).dump`,
   plus the secrets directory.
2. Set the new image tags in `.env`, then run `docker compose --env-file .env up -d`. `migrate` applies the
   migrations, which are **additive only**, before the new API and worker start. If it fails, they don't start and
   the old containers have already stopped.
3. Verify: `docker compose run --rm --no-deps migrate alembic check` should print "No new upgrade operations
   detected", and `/api/ready` should be ready.

**Rollback** means the previous image tags plus a restore of the backup (`pg_restore --clean`). Downgrade migrations
exist, but restoring the backup is the supported path.

## 8. Health, logs and operations

- **Liveness:** `GET /api/health`. Readiness (database, migrations, workers, queue): `GET /api/ready`.
  The readiness body depends on the caller; the status code doesn't (200, or 503 when the database or schema isn't
  ready). Anonymous callers through the edge get `{"ready": true|false}` only. Signed-in members and source-bound
  keys get booleans per check, plus `model_features`. The full report (provider, installed models, schema revision,
  workers, queue) goes to signed-in administrators and unbound service keys, and to direct loopback calls inside the
  container with no proxy header, e.g. `./scripts/pilot.sh compose exec api python -c "import urllib.request;
  print(urllib.request.urlopen('http://127.0.0.1:8000/api/ready').read().decode())"` (the image has no curl).
  `checks.llm_provider.ok` is connectivity only. `model_features` says whether AgentTrace uses a model at all, and
  `can_run_agents` is false whenever it is off.
- **Logs:** `docker compose logs`. The edge's access log records method, path, status and timing only, **never query
  strings** (the OIDC callback carries a one-time code), headers or bodies. The callback location writes no nginx
  error-log entries, because those would include the raw request line. The API never logs secrets or the callback
  query (tested).
- **Security events:** **Administration → Audit log** (append-only) and **Refused access**, which holds exact counts
  of denied admin access. Review weekly.
- **Keys:** they expire after 90 days by default. Rotate before expiry (the old secret keeps working during the grace
  period) and revoke on suspicion; both take effect on the next request.

## 9. Security checklist before inviting the partner

- [ ] DNS and the TLS certificate are valid; `http://` redirects to `https://`; HSTS is present.
- [ ] Only ports 80 and 443 are reachable from outside (`docker compose ps`; check the host firewall too).
- [ ] The secrets directory is 0700 and backed up; no secrets are in `.env` or shell history.
- [ ] The identity provider returns `email_verified` and `auth_time`, and honours `prompt=login` (test: an admin
      creates a key 15+ minutes after signing in and is asked to sign in again).
- [ ] The first administrator is invited by verified email; there are no other admins.
- [ ] One source-bound key per agent or runner; no `--no-expiry` keys without a recorded reason.
- [ ] A backup was taken and a restore tested on a disposable host.
- [ ] `scripts/dedicated_smoke.sh` passes for the image tags you deploy (it runs in CI).

## 10. Known limits

- **One host:** PostgreSQL and the API share it. There's no high availability and no automatic backups.
- **Coarse rate limits:** edge limits are per client address and process-local to the single edge.
- **No email invitations:** invitations aren't emailed; the administrator shares the sign-in URL.
- **Ollama** (for model-assisted diagnosis) is optional and runs outside this stack. Without it, only the
  deterministic diagnosis rules run.
- **Not SaaS:** this is not multi-tenant isolation between customers (S2).
