#!/usr/bin/env bash
# Pilot smoke test and reliability drills (P4): the real pilot stack (dedicated compose + pilot overlay), operated through
# scripts/pilot.sh, with a fake OIDC provider over TLS and a throwaway CA (deploy/pilot/smoke.override.yml).
# Disposable: its own pilot home, compose project and volumes (KEEP=1 keeps them for debugging). It never touches a
# real pilot home, the development database or any benchmark data. All data here is synthetic test data; every agent
# run below is a scripted SDK client, not a real agent.
# Uses already-built images (AGENTTRACE_BACKEND_IMAGE / AGENTTRACE_WEB_IMAGE, default the :dev tags).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
export AGENTTRACE_PILOT_HOME; AGENTTRACE_PILOT_HOME="$(mktemp -d)"
H="$AGENTTRACE_PILOT_HOME"
P="${SMOKE_PROJECT:-agenttrace-pilot-smoke}"
PORT="${SMOKE_PILOT_PORT:-28443}"
BACKEND="${AGENTTRACE_BACKEND_IMAGE:-agenttrace-backend:dev}"
WEB="${AGENTTRACE_WEB_IMAGE:-agenttrace-web:dev}"
export PILOT_TEST_OVERLAY="$ROOT/deploy/pilot/smoke.override.yml"
U="https://agenttrace.test:$PORT"; IDP="https://idp.agenttrace.test:18444"
pilot() { ./scripts/pilot.sh "$@"; }
dc() { ./scripts/pilot.sh compose "$@"; }
pass() { echo "  ok   $*"; }
fail() { echo "  FAIL $*" >&2; dc ps -a >&2 || true; dc logs --no-color --tail 60 >&2 || true; exit 1; }
j() { python3 -c "import sys,json; d=json.load(sys.stdin); print($1)"; }
sql() { dc exec -T postgres psql -U agenttrace -d agenttrace -At -c "$1"; }
cleanup() {
  if [[ "${KEEP:-0}" == "1" ]]; then echo "kept: project $P, pilot home $H"; return; fi
  docker compose -p "$P" -f deploy/dedicated/docker-compose.yml -f deploy/pilot/docker-compose.pilot.yml \
    -f "$PILOT_TEST_OVERLAY" --env-file "$H/pilot.env" down -v --remove-orphans >/dev/null 2>&1 || true
  docker compose -p "$P-verify" -f deploy/dedicated/docker-compose.yml --env-file "$H/pilot.env" down -v >/dev/null 2>&1 || true
  docker image rm agenttrace-backend:pilot-smoke-broken >/dev/null 2>&1 || true
  rm -rf "$H" "${JAR:-}" "${TJAR:-}"
}
trap cleanup EXIT
JAR="$(mktemp)"; TJAR="$(mktemp)"
C=(--cacert "$H/secrets/smoke_ca.pem" --resolve "agenttrace.test:$PORT:127.0.0.1" --resolve "idp.agenttrace.test:18444:127.0.0.1" -s)
code() { curl "${C[@]}" -o /dev/null -w '%{http_code}' "$@"; }
counts() { sql "select (select count(*) from traces), (select count(*) from api_keys), (select count(*) from memberships)"; }

echo "== pilot smoke: project $P ($U), pilot home $H"
[[ -z "$(docker ps -aq --filter "label=com.docker.compose.project=$P")" ]] || fail "project $P already exists"

