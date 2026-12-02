#!/usr/bin/env bash
# OIDC browser tests (S1.3b/S1.3c): a disposable oidc-mode stack (fake provider, backend in oidc mode, production UI)
# and the Playwright specs auth-oidc, auth-ui, admin-ui, datasets-ui, agent-evals-ui, improve-auth-ui, loop-auth-ui, release-auth-ui,
# onboarding-ui and member-scope-ui (P4-C; with E2E_SCREENSHOTS_DIR it also saves the P5 landing-page screenshots). Used by CI (.github/workflows/e2e-oidc.yml) and locally.
#
#   E2E_DATABASE_URL=postgresql+psycopg://…/an_EMPTY_database ./scripts/e2e_oidc.sh
#
# The database must be empty or disposable: it is migrated, bootstrapped and filled with test users. Never point it
# at a database you care about. Ports: UI 3021, API 8021, provider 8091 (override with E2E_*_PORT).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
: "${E2E_DATABASE_URL:?set E2E_DATABASE_URL to an empty, disposable database}"
PY="${PYTHON:-python}"
UI="${E2E_UI_PORT:-3021}"; API="${E2E_API_PORT:-8021}"; IDP="${E2E_IDP_PORT:-8091}"
LOGS="${E2E_LOG_DIR:-$(mktemp -d)}"
pids=()
cleanup() { for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done; }
trap cleanup EXIT
secret="$LOGS/client_secret"
"$PY" -c 'print("s3cret-" + "x" * 24, end="")' > "$secret"   # backend/tests/oidc_fake.py
chmod 600 "$secret"

cd "$ROOT/backend"
export PYTHONPATH=.:../examples AGENTTRACE_DATABASE_URL="$E2E_DATABASE_URL" AGENTTRACE_MIGRATION_URL="$E2E_DATABASE_URL"
"$PY" -m alembic upgrade head
export AGENTTRACE_AUTH_MODE=oidc AGENTTRACE_OIDC_ISSUER="http://127.0.0.1:$IDP" AGENTTRACE_OIDC_CLIENT_ID=agenttrace-test \
  AGENTTRACE_OIDC_CLIENT_SECRET_FILE="$secret" AGENTTRACE_PUBLIC_URL="http://localhost:$UI" \
  AGENTTRACE_OIDC_ALLOW_INSECURE_LOCALHOST=true AGENTTRACE_WORKER_ENABLED=false
"$PY" -m app.admin bootstrap --org Acme --workspace acme
for pair in root@example.com:admin root2@example.com:admin alice@example.com:operator viewer@example.com:viewer approver@example.com:approver; do
  "$PY" -m app.admin invite --email "${pair%%:*}" --role "${pair##*:}" >/dev/null
done
# P4-C: two pilot testers limited to their own sources (the seeded evaluation's source, and one with no records)
"$PY" -m app.admin invite --email tester@example.com --role operator --sources e2e-src >/dev/null
"$PY" -m app.admin invite --email other@example.com --role operator --sources other-src >/dev/null
"$PY" -m tests.oidc_fake_server "$IDP" > "$LOGS/idp.log" 2>&1 & pids+=($!)
"$PY" -m uvicorn app.main:app --host 127.0.0.1 --port "$API" > "$LOGS/api.log" 2>&1 & pids+=($!)
cd "$ROOT/frontend"
AGENTTRACE_API_URL="http://127.0.0.1:$API" npx next start -p "$UI" > "$LOGS/ui.log" 2>&1 & pids+=($!)
for _ in $(seq 1 180); do
  curl -sf "http://127.0.0.1:$API/api/health" >/dev/null && curl -sf -o /dev/null "http://localhost:$UI/signin" && break
  sleep 1
done
curl -sf "http://127.0.0.1:$API/api/health" >/dev/null || { tail -50 "$LOGS/api.log"; exit 1; }
# E7: one finalized evaluation with a FAIL verdict, created through the public API (keys directly in this database)
(cd "$ROOT/backend" && PYTHONPATH="$PYTHONPATH:../runner:../sdk" "$PY" ../scripts/e2e_seed_evaluation.py \
  "http://127.0.0.1:$API" "$LOGS/seed.json")
E2E_OIDC=1 E2E_IDP_URL="http://127.0.0.1:$IDP" E2E_API_URL="http://127.0.0.1:$API" PLAYWRIGHT_BASE_URL="http://localhost:$UI" \
  E2E_SEED_FILE="$LOGS/seed.json" npx playwright test tests/e2e/auth-oidc.spec.ts tests/e2e/auth-ui.spec.ts \
  tests/e2e/admin-ui.spec.ts tests/e2e/datasets-ui.spec.ts tests/e2e/agent-evals-ui.spec.ts tests/e2e/improve-auth-ui.spec.ts \
  tests/e2e/loop-auth-ui.spec.ts tests/e2e/release-auth-ui.spec.ts tests/e2e/onboarding-ui.spec.ts \
  tests/e2e/member-scope-ui.spec.ts
