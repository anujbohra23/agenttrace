#!/usr/bin/env bash
# Docker Compose integration smoke test (M1 PR 3). Isolated and disposable:
# its own project name, container names, ports, secrets and volumes; everything is removed at the end
# (KEEP=1 keeps the stack for debugging). It never touches the default project or its PostgreSQL volume.
#
#   ./scripts/compose_smoke.sh            build images and run all checks
#   NO_BUILD=1 ./scripts/compose_smoke.sh use already-built images (CI builds them in a separate step)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
P="${SMOKE_PROJECT:-agenttrace-smoke}"
export AGENTTRACE_PG_CONTAINER="$P-postgres" POSTGRES_PORT="${SMOKE_PG_PORT:-55433}"
export AGENTTRACE_API_PORT="${SMOKE_API_PORT:-58000}" AGENTTRACE_WEB_PORT="${SMOKE_WEB_PORT:-53000}"
export AGENTTRACE_SECRETS_DIR; AGENTTRACE_SECRETS_DIR="$(mktemp -d)"
export GIT_COMMIT="${GIT_COMMIT:-$(git rev-parse --short HEAD 2>/dev/null || echo unknown)}"
WEB="http://127.0.0.1:$AGENTTRACE_WEB_PORT"; API="http://127.0.0.1:$AGENTTRACE_API_PORT"
dc() { docker compose -p "$P" --profile app "$@"; }
pass() { echo "  ok   $*"; }
fail() { echo "  FAIL $*" >&2; dc ps -a >&2 || true; dc logs --no-color --tail 80 >&2 || true; exit 1; }
j() { python3 -c "import sys,json; d=json.load(sys.stdin); print($1)"; }
psql_q() { docker exec "$P-postgres" psql -U agenttrace -d agenttrace -At -c "$1"; }
cleanup() {
  if [[ "${KEEP:-0}" == "1" ]]; then  # keep the stack AND its secrets (the web proxy fails closed without them)
    echo "kept: project $P; secrets in $AGENTTRACE_SECRETS_DIR (export AGENTTRACE_SECRETS_DIR to manage it)"
    return
  fi
  dc down -v --remove-orphans >/dev/null 2>&1 || true
  rm -rf "$AGENTTRACE_SECRETS_DIR"
}
trap cleanup EXIT

echo "== compose smoke: project $P (web :$AGENTTRACE_WEB_PORT, api :$AGENTTRACE_API_PORT, pg :$POSTGRES_PORT)"
[[ -z "$(docker ps -aq --filter "label=com.docker.compose.project=$P")" ]] || fail "project $P already exists"
"$ROOT/scripts/compose_secrets.sh" >/dev/null
KEY="$(cat "$AGENTTRACE_SECRETS_DIR/web_api_key")"

t0=$(date +%s)
if [[ "${NO_BUILD:-0}" == "1" ]]; then dc up -d --no-build >/dev/null; else dc up -d --build >/dev/null; fi
for _ in $(seq 1 90); do
  st=$(dc ps --format '{{.Service}}={{.Health}}' | sort | tr '\n' ' ')
  [[ "$st" == *"api=healthy"* && "$st" == *"web=healthy"* && "$st" == *"worker=healthy"* ]] && break
  sleep 2
done
[[ "$st" == *"api=healthy"* && "$st" == *"web=healthy"* && "$st" == *"worker=healthy"* ]] || fail "services not healthy: $st"
pass "api, worker and web healthy after $(( $(date +%s) - t0 ))s ($st)"

# 1. migrations ran exactly once, before the API and the worker started
mig=$(docker inspect "$(dc ps -aq migrate)" --format '{{.State.ExitCode}} {{.State.FinishedAt}}')
[[ "${mig%% *}" == "0" ]] || fail "migrate exited ${mig%% *}"
for svc in api worker; do
  started=$(docker inspect "$(dc ps -q $svc)" --format '{{.State.StartedAt}}')
  python3 -c "import sys; from datetime import datetime as D; f=lambda s: D.fromisoformat(s[:26].rstrip('Z'));\
sys.exit(0 if f('${mig#* }') <= f('$started') else 1)" || fail "$svc started before migrate finished"
done
pass "migrate exited 0 before api and worker started"

# 2. readiness through the web proxy: database, schema current, separate worker on both lanes
ready=$(curl -sf "$WEB/api/ready") || fail "readiness through the web proxy"
[[ "$(echo "$ready" | j "d['ready'] and d['checks']['migrations']['state']=='current' and d['can_process_jobs']")" == "True" ]] \
  || fail "readiness: $ready"
