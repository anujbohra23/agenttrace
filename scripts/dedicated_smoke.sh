#!/usr/bin/env bash
# Dedicated deployment smoke test (S1.4): the real deploy/dedicated stack behind TLS, with a fake OIDC provider over
# TLS and a throwaway CA. Isolated and disposable (own project, secrets, volumes; KEEP=1 keeps it for debugging).
# Uses already-built images (AGENTTRACE_BACKEND_IMAGE / AGENTTRACE_WEB_IMAGE, default the :dev tags).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
P="${SMOKE_PROJECT:-agenttrace-dedicated-smoke}"
export AGENTTRACE_PROJECT="$P"
export AGENTTRACE_SECRETS_DIR; AGENTTRACE_SECRETS_DIR="$(mktemp -d)"
D="$AGENTTRACE_SECRETS_DIR"
export AGENTTRACE_BACKEND_IMAGE="${AGENTTRACE_BACKEND_IMAGE:-agenttrace-backend:dev}"
export AGENTTRACE_WEB_IMAGE="${AGENTTRACE_WEB_IMAGE:-agenttrace-web:dev}"
export SMOKE_HTTPS_PORT="${SMOKE_HTTPS_PORT:-18443}" SMOKE_HTTP_PORT="${SMOKE_HTTP_PORT:-18080}"
export AGENTTRACE_PUBLIC_HOST=agenttrace.test
export AGENTTRACE_PUBLIC_URL="https://agenttrace.test:$SMOKE_HTTPS_PORT"
export AGENTTRACE_OIDC_ISSUER=https://idp.agenttrace.test:18444 AGENTTRACE_OIDC_CLIENT_ID=agenttrace-test
U="$AGENTTRACE_PUBLIC_URL"; IDP="$AGENTTRACE_OIDC_ISSUER"
dc() { docker compose -p "$P" -f deploy/dedicated/docker-compose.yml -f deploy/dedicated/smoke.override.yml "$@"; }
pass() { echo "  ok   $*"; }
fail() { echo "  FAIL $*" >&2; dc ps -a >&2 || true; dc logs --no-color --tail 60 >&2 || true; exit 1; }
j() { python3 -c "import sys,json; d=json.load(sys.stdin); print($1)"; }
cleanup() {
  if [[ "${KEEP:-0}" == "1" ]]; then echo "kept: project $P, secrets $D"; return; fi
  dc down -v --remove-orphans >/dev/null 2>&1 || true
  rm -rf "$D" "${JAR:-}"
}
trap cleanup EXIT
JAR="$(mktemp)"
C=(--cacert "$D/smoke_ca.pem" --resolve "agenttrace.test:$SMOKE_HTTPS_PORT:127.0.0.1" --resolve "idp.agenttrace.test:18444:127.0.0.1" -s)
code() { curl "${C[@]}" -o /dev/null -w '%{http_code}' "$@"; }

echo "== dedicated smoke: project $P ($U)"
[[ -z "$(docker ps -aq --filter "label=com.docker.compose.project=$P")" ]] || fail "project $P already exists"

# ---- secrets: generated database credentials, the fake provider's client secret, a throwaway CA and certificate
./scripts/dedicated_secrets.sh "$D" >/dev/null
python3 -c 'print("s3cret-" + "x" * 24, end="")' > "$D/oidc_client_secret"   # backend/tests/oidc_fake.py
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=AgentTrace smoke CA" -keyout "$D/ca.key" \
  -out "$D/smoke_ca.pem" -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign" 2>/dev/null
openssl req -newkey rsa:2048 -nodes -subj "/CN=agenttrace.test" -keyout "$D/tls_key.pem" -out "$D/tls.csr" 2>/dev/null
printf 'subjectAltName=DNS:agenttrace.test,DNS:idp.agenttrace.test\nbasicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n' > "$D/ext"
openssl x509 -req -in "$D/tls.csr" -CA "$D/smoke_ca.pem" -CAkey "$D/ca.key" -CAcreateserial -days 2 -extfile "$D/ext" \
  -out "$D/tls_cert.pem" 2>/dev/null