# ---- 0. configuration through pilot.sh: init, secrets, preflight (and what it refuses)
pilot init >/dev/null
cat > "$H/pilot.env" <<EOF
AGENTTRACE_PROJECT=$P
AGENTTRACE_BACKEND_IMAGE=$BACKEND
AGENTTRACE_WEB_IMAGE=$WEB
AGENTTRACE_PUBLIC_HOST=agenttrace.test
AGENTTRACE_PUBLIC_URL=$U
AGENTTRACE_OIDC_ISSUER=$IDP
AGENTTRACE_OIDC_CLIENT_ID=agenttrace-test
AGENTTRACE_SECRETS_DIR=$H/secrets
AGENTTRACE_PILOT_PORT=$PORT
AGENTTRACE_INGEST_EVENTS_PER_MINUTE=50
AGENTTRACE_API_MEM=1536m
AGENTTRACE_WORKER_MEM=1536m
AGENTTRACE_WEB_MEM=512m
AGENTTRACE_POSTGRES_MEM=1g
EOF
chmod 600 "$H/pilot.env"
D="$H/secrets"
python3 -c 'print("s3cret-" + "x" * 24, end="")' > "$D/oidc_client_secret"   # backend/tests/oidc_fake.py
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=AgentTrace pilot smoke CA" -keyout "$D/ca.key" \
  -out "$D/smoke_ca.pem" -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign" 2>/dev/null
openssl req -newkey rsa:2048 -nodes -subj "/CN=agenttrace.test" -keyout "$D/tls_key.pem" -out "$D/tls.csr" 2>/dev/null
printf 'subjectAltName=DNS:agenttrace.test,DNS:idp.agenttrace.test\nbasicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n' > "$D/ext"
openssl x509 -req -in "$D/tls.csr" -CA "$D/smoke_ca.pem" -CAkey "$D/ca.key" -CAcreateserial -days 20 -extfile "$D/ext" \
  -out "$D/tls_cert.pem" 2>/dev/null
chmod 644 "$D"/*.pem "$D/oidc_client_secret"
refused() {  # refused <what> <sed expression applied to a copy of pilot.env>
  local h; h="$(mktemp -d)"; cp -R "$H/." "$h/"; chmod 700 "$h"
  sed -i.bak "$2" "$h/pilot.env" && rm -f "$h/pilot.env.bak"
  if AGENTTRACE_PILOT_HOME="$h" ./scripts/pilot.sh preflight >/dev/null 2>&1; then rm -rf "$h"; fail "preflight accepted: $1"; fi
  rm -rf "$h"
}
refused "the development project name" "s/^AGENTTRACE_PROJECT=.*/AGENTTRACE_PROJECT=agenttrace/"
refused "a secret in pilot.env" '$ a\
AGENTTRACE_OIDC_CLIENT_SECRET=plain'
refused "demo agents" '$ a\
AGENTTRACE_DEMO_AGENTS=true'
refused "an http public URL" "s#^AGENTTRACE_PUBLIC_URL=.*#AGENTTRACE_PUBLIC_URL=http://agenttrace.test#"
refused "an unpinned image" "s#^AGENTTRACE_WEB_IMAGE=.*#AGENTTRACE_WEB_IMAGE=agenttrace-web:latest#"
refused "binding the edge beyond loopback" '$ a\
AGENTTRACE_HTTPS_BIND=0.0.0.0'
refused "turning tester isolation off" '$ a\
AGENTTRACE_MEMBER_ISOLATION=workspace'
cp "$D/database_url" "$D/database_url.ok"
sed 's/@postgres:5432/@host.docker.internal:5433/' "$D/database_url.ok" > "$D/database_url"
if pilot preflight >/dev/null 2>&1; then fail "preflight accepted a database outside the pilot project"; fi
mv "$D/database_url.ok" "$D/database_url"
pilot preflight >/dev/null || fail "preflight refused the valid configuration: $(pilot preflight 2>&1)"
pass "preflight refuses dev project, secrets in pilot.env, demo agents, http URL, :latest, 0.0.0.0, isolation off, foreign database"