[[ "$(echo "$ready" | j "sorted({w['mode'] for w in d['checks']['worker']['workers'] if w['accepting']})")" == "['separate']" ]] \
  || fail "no separate worker in readiness"
pass "readiness via web proxy: ready, migrations current, can_process_jobs, separate worker"

# 3. authentication: no key, no access (any client, including other containers); the web proxy holds the key
[[ "$(curl -s -o /dev/null -w '%{http_code}' "$API/api/traces")" == "401" ]] || fail "API served a request without a key"
[[ "$(curl -s -o /dev/null -w '%{http_code}' -H 'Authorization: Bearer atk_wrong_wrong_wrong_wrong_wrong_x' "$API/api/traces")" == "401" ]] \
  || fail "API accepted a wrong key"
other=$(docker run --rm --network "${P}_default" "${AGENTTRACE_BACKEND_IMAGE:-agenttrace-backend:dev}" python -c \
  "import urllib.request,urllib.error
try: urllib.request.urlopen('http://api:8000/api/traces', timeout=5); print(200)
except urllib.error.HTTPError as e: print(e.code)")
[[ "$other" == "401" ]] || fail "another container on the compose network got $other"
[[ "$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $KEY" "$API/api/traces")" == "200" ]] || fail "key rejected"
[[ "$(curl -s -o /dev/null -w '%{http_code}' "$WEB/api/traces")" == "200" ]] || fail "web proxy did not authenticate"
pass "API: 401 without/with a wrong key (host and another container); web proxy authenticated"
code_of() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
[[ "$(code_of -H 'Host: evil.example' "$WEB/api/traces")" == "403" ]] || fail "proxy served a foreign Host (DNS rebinding)"
[[ "$(code_of -X POST -H 'Origin: http://evil.example' -H 'Content-Type: text/plain' --data '{}' \
      "$WEB/api/v3/optimizations/none/cancel")" == "403" ]] || fail "proxy forwarded a cross-site write"
[[ "$(code_of -H 'Sec-Fetch-Site: cross-site' "$WEB/api/traces")" == "403" ]] || fail "proxy forwarded a cross-site read"
[[ "$(code_of --path-as-is "$WEB/api/traces/..%2f..%2fdocs")" == "400" ]] || fail "proxy forwarded an encoded slash"
[[ "$(code_of -H "Origin: $WEB" -H 'Sec-Fetch-Site: same-origin' "$WEB/api/traces")" == "200" ]] || fail "same-origin UI request refused"
pass "proxy refuses foreign Host, cross-site read/write and encoded slashes; same-origin UI requests work"

# 4. the key never reaches the browser, and no secret is baked into any image
pages=$(for p in / /runs /playground /policies; do curl -sf "$WEB$p"; done)
assets=$(echo "$pages" | grep -oE '/_next/static/[^"]+\.js' | sort -u)
[[ -n "$assets" ]] || fail "no JS assets found"
for a in $assets; do curl -sf "$WEB$a"; done > /tmp/$P-assets.js
hdrs=$(curl -sD - -o /dev/null "$WEB/api/v3/agents")
if grep -qF "$KEY" <<<"$pages$hdrs" || grep -qF "$KEY" /tmp/$P-assets.js; then fail "the web key reached the browser"; fi
pass "web key absent from HTML, $(echo "$assets" | wc -l | tr -d ' ') JS assets and API response headers"
rm -f /tmp/$P-assets.js
for img in "${AGENTTRACE_BACKEND_IMAGE:-agenttrace-backend:dev}" "${AGENTTRACE_WEB_IMAGE:-agenttrace-web:dev}"; do
  cid=$(docker create "$img")
  found=$(docker export "$cid" | tar -t | grep -E '(^|/)\.env($|\.)|(^|/)\.secrets/|web_api_key|\.git/' | head -3 || true)
  baked=$(docker export "$cid" | grep -c -a -F "$KEY" || true)
  docker rm "$cid" >/dev/null
  [[ -z "$found" && "$baked" == "0" ]] || fail "$img contains secret material: $found (key matches: $baked)"
  docker image inspect "$img" --format '{{json .Config.Env}}' | grep -qiE 'PASSWORD|atk_' && fail "$img env has secrets"
done
pass "no .env, .secrets, key, git history or password in the image filesystems or image env"

# 5. the existing V3 smoke test, end to end through the web proxy (reads and writes, no client credentials)
API="$WEB/api" "$ROOT/scripts/v3_smoke.sh" | sed 's/^/       /' || fail "v3_smoke.sh through the web proxy"
pass "v3_smoke.sh through the web proxy"

# 6. a queued job runs in the separate worker container
ex=$(curl -sf -XPOST "$WEB/api/executions" -H 'content-type: application/json' -d \
  '{"agent_id":"retrieval_probe","input":{"question":"Where is the Kestrel Island harbour?"},"config":{"retrieval_strategy":"bm25"},"use_active_config":false}' \
  | j "d['execution_id']") || fail "queue execution"
for _ in $(seq 1 90); do
  s=$(curl -sf "$WEB/api/executions/$ex" | j "d['status']"); [[ "$s" == "COMPLETED" || "$s" == "FAILED" ]] && break; sleep 1
done
[[ "$s" == "COMPLETED" ]] || fail "execution $ex: $s"
mode=$(psql_q "select w.mode||' '||j.attempts||' '||j.status from jobs j join worker_instances w on w.id=j.worker_id where j.ref_id='$ex'")
[[ "$mode" == "separate 1 DONE" ]] || fail "job not run by the separate worker: $mode"
pass "queued execution COMPLETED by the separate worker container (attempt 1)"

# 7. published ports bind to loopback only; containers run as non-root
bad=$(docker ps --filter "label=com.docker.compose.project=$P" --format '{{.Ports}}' | tr ',' '\n' | grep -- '->' | grep -v '127.0.0.1:' || true)
[[ -z "$bad" ]] || fail "non-loopback published ports: $bad"
for svc in api worker web; do
  u=$(dc exec -T "$svc" id -u); [[ "$u" != "0" ]] || fail "$svc runs as root"
done
pass "published ports loopback-only; api/worker/web non-root"

# 8. graceful worker shutdown with a job in flight: SIGTERM drains (no new claims; the running job finishes within
#    the grace period or is cooperatively released and re-queued), exits 0, and nothing is failed by lease expiry
src=$(curl -sf -XPOST "$WEB/api/v3/workflow/run" -H 'content-type: application/json' -d '{"case_key":"fw-kestrel"}' \
  | j "d['trace_id']") || fail "finance workflow run"
job=$(curl -sf -XPOST "$WEB/api/v3/agents/finance_report_workflow/optimize" -H 'content-type: application/json' \
  -d "{\"source_trace_id\":\"$src\"}" | j "d.get('job_id') or d.get('id')") || fail "submit optimization"
for _ in $(seq 1 120); do [[ "$(psql_q "select status from jobs where ref_id='$job'")" == "RUNNING" ]] && break; sleep 0.25; done
[[ "$(psql_q "select status from jobs where ref_id='$job'")" == "RUNNING" ]] || fail "optimization never started"
t1=$(date +%s)
dc stop worker >/dev/null
code=$(docker inspect "$(dc ps -aq worker)" --format '{{.State.ExitCode}}')
[[ "$code" == "0" ]] || fail "worker exit code $code"
dc logs --no-color worker | grep -q '"worker stopped"' || fail "no 'worker stopped' log line"
stopped=$(psql_q "select count(*) from worker_instances where mode='separate' and stopped_at is not null")
[[ "$stopped" -ge 1 ]] || fail "registry does not show the worker stopped"
[[ "$(curl -sf "$WEB/api/ready" | j "d['can_process_jobs']")" == "False" ]] || fail "readiness still reports a worker"
q_after=$(psql_q "select status||' '||coalesce(error_message,'') from jobs where ref_id='$job'")
j_after=$(psql_q "select status from autopilot_jobs where id='$job'")
case "$q_after" in
  DONE*) outcome="finished within the grace period ($j_after)";;
  PENDING*) outcome="released cooperatively and re-queued ($j_after)";;
  *) fail "in-flight job after drain: queue='$q_after' job='$j_after'";;
esac
[[ "$q_after" != *"lease expired"* ]] || fail "job was failed by lease expiry"
pass "worker drained on SIGTERM in $(( $(date +%s) - t1 ))s with a job in flight: $outcome; exit 0; registry stopped; readiness updated"

echo "== compose smoke OK ($(( $(date +%s) - t0 ))s)"