chmod 644 "$D"/*.pem "$D/oidc_client_secret"
pass "secrets generated (database password: $(wc -c < "$D/postgres_password" | tr -d ' ') hex chars, never printed)"

# ---- start
t0=$(date +%s)
dc up -d --no-build >/dev/null
for _ in $(seq 1 120); do
  st=$(dc ps --format '{{.Service}}={{.Health}}' | sort | tr '\n' ' ')
  [[ "$st" == *"api=healthy"* && "$st" == *"web=healthy"* && "$st" == *"worker=healthy"* && "$st" == *"edge=healthy"* ]] && break
  sleep 2
done
[[ "$st" == *"edge=healthy"* && "$st" == *"worker=healthy"* ]] || fail "services not healthy: $st"
pass "healthy after $(( $(date +%s) - t0 ))s: $st"

# ---- 1. exposure and container permissions
published=$(docker ps --filter "label=com.docker.compose.project=$P" --format '{{.Label "com.docker.compose.service"}} {{.Ports}}' \
  | awk '/->/ {print $1}' | sort | tr '\n' ' ')   # any published mapping, wherever it is listed
[[ "$published" == "edge fake-idp " ]] || fail "published ports on: $published (expected only edge, and the test provider)"
[[ "$(docker network inspect "${P}_backend" -f '{{.Internal}}')" == "true" ]] || fail "backend network is not internal"
for svc in api worker web edge; do
  uid=$(dc exec -T "$svc" id -u); [[ "$uid" != "0" ]] || fail "$svc runs as root"
done
[[ "$(dc exec -T api sh -c 'touch /app/x 2>/dev/null && echo writable || echo ro')" == "ro" ]] || fail "api root filesystem writable"
pass "only the edge publishes ports; PostgreSQL on an internal network; api/worker/web/edge non-root, read-only"

# ---- 2. TLS edge
loc=$(curl -s -o /dev/null -w '%{http_code} %{redirect_url}' "http://127.0.0.1:$SMOKE_HTTP_PORT/runs?x=1")
[[ "$loc" == "301 $U/runs?x=1" ]] || fail "http did not redirect to https: $loc"
hdr=$(curl "${C[@]}" -D - -o /dev/null "$U/signin")
echo "$hdr" | grep -qi '^strict-transport-security: max-age=31536000' || fail "no HSTS"
echo "$hdr" | grep -qi "^content-security-policy: .*'nonce-" || fail "no nonce CSP on pages"
echo "$hdr" | grep -qi '^server: nginx$' && fail "nginx version not hidden"
if curl "${C[@]}" --tls-max 1.1 -o /dev/null "$U/signin" 2>/dev/null; then fail "TLS 1.1 accepted"; fi
[[ "$(code "$U/api/health")" == "200" && "$(code "$U/api/traces")" == "401" ]] || fail "API health/auth through the edge"
pass "http->https redirect, HSTS, CSP, TLS >= 1.2; API healthy and authenticated through the edge"

# ---- 3. startup guards (one-off containers that must refuse to start)
out=$(dc run --rm --no-deps -T -e AGENTTRACE_PUBLIC_URL=http://agenttrace.test api 2>&1 || true)
echo "$out" | grep -qE "(dedicated deployment refused to start|oidc auth mode is misconfigured).*https" \
  || fail "api started with an http public URL"
out=$(dc run --rm --no-deps -T -e AGENTTRACE_DEMO_AGENTS=true api 2>&1 || true)
echo "$out" | grep -q "demo agents" || fail "api started with demo agents enabled"
set +e; dc run --rm --no-deps -T -e AGENTTRACE_AUTH_MODE=token worker >/dev/null 2>&1; rc=$?; set -e
[[ "$rc" == "4" ]] || fail "worker started in token mode (exit $rc)"
chk=$(dc run --rm --no-deps -T migrate alembic check 2>&1 | tail -1)
[[ "$chk" == *"No new upgrade operations detected"* ]] || fail "alembic check: $chk"
pass "api refuses http public URL and demo agents; worker refuses token mode (exit 4); schema at head"

# ---- 4. first administrator: bootstrap and invite with the CLI, sign in through TLS with the provider
dc exec -T api python -m app.admin bootstrap --org Acme --workspace acme >/dev/null
dc exec -T api python -m app.admin invite --email root@example.com --role admin >/dev/null
curl "${C[@]}" -X POST "$IDP/_test/identity" -H 'content-type: application/json' --data '{"email":"root@example.com"}' >/dev/null
end=$(curl "${C[@]}" -c "$JAR" -b "$JAR" -L -o /dev/null -w '%{url_effective}' "$U/api/auth/login?next=/admin")
[[ "$end" == "$U/admin" ]] || fail "sign-in ended at $end"
grep -q $'#HttpOnly_agenttrace.test\tFALSE\t/\tTRUE\t.*\t__Host-agenttrace_session' "$JAR" || fail "session cookie not Secure/HttpOnly host-only"
me=$(curl "${C[@]}" -b "$JAR" "$U/api/auth/me")
[[ "$(echo "$me" | j "d['can_admin'] and d['session']['fresh'] and d['features']['demo_agents'] is False")" == "True" ]] || fail "me: $me"
pass "CLI bootstrap; OIDC sign-in through TLS; Secure HttpOnly __Host- cookie; admin with fresh auth; demo agents off"

# ---- 5. admin creates a source-bound key; CSRF and demo guards
S=(-b "$JAR" -H "Origin: $U" -H 'content-type: application/json')
[[ "$(code -b "$JAR" -X POST -H 'content-type: application/json' --data '{}' "$U/api/admin/keys")" == "403" ]] || fail "admin write without Origin"
resp=$(curl "${C[@]}" "${S[@]}" -D "$D/h" -X POST --data '{"name":"smoke-sdk","type":"sdk","sources":["smoke-src"]}' "$U/api/admin/keys")
KEY=$(echo "$resp" | j "d['secret']"); [[ "$KEY" == atk_* ]] || fail "key creation: $resp"
grep -qi '^cache-control: no-store' "$D/h" || fail "secret response cacheable"
resp2=$(curl "${C[@]}" "${S[@]}" -X POST --data '{"name":"other-sdk","type":"sdk","sources":["other-src"]}' "$U/api/admin/keys")
KEY2=$(echo "$resp2" | j "d['secret']")
[[ "$(code "${S[@]}" -X POST --data '{}' "$U/api/v3/refund/run")" == "403" ]] || fail "demo agent route served"
pass "admin created source-bound keys (no-store); cross-site admin write refused; demo routes refused"

# ---- 6. the real SDK over TLS, from another container (agenttrace.test resolves to the edge on the edge network)
docker run --rm -i --network "${P}_edge" \
  -v "$D/smoke_ca.pem:/ca.pem:ro" -e SSL_CERT_FILE=/ca.pem -e KEY="$KEY" -e KEY2="$KEY2" \
  "$AGENTTRACE_BACKEND_IMAGE" python - <<'PY' || fail "SDK over TLS"
import os, sys
from agenttrace_sdk.v3 import V3Client, record_metric, start_span, trace_run
ep = "https://agenttrace.test:8443"
a = V3Client(endpoint=ep, agent_id="smoke_agent", source="smoke-src", api_key=os.environ["KEY"])
with trace_run(a, "smoke run") as root:
    with start_span("step"):
        record_metric("latency_ms", 3.0)
r = a.flush()
assert r.ok and r.rejected_events == 0 and r.spans_accepted >= 4, r
b = V3Client(endpoint=ep, agent_id="smoke_agent", source="other-src", api_key=os.environ["KEY2"])
with trace_run(b, "inject", trace_id=root.trace_id):
    pass
rb = b.flush()
assert rb.spans_accepted == 0 and all("not_trace_owner" in e for e in rb.errors), rb
imp = V3Client(endpoint=ep, agent_id="smoke_agent", source="smoke-src", api_key=os.environ["KEY2"])
with trace_run(imp, "impersonate"):
    pass
ri = imp.flush()
assert ri.batches_failed == 1 and "403" in ri.errors[-1], ri
import httpx
t = httpx.get(f"{ep}/api/traces/{root.trace_id}", headers={"Authorization": f"Bearer {os.environ['KEY']}"})
assert t.status_code == 200 and t.json()["trace"]["telemetry_status"] == "complete", t.text
assert httpx.get(f"{ep}/api/traces/{root.trace_id}", headers={"Authorization": f"Bearer {os.environ['KEY2']}"}).status_code == 404
print("sdk ok", root.trace_id)
PY
pass "SDK over TLS: own run delivered; another source's events refused; impersonation 403; read_own 200 / 404"

# ---- 7. limits: ingestion quota (smoke: 50 events/minute), body size, request rate
big=$(python3 -c "import json,secrets; t=secrets.token_hex(16); print(json.dumps({'schema_version':'3.0','source':'smoke-src','agent_id':'smoke_agent','events':[{'type':'metric','event_id':f'm{i}','trace_id':t,'name':'m','value':1} for i in range(60)]}))")
q=$(curl "${C[@]}" -o /dev/null -D - -X POST -H "Authorization: Bearer $KEY" -H 'content-type: application/json' --data "$big" "$U/api/v3/ingest")
echo "$q" | head -1 | grep -q ' 429' || fail "quota not enforced: $(echo "$q" | head -1)"
echo "$q" | grep -qi '^retry-after: [0-9]' || fail "no Retry-After"
head -c 9000000 /dev/zero | tr '\0' 'x' > "$D/big.json"
[[ "$(code -X POST -H "Authorization: Bearer $KEY" -H 'content-type: application/json' --data-binary "@$D/big.json" "$U/api/v3/ingest")" == "413" ]] \
  || fail "oversized body accepted"
codes=$(for _ in $(seq 1 45); do code "$U/api/auth/me"; echo; done | sort | uniq -c | tr '\n' ' ')
[[ "$codes" == *" 429"* ]] || fail "no rate limiting on /api/auth: $codes"
# the auth zone is now exhausted: these callbacks are refused by nginx, which would normally log the request line
for _ in 1 2 3; do code "$U/api/auth/callback?code=SMOKE_OIDC_CODE&state=SMOKE_OIDC_STATE" >/dev/null; done
pass "ingestion quota 429 + Retry-After; 9 MB body 413; /api/auth rate limited ($codes)"

# ---- 8. nothing secret in the logs
logs=$(dc logs --no-color 2>&1)
for s in "$KEY" "$KEY2" "$(cat "$D/postgres_password")" "$(cat "$D/oidc_client_secret")"; do
  [[ "$logs" != *"$s"* ]] || fail "a secret appears in the container logs"
done
[[ "$logs" != *"callback?code="* && "$logs" != *"SMOKE_OIDC_CODE"* && "$logs" != *"SMOKE_OIDC_STATE"* ]] \
  || fail "an OIDC callback code or state appears in a log (access or error)"
[[ "$logs" != *"__Host-agenttrace_session="* ]] || fail "a session cookie appears in a log"
pass "no key, database password, client secret or OIDC code in any container log"
echo "== dedicated smoke OK ($(( $(date +%s) - t0 ))s)"