# ---- 1. start; exposure: one port, loopback only; rotated logs
t0=$(date +%s)
pilot up >/dev/null || fail "pilot up"
pass "healthy after $(( $(date +%s) - t0 ))s"
ports=$(docker ps --filter "label=com.docker.compose.project=$P" --format '{{.Label "com.docker.compose.service"}} {{.Ports}}' | awk '/->/' | sort)
[[ "$(echo "$ports" | awk '{print $1}' | tr '\n' ' ')" == "edge fake-idp " ]] || fail "published: $ports"
edge_ports=$(echo "$ports" | awk '$1=="edge"')
[[ "$edge_ports" == *"127.0.0.1:$PORT->8443/tcp"* && "$edge_ports" != *"0.0.0.0"* && "$edge_ports" != *"->8080"* ]] \
  || fail "edge exposure: $edge_ports"
[[ "$(docker network inspect "${P}_backend" -f '{{.Internal}}')" == "true" ]] || fail "backend network not internal"
for svc in postgres api worker web edge; do
  lc=$(docker inspect "$(dc ps -q "$svc")" -f '{{.HostConfig.LogConfig.Type}} {{index .HostConfig.LogConfig.Config "max-size"}}')
  [[ "$lc" == "json-file 10m" ]] || fail "$svc logging: $lc"
done
pass "only the edge on 127.0.0.1:$PORT (no plain-HTTP port); PostgreSQL internal; logs rotated (10m x 5)"

# ---- 2. first administrator, a source-bound key, a trace from the SDK (scripted client)
pilot admin bootstrap --org Pilot --workspace pilot >/dev/null
pilot admin invite --email owner@example.com --role admin >/dev/null
curl "${C[@]}" -X POST "$IDP/_test/identity" -H 'content-type: application/json' --data '{"email":"owner@example.com"}' >/dev/null
end=$(curl "${C[@]}" -c "$JAR" -b "$JAR" -L -o /dev/null -w '%{url_effective}' "$U/api/auth/login?next=/")
[[ "$end" == "$U/" ]] || fail "admin sign-in ended at $end"
S=(-b "$JAR" -H "Origin: $U" -H 'content-type: application/json')
KEY=$(curl "${C[@]}" "${S[@]}" -X POST --data '{"name":"smoke-sdk","type":"sdk","sources":["smoke-src"]}' "$U/api/admin/keys" | j "d['secret']")
[[ "$KEY" == atk_* ]] || fail "key creation"
send_trace() {
  docker run --rm -i --network "${P}_edge" -v "$D/smoke_ca.pem:/ca.pem:ro" -e SSL_CERT_FILE=/ca.pem -e KEY="$KEY" \
    -e NAME="$1" "$BACKEND" python - <<'PY'
import os
from agenttrace_sdk.v3 import V3Client, start_span, trace_run
c = V3Client(endpoint="https://agenttrace.test:8443", agent_id="smoke_agent", source="smoke-src", api_key=os.environ["KEY"])
with trace_run(c, os.environ["NAME"]) as root:
    with start_span("step"):
        pass
r = c.flush()
assert r.ok and r.rejected_events == 0, r
print(root.trace_id)
PY
}
T1=$(send_trace "before backup") || fail "SDK trace"
[[ "$(curl "${C[@]}" -H "Authorization: Bearer $KEY" "$U/api/traces/$T1" | j "d['trace']['telemetry_status']")" == "complete" ]] || fail "trace not readable"
pass "admin signed in; source-bound key; a scripted SDK trace delivered through the edge"

# ---- 2b. P4-C: a tester limited to their own source sees nothing of another source; models are off
pilot admin invite --email tester@example.com --role operator >/dev/null 2>&1 && fail "a tester was invited without sources"
pilot admin invite --email tester@example.com --role operator --sources tester-src >/dev/null || fail "tester invitation"
curl "${C[@]}" -X POST "$IDP/_test/identity" -H 'content-type: application/json' \
  --data '{"email":"tester@example.com","sub":"tester-1"}' >/dev/null
