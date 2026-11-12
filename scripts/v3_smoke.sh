#!/usr/bin/env bash
# Read-mostly smoke test of the V3 API against a running local backend. Creates one sandbox refund run.
set -euo pipefail
API="${API:-http://127.0.0.1:8000/api}"
fail() { echo "SMOKE FAIL: $*" >&2; exit 1; }
j() { python3 -c "import sys,json; d=json.load(sys.stdin); print($1)"; }
curl -sf "$API/health" >/dev/null || fail "backend not reachable"
[ "$(curl -sf "$API/v3/agents/refund_agent" | j "d['effective_level']")" = "OPTIMIZE" ] || fail "refund_agent not OPTIMIZE"
[ "$(curl -sf "$API/v3/agents/inventory_agent/replay-spec" | j "d['available']")" = "False" ] || echo "note: inventory_agent not registered yet"
n=$(curl -sf "$API/v3/policies" | j "len(d['items'])"); [ "$n" -ge 7 ] || fail "expected >=7 policies, got $n"
run=$(curl -sf -XPOST "$API/v3/refund/run" -H 'content-type: application/json' \
  -d '{"case_key":"rf-expired","config":{"workflow_template":"fast_path","enforcement":"preflight"},"use_active":false}')
[ "$(echo "$run" | j "float(d['refunded_delta'])==0")" = "True" ] || fail "preflight gateway did not block the expired refund"
tid=$(echo "$run" | j "d['trace_id']")
curl -sf "$API/v3/traces/$tid/findings" | j "[f['decision'] for f in d['items'] if f['stage']=='preflight']" | grep -q DENY || fail "no DENY finding"
code=$(curl -s -o /dev/null -w '%{http_code}' -XPOST "$API/v3/traces/$tid/replay" -H 'content-type: application/json' -d '{"overrides":{"evil":1}}')
[ "$code" = "422" ] || fail "unknown replay override not rejected ($code)"
curl -sf "$API/v3/incidents" >/dev/null && curl -sf "$API/v3/optimizations" >/dev/null || fail "list endpoints"
echo "V3 smoke OK (trace $tid)"
