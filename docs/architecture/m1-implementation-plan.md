# M1 implementation plan: CI, containers, worker split, data-honesty fixes

Status: **PR-1 authorized and implemented** on branch `ci/m1-pr1` (pull request to `main`, not merged; CI results are recorded on the pull request). PR-1 was merged (PR #4). **PR-2 (worker separation) is implemented** on branch
`feat/m1-pr2-worker-separation`, as approved on 2026-11-19 with a revised design: see
`docs/architecture/m1-pr2-worker-separation.md`, which supersedes the PR-2 section below. **PR-3 (containers) is implemented** on branch
`feat/m1-pr3-containers`; see `docs/architecture/m1-pr3-containers.md`, which supersedes the PR-3 section below
(notably, no trusted-CIDR bypass: the web proxy authenticates with a scoped API key). PR-3 was merged (PR #8). **PR-4 (data integrity) is
implemented** on branch `feat/m1-pr4-data-integrity`; see `docs/architecture/m1-pr4-data-integrity.md`, which
supersedes the PR-4 section below. · Date: 2026-11-17 · Baseline: `main` @ `960bad9`

## Scope and principles

- **No schema migrations.** Both data fixes are computed on read.
- **No change to the developer workflow:**
  - `./scripts/run_backend.sh` keeps the in-process worker;
  - `docker compose up -d` still starts only Postgres;
  - the containerized stack is opt-in (`--profile app`).
- **No new runtime Python dependencies.** New external inputs are GitHub Actions and Docker base images (pinned), plus
  a constraints file that pins the existing dependency set.
- Four independent PRs, each revertable on its own.

| PR | Content | Estimate |
|---|---|---|
| PR-1 | CI workflow + constraints file | 1–2 days |
| PR-2 | separate worker process + graceful drain | 1 day |
| PR-3 | Docker images + opt-in compose stack + dev-only trusted networks | 2–3 days |
| PR-4 | data-honesty fixes (tool executions vs spans; not-promotable recommendations) | 1–2 days |

---

## PR-1: Continuous integration

> **Implemented 2026-11-17** on branch `ci/m1-pr1`. CI results are recorded on the pull request. As-built notes:
> - Retrieval models are cached by Hugging Face in `~/.cache/huggingface/hub`, not in the repo `.cache/` (which holds
>   only embedding arrays). CI caches that path.
> - Node 24 is used in CI, matching the verified local Node 24.8.0 (README requires Node 20+).
> - Actions are pinned by commit SHA to their latest releases (checkout v7.0.1, setup-python v7.1.0, setup-node
>   v7.1.0, cache v6.1.0, upload-artifact v7.0.2).
> - `scripts/refresh_constraints.sh` regenerates `backend/constraints.txt`.
> - A CI step fails if any `nvidia-*`/`triton` package is installed.

**Files**

| File | Change |
|---|---|
| `.github/workflows/ci.yml` | **new** |
| `backend/constraints.txt` | **new**: generated from the verified local environment (`.venv/bin/pip freeze`, excluding editable installs), refreshed only in dedicated PRs |
| `README.md`, `CLAUDE.md` | docs: CI section, how to refresh constraints |

**Jobs in `ci.yml`** (triggers: `pull_request`, `push` to `main`)

1. `backend-lint`: Python 3.12, `pip install -c backend/constraints.txt -e "backend[dev]"`, then (from `backend/`)
   `ruff check app tests ../examples ../sdk` and `mypy`.
2. `backend-test`:
   - Service `postgres:16-alpine` with the same credentials as `.env.example`.
   - A step runs `psql -f scripts/db-init/01-test-db.sql`, because service containers can't mount the init
     directory.
   - Install CPU-only PyTorch first, at the version pinned in constraints, from the PyTorch CPU index. This avoids
     multi-GB CUDA wheels on Linux runners.
   - Then `pip install -c backend/constraints.txt -e "backend[dev,external-agents]"`. The extra is required:
     `test_external_react_agent.py` imports `langchain_core` at collection time.
   - Cache pip and the Hugging Face model cache (`~/.cache/huggingface/hub`), keyed on the embedding and reranker
     model names, so `ml`-marked tests don't re-download ~180 MB.
   - Env: `AGENTTRACE_DATABASE_URL`, `AGENTTRACE_TEST_DATABASE_URL` → the service on port 5432.
   - Steps (from `backend/`):
     - `alembic upgrade head` on the main DB;
     - `PYTHONPATH=.:../examples alembic check`;
     - `pytest -m "not ollama"`.
3. `frontend`: Node 24, `npm ci`, `npm run typecheck`, `npm run lint`, `npm test`, `npm run build`.
4. (Deferred to PR-3) `compose-smoke`: build images, `docker compose --profile app up -d`, wait for `/api/ready`, run
   `scripts/v3_smoke.sh` (deterministic, no Ollama).

Real-model tests (`-m ollama`) and Playwright stay manual in M1. Many Playwright specs `test.skip` without seeded data,
and some need Ollama. Making Playwright blocking is a later decision once a seeded, model-free subset exists.

**Acceptance criteria**
- A PR triggers all jobs. A deliberately failing unit test, ruff error or type error in a throwaway branch fails CI.
- On `main` @ baseline, CI is green with the **same test counts as local runs** (296 backend non-Ollama tests; 14
  Vitest), or every difference is explained and fixed before merge. No tests are skipped to get green.
- A cold CI run downloads the models once; warm runs hit the cache.

**Risks**
- *Version drift between macOS (local) and Linux (CI) wheels:* the constraints file pins versions, but some platform
  wheels may differ or be missing. If a pinned version has no Linux wheel, adjust in the constraints PR and record it.
- *Tests that depend on machine state* (for example, the dev DB at head for `alembic check`): CI creates both
  databases from scratch.
- *ML tests are slow or flaky on shared runners:* measure. If needed, split `ml` tests into their own job, still
  blocking.

---

## PR-2: Separate worker process

**Files**

| File | Change |
|---|---|
| `backend/app/worker_main.py` | **new**: entrypoint (`python -m app.worker_main`): configure logging, build the session factory, optionally warm retrieval models, `build_worker(factory)`, install SIGTERM/SIGINT handlers, block until stopped |
| `backend/app/execution/worker.py` | add `drain(grace_s)`: stop claiming, wait for in-flight handlers up to the grace period, log any job still running (its lease then expires and existing recovery applies). Existing `stop()` keeps its behaviour |
| `backend/app/core/config.py` | `worker_shutdown_grace_s` (default 30), `worker_warm_models` (default false) |
| `backend/app/api/routes_system.py` | `/api/ready`: when the API runs without an in-process worker, report `worker: {"mode": "external"}` instead of a failed check; add a `migrations` check (DB revision == script head) |
| `scripts/run_worker.sh` | **new**: source-mode worker for development (`run_backend.sh` unchanged) |
| `backend/tests/test_worker_process.py` | **new** |

**Behaviour preserved**
- `AGENTTRACE_WORKER_ENABLED=true` (default) keeps the in-process worker exactly as today.
- Job semantics are unchanged: `FOR UPDATE SKIP LOCKED` claims, leases, heartbeat, and interrupt handlers (V1/V2
  marked interrupted, `v3_optimize` auto-resumed ≤ 3 attempts).
- Running an in-process and an external worker together is safe (exclusive claims), but it's documented as unnecessary.

**Tests**
- Drain: a fake slow handler finishes within the grace period, so the job is DONE. One exceeding it is left RUNNING,
  and after lease expiry a second `Worker` recovers it through the existing interrupt path.
- Subprocess smoke: start `python -m app.worker_main` against the test DB with a short lease. Enqueue a job that fails
  fast (unknown `ref_id`). Assert it is claimed by the external worker id and marked FAILED. Send SIGTERM and assert
  exit code 0 within the grace period.
- `/api/ready` with `start_worker=False` reports `worker.mode == "external"` and the migrations check passes.

**Acceptance criteria**
- With `AGENTTRACE_WORKER_ENABLED=false` on the API and `scripts/run_worker.sh` running, a Playground execution
  completes end to end.
- Killing the worker doesn't affect API requests. Its jobs are recovered as today.
- The full backend suite passes unchanged.

**Risks**
- *Model memory doubles* when API and worker both load the retrieval models, which matters on a 16 GB machine. The
  worker doesn't warm models by default (lazy load on first research run). Document the memory cost.
- *Long jobs on shutdown* (40-minute evaluations) can't drain within any sensible grace period. They rely on the
  existing lease recovery, which for V1/V2 means "interrupted, resume manually". That's unchanged behaviour, and it's
  now documented.

---

## PR-3: Containers and opt-in compose stack

**Files**

| File | Change |
|---|---|
| `.dockerignore` | **new**: excludes `.venv`, `node_modules`, `.git`, `.env`, `.cache`, `frontend/.next`, `frontend/test-results`, `evals/results`, `presentation`, `__pycache__` |
| `backend/Dockerfile` | **new**, build context = repo root (needs `backend/`, `examples/`, `sdk/`, `evals/`). `python:3.12-slim`, non-root user, CPU torch + `-c constraints.txt`, retrieval models downloaded at build time into the image's cache dir, `PYTHONPATH=/app/backend:/app/examples:/app/sdk`. Default command `uvicorn app.main:app --host 0.0.0.0 --port 8000`; worker command `python -m app.worker_main`; migrate command `alembic upgrade head`. Healthcheck via Python `urllib` (no curl in slim) |
| `frontend/Dockerfile` | **new**, multi-stage `node:22-alpine`: `npm ci` → `npm run build` with `AGENTTRACE_API_URL` build arg (default `http://api:8000`) → `next start`. No `next.config.ts` change in M1 (a standalone output is a later optimization) |
| `docker-compose.yml` | **modified**, additive. The `postgres` service is unchanged and still the only default service. New services with `profiles: ["app"]`: `migrate` (one-shot), `api` (`AGENTTRACE_WORKER_ENABLED=false`), `worker`, `web`. DB URL `postgres:5432`; `AGENTTRACE_OLLAMA_BASE_URL=http://host.docker.internal:11434` (already on the provider allow-list) with `extra_hosts: host.docker.internal:host-gateway` for Linux. Ports published on `127.0.0.1` only. Memory limits on api and worker |
| `backend/app/core/config.py` | `local_trusted_cidrs: list[str]` (default empty), validated as CIDRs |
| `backend/app/v3/auth.py` | in `local` mode, accept a client whose IP is in `local_trusted_cidrs` in addition to `LOOPBACK`; log a startup warning when the setting is non-empty. Token mode unchanged |
| `scripts/compose_smoke.sh` | **new**: build, `up --profile app`, wait for `/api/ready`, run `scripts/v3_smoke.sh`, print logs on failure |
| `README.md`, `CLAUDE.md` | docs: container quickstart, dev-only nature of trusted CIDRs, memory guidance |
| `.github/workflows/ci.yml` | add the `compose-smoke` job |

**Why the trusted-CIDR setting is needed** (AD-13): in `local` mode the API accepts only loopback clients
(`backend/app/v3/auth.py`). The UI sends no credentials (`frontend/lib/api.ts`). Inside Docker the API sees the web
container's IP, so without this every request would get 403. The setting is empty by default, so source-mode behaviour
is unchanged. Compose sets it to its own network's subnet. It is **development-only** and superseded by session auth in M5.

**Tests**
- `backend/tests/test_v3_ingest.py`, next to the existing `test_token_mode_scopes` and
  `test_local_mode_rejects_non_loopback` (or a new `test_auth_local_trusted.py`):
  - with the default empty setting, a non-loopback client gets 403 (today's behaviour);
  - with a CIDR configured, an address inside it is accepted and one outside is rejected;
  - an invalid CIDR fails settings validation;
  - token mode ignores the setting.
- `compose-smoke` in CI: the stack starts from images, `/api/ready` reports database and migrations OK and
  `worker.mode=external`, and `v3_smoke.sh` passes. That proves api, worker and Postgres cooperate (the smoke run is
  executed by the external worker).

**Acceptance criteria**
- `docker compose --profile app up -d --build` on a clean machine gives a working UI on `http://127.0.0.1:3000`
  showing data from the containerized API, with no host-side Python environment.
- `docker compose up -d` (no profile) behaves exactly as before.
- The Next.js rewrite target is correct inside the container. **To verify during PR-3:** whether `rewrites()` are
  resolved at build time or at `next start`. If at build time, the image is built per target API URL (the build arg).
  Record the finding.
- No published port listens on a non-loopback host interface.

**Risks**
- *Security of the trusted-CIDR escape hatch:* if someone publishes the API port on a public interface while it's set,
  anyone on that path is trusted. Mitigations: ports bound to `127.0.0.1` in compose, the startup warning, docs, and
  removal once real auth exists.
- *Image size:* PyTorch even on CPU, plus baked models (~180 MB). Acceptable for M1; measure and record.
- *Port conflicts* with a source-mode backend on :8000 or :3000: documented, since both stacks shouldn't run at
  once.
- *Host memory:* containers plus Ollama plus a browser on 16 GB. Memory limits, and the documented one-heavy-job rule.

---

## PR-4: Data-honesty fixes (computed on read, no migrations)

### 4a. Tool executions vs tool spans

**Problem (verified):** `compute_trace_aggregates` (`backend/app/tracing/store.py`) counts tool-kind spans. A failed
`search` span with a nested failed `tavily_search` span counts as 2 tool calls and 2 errors. Trace `2dd37c12…` shows
`tool_call_count = error_span_count = 4` for 2 failed executions.

**Change:** add `tool_execution_count` and `failed_tool_execution_count`, computed as tool spans whose parent is not a
tool span. List views compute them in one grouped query over the page's trace ids. The existing `tool_call_count` and
`error_span_count` fields remain in the API, unchanged, for compatibility.

| File | Change |
|---|---|
| `backend/app/tracing/queries.py` | compute and return the two fields in trace detail and list payloads |
| `frontend/lib/api.ts` | add the optional fields to the trace type |
| `frontend/app/runs/[traceId]/page.tsx` | header: "LLM calls / tool executions", with tool spans shown secondarily; the completed-with-problems notice names failed executions and error spans separately |
| `frontend/components/TraceTable.tsx` | the tool column shows executions |

**Tests:**
- backend: an SDK-ingested trace with nested tool spans gives 2 executions and 4 spans; a research-agent-style trace
  is unchanged;
- Vitest: the trace table renders executions;
- Existing Playwright specs that read these labels are updated in the same PR.

### 4b. Recommendations that can no longer be promoted

**Problem (verified):** refund job `8b760618…` and finance job `2575b83f…` predate absolute gates and show
RECOMMEND / AWAITING_REVIEW. `guard_promotion` (`backend/app/optimization/release.py`) correctly refuses them
(`release_gate_missing`), but the UI still offers them as pending.

**Change:**
- Add `promotion_status(s, agent_id, version_id, active_version_id) -> {promotable, code, message}` to `release.py`.
  It contains the guard's existing checks. `guard_promotion` calls it and raises exactly as today, with the same codes
  and messages.
- Job payloads expose `promotable` and `promotion_block` for release-gated agents. The candidate version is taken from
  the job's recorded recommendation (`version_id`).
- The UI shows "Not promotable: …" with the reason, and hides Approve.
- **No data is rewritten:** job status and decision stay as recorded (history is append-only in spirit). The state is
  derived on read, so future policy changes are covered automatically.

| File | Change |
|---|---|
| `backend/app/optimization/release.py` | `promotion_status`; `guard_promotion` delegates to it |
| `backend/app/api/routes_autopilot.py` (`job_json`), `backend/app/api/routes_v3_reliability.py` (optimization payloads) | add the two fields |
| `frontend/lib/api.ts`, `frontend/app/optimize/page.tsx`, `frontend/app/autopilot/*` | render the state, hide Approve |

**Tests:**
- A legacy-shaped job (RECOMMEND, no decision) → `promotable=false, code=release_gate_missing`.
- An ELIGIBLE job against the current active version → `promotable=true`.
- A research-agent job (not release-gated) → unchanged behaviour.
- The existing `test_release_gates.py` passes unmodified, which proves guard behaviour is identical.

**Acceptance criteria (PR-4)**
- On the dev DB:
  - trace `2dd37c12…` shows 2 failed tool executions (4 error spans);
  - jobs `8b760618…` and `2575b83f…` show "Not promotable" with the gate reason;
  - job `1ff6dc5d…` history and ELIGIBLE state are unchanged.
- All existing backend, Vitest and affected Playwright tests pass.

**Risks:** label changes break Playwright selectors. They're updated in the same PR and run against a rebuilt
production UI, per the project convention.

---

## M1 overall acceptance

1. CI is green on `main`, with test counts matching local runs.
2. The containerized stack (`--profile app`) runs api, worker, web and Postgres; `compose-smoke` passes in CI.
3. The source-mode workflow (`run_backend.sh`, `run_frontend.sh`, `docker compose up -d`) is unchanged.
4. The two data-honesty fixes are visible in the UI on the dev DB, with no schema change.
5. Docs updated: README (CI, containers), CLAUDE.md (new commands, settings, dev-only trust setting).

## Explicitly out of M1

- Tenancy, OIDC, roles.
- OTLP.
- Runner server endpoints (the runner POC M1-P runs in parallel and touches only `examples/runner_poc/`).
- Kubernetes/Helm.
- Making Playwright or real-model tests blocking in CI.

## Migration risks summary

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Schema change breaks existing data | none (no migrations in M1) | — | — |
| CI differs from local (wheels, OS) | medium | medium | constraints file, CPU torch index, fix differences before merge |
| Trusted CIDR misused beyond development | low | high | empty by default, loopback-bound ports, startup warning, docs, removal in M5 |
| Worker split changes job semantics | low | high | unchanged queue code; drain only adds waiting; subprocess and recovery tests |
| Next.js rewrite resolved at build time | medium | low | build arg, verified and documented in PR-3 |
| Host memory pressure from containers | medium | medium | memory limits, lazy model load in worker, one-heavy-job rule |