end=$(curl "${C[@]}" -c "$TJAR" -b "$TJAR" -L -o /dev/null -w '%{url_effective}' "$U/api/auth/login?next=/")
[[ "$end" == "$U/" ]] || fail "tester sign-in ended at $end"
TS=(-b "$TJAR" -H "Origin: $U" -H 'content-type: application/json')
me=$(curl "${C[@]}" "${TS[@]}" "$U/api/auth/me")
[[ "$(echo "$me" | j "d['sources'], d['features']['model_features']")" == "['tester-src'] False" ]] || fail "tester /me: $me"
[[ "$(curl "${C[@]}" "${TS[@]}" "$U/api/traces" | j "len(d['items'])")" == "0" ]] || fail "tester sees another source's traces"
[[ "$(code "${TS[@]}" "$U/api/traces/$T1")" == "404" ]] || fail "tester reads another source's trace"
[[ "$(code "${TS[@]}" "$U/api/admin/members")" == "403" ]] || fail "tester reached administration"
[[ "$(code "${TS[@]}" -X POST --data '{"name":"x","type":"sdk","sources":["smoke-src"]}' "$U/api/v3/member/keys")" == "403" ]] \
  || fail "tester made a key for another source"
TKEY=$(curl "${C[@]}" "${TS[@]}" -X POST --data '{"name":"tester-sdk","type":"sdk","sources":["tester-src"]}' \
  "$U/api/v3/member/keys" | j "d['secret']")
[[ "$TKEY" == atk_* ]] || fail "tester key for their own source"
[[ "$(code -H "Authorization: Bearer $TKEY" "$U/api/traces/$T1")" == "404" ]] || fail "tester key reads another source"
curl "${C[@]}" -X POST "$IDP/_test/identity" -H 'content-type: application/json' --data '{"email":"owner@example.com"}' >/dev/null
pass "a source-scoped tester: no other source's traces, no administration, keys only for their own source; models off"

# ---- 3. backup and a non-destructive restore drill
B=$(pilot backup | tail -1); [[ -s "$B" ]] || fail "no backup file"
[[ "$(stat -c '%a' "$B" 2>/dev/null || stat -f '%Lp' "$B")" == "600" ]] || fail "backup is readable by others"
(cd "$(dirname "$B")" && if command -v sha256sum >/dev/null; then sha256sum -c "$(basename "$B").sha256"; else shasum -a 256 -c "$(basename "$B").sha256"; fi >/dev/null) || fail "backup checksum"
rv=$(pilot restore-verify "$B") || fail "restore-verify: $rv"
[[ "$rv" == *"row counts identical"* ]] || fail "restore-verify: $rv"
before=$(counts)
pass "backup $(basename "$B") (0600, SHA-256); restored into a throwaway project with identical row counts"

# ---- 4. API restart and a worker crash with an interrupted job
pilot restart api >/dev/null || fail "api restart"
[[ "$(code -H "Authorization: Bearer $KEY" "$U/api/traces/$T1")" == "200" ]] || fail "trace after api restart"
sql "insert into jobs (kind, ref_id, status, attempts, worker_id, lease_expires_at, created_at, updated_at)
     values ('pilot_drill', '$(openssl rand -hex 16)', 'RUNNING', 1, 'pilot-drill-worker', now() + interval '3 seconds', now(), now())" >/dev/null
wid=$(dc ps -q worker); r0=$(docker inspect "$wid" -f '{{.RestartCount}}')
dc exec -T worker python -c "
import os, signal
for p in os.listdir('/proc'):
    if p.isdigit() and int(p) not in (os.getpid(), 1) and b'worker_main' in open(f'/proc/{p}/cmdline', 'rb').read():
        os.kill(int(p), signal.SIGKILL)" >/dev/null 2>&1 || true
for _ in $(seq 1 90); do
  [[ "$(docker inspect "$wid" -f '{{.RestartCount}} {{.State.Health.Status}}')" == "$((r0 + 1)) healthy" ]] && break; sleep 2
done
[[ "$(docker inspect "$wid" -f '{{.RestartCount}} {{.State.Health.Status}}')" == "$((r0 + 1)) healthy" ]] || fail "worker did not restart"
for _ in $(seq 1 60); do
  st=$(sql "select status || ' ' || coalesce(error_message, '') from jobs where kind = 'pilot_drill'")
  [[ "$st" == FAILED* ]] && break; sleep 2
done
[[ "$st" == "FAILED lease expired"* ]] || fail "interrupted job not recovered: $st"
pass "api restart keeps data; a killed worker is restarted by Docker and recovers the drill job's expired lease"

# ---- 5. a failed deployment (a broken backend image) and recovery to the previous images
docker tag "$WEB" agenttrace-backend:pilot-smoke-broken
cp "$H/pilot.env" "$H/pilot.env.good"
sed -i.bak "s#^AGENTTRACE_BACKEND_IMAGE=.*#AGENTTRACE_BACKEND_IMAGE=agenttrace-backend:pilot-smoke-broken#" "$H/pilot.env"; rm -f "$H/pilot.env.bak"
if pilot up >/dev/null 2>&1; then fail "a broken deployment reported success"; fi
cp "$H/pilot.env.good" "$H/pilot.env"
pilot up >/dev/null || fail "recovery to the previous images"
[[ "$(counts)" == "$before" ]] || fail "data changed across the failed deployment: $(counts) vs $before"
pass "a broken image fails the deployment (migrate never succeeds); redeploying the previous images recovers, no data lost"

# ---- 6. replace the live database with the backup: a safety backup is taken first and nothing is discarded silently
T2=$(send_trace "after backup") || fail "second trace"
newer=$(counts)
out=$(pilot restore "$B" --confirm-replace) || fail "restore: $out"
safety=$(echo "$out" | sed -n 's/^safety backup of the current database: //p')
[[ -s "$safety" ]] || fail "no safety backup reported"
[[ "$(counts)" == "$before" ]] || fail "restored counts $(counts) differ from the backup's $before"
[[ "$(code -H "Authorization: Bearer $KEY" "$U/api/traces/$T1")" == "200" && "$(code -H "Authorization: Bearer $KEY" "$U/api/traces/$T2")" == "404" ]] \
  || fail "restored content"
pilot restore-verify "$safety" >/dev/null || fail "safety backup does not restore"
grep -q "^traces|$(echo "$newer" | cut -d'|' -f1)$" "$safety.counts" || fail "safety backup lacks the newer trace"
if pilot restore "$B" >/dev/null 2>&1; then fail "restore without --confirm-replace"; fi
pass "restore needs --confirm-replace; safety backup kept (with the newer trace); live data equals the backup"

# ---- 7. controlled shutdown and restart: PostgreSQL shuts down cleanly and starts without crash recovery
pilot stop >/dev/null
plog=$(dc logs --no-color postgres 2>&1)   # (not `| grep -q`: an early exit + pipefail fails on long logs)
[[ "$plog" == *"database system is shut down"* ]] || fail "postgres did not shut down cleanly"
since=$(date -u +%Y-%m-%dT%H:%M:%SZ)
pilot up >/dev/null || fail "start after stop"
plog=$(dc logs --no-color --since "$since" postgres 2>&1)
[[ "$plog" != *"not properly shut down"* && "$plog" != *"automatic recovery in progress"* ]] || fail "crash recovery after a clean stop"
[[ "$(counts)" == "$before" ]] || fail "data changed across stop/start"
pass "stop shuts PostgreSQL down cleanly; start needs no crash recovery; volumes and data kept"

# ---- 8. nothing secret in any log
logs=$(dc logs --no-color 2>&1)
for s in "$KEY" "$(cat "$D/postgres_password")" "$(cat "$D/oidc_client_secret")"; do
  [[ "$logs" != *"$s"* ]] || fail "a secret appears in the container logs"
done
[[ "$logs" != *"__Host-agenttrace_session="* && "$logs" != *"callback?code="* ]] || fail "a session cookie or OIDC code in a log"
pass "no key, database password, client secret, session cookie or OIDC code in any log"
echo "== pilot smoke OK ($(( $(date +%s) - t0 ))s)"
