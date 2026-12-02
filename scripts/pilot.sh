#!/usr/bin/env bash
# AgentTrace invite-only pilot (P4): operate the pilot stack on this machine. docs/pilot/OPERATIONS.md explains each step.
#
#   ./scripts/pilot.sh init              create the pilot home (0700), database secrets and pilot.env from the example
#   ./scripts/pilot.sh origin-cert       a self-signed origin certificate for the edge (the tunnel holds the public one)
#   ./scripts/pilot.sh preflight         refuse unsafe or non-isolated configuration (also run by `up`)
#   ./scripts/pilot.sh up | stop | restart [service] | status | logs [service]
#   ./scripts/pilot.sh admin <args>      python -m app.admin inside the API container (bootstrap, invite, keys, ...)
#
# Everything lives in the pilot home (AGENTTRACE_PILOT_HOME, default ~/.agenttrace-pilot), outside the repository:
#   pilot.env      configuration (no secrets; the preflight refuses secret-looking values)
#   secrets/       database password and URL, OIDC client secret, origin certificate and key (directory 0700)
#   backups/       database backups (scripts/pilot.sh backup)
# The compose project is "agenttrace-pilot": its own containers, networks and volumes. It never uses the development
# database (project "agenttrace", container agenttrace-postgres) or any benchmark database.
# `stop` keeps every volume. Nothing in this script deletes pilot data.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
HOME_DIR="${AGENTTRACE_PILOT_HOME:-$HOME/.agenttrace-pilot}"
ENV_FILE="$HOME_DIR/pilot.env"
COMPOSE=(-f "$ROOT/deploy/dedicated/docker-compose.yml" -f "$ROOT/deploy/pilot/docker-compose.pilot.yml")
REQUIRED=(AGENTTRACE_PROJECT AGENTTRACE_BACKEND_IMAGE AGENTTRACE_WEB_IMAGE AGENTTRACE_PUBLIC_URL AGENTTRACE_PUBLIC_HOST
          AGENTTRACE_OIDC_ISSUER AGENTTRACE_OIDC_CLIENT_ID AGENTTRACE_SECRETS_DIR)

die() { echo "pilot: $*" >&2; exit 1; }
# Value of KEY in pilot.env (last assignment wins; no shell evaluation of the file).
envval() { [[ -f "$ENV_FILE" ]] || return 0; sed -n "s/^[[:space:]]*$1=//p" "$ENV_FILE" | tail -1 | sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/"; }
project() { envval AGENTTRACE_PROJECT; }
dc() { docker compose -p "$(project)" --env-file "$ENV_FILE" "${COMPOSE[@]}" "$@"; }
port() { local p; p="$(envval AGENTTRACE_PILOT_PORT)"; echo "${p:-28443}"; }
perm() { stat -f '%Lp' "$1" 2>/dev/null || stat -c '%a' "$1"; }

cmd_init() {
  mkdir -p "$HOME_DIR/secrets" "$HOME_DIR/backups"
  chmod 700 "$HOME_DIR" "$HOME_DIR/secrets" "$HOME_DIR/backups"
  "$ROOT/scripts/dedicated_secrets.sh" "$HOME_DIR/secrets" | sed 's/^/  /'
  if [[ ! -f "$ENV_FILE" ]]; then
    sed "s#__SECRETS_DIR__#$HOME_DIR/secrets#" "$ROOT/deploy/pilot/pilot.env.example" > "$ENV_FILE"
    chmod 600 "$ENV_FILE"
    echo "wrote $ENV_FILE: fill in the public URL, host, identity provider and image tags"
  else
    echo "kept $ENV_FILE"
  fi
}

cmd_origin_cert() {
  local host dir
  host="$(envval AGENTTRACE_PUBLIC_HOST)"; dir="$(envval AGENTTRACE_SECRETS_DIR)"
  [[ -n "$host" && -n "$dir" ]] || die "set AGENTTRACE_PUBLIC_HOST and AGENTTRACE_SECRETS_DIR in $ENV_FILE first"
  [[ ! -s "$dir/tls_cert.pem" ]] || die "$dir/tls_cert.pem exists; remove it yourself to replace it"
  umask 022
  openssl req -x509 -newkey rsa:2048 -nodes -days 397 -subj "/CN=$host" -addext "subjectAltName=DNS:$host" \
    -addext "extendedKeyUsage=serverAuth" -keyout "$dir/tls_key.pem" -out "$dir/tls_cert.pem" 2>/dev/null
  chmod 644 "$dir/tls_cert.pem" "$dir/tls_key.pem"
  echo "wrote an origin certificate for $host (397 days) in $dir. It secures the hop from the tunnel client to the"
  echo "edge on this machine; testers see the tunnel's public certificate."
}

# ---- preflight: every problem is listed; any problem refuses `up` ----------------------------------------------------
cmd_preflight() {
  local problems=() v url host dir p f
  [[ -f "$ENV_FILE" ]] || die "no $ENV_FILE (run: ./scripts/pilot.sh init)"
  [[ "$(perm "$HOME_DIR")" == "700" ]] || problems+=("$HOME_DIR must be mode 700 (chmod 700 \"$HOME_DIR\")")
  p="$(perm "$ENV_FILE")"; [[ "$p" == "600" || "$p" == "640" ]] || problems+=("$ENV_FILE must not be readable by others (chmod 600)")
  for v in "${REQUIRED[@]}"; do [[ -n "$(envval "$v")" ]] || problems+=("$v is not set in $ENV_FILE"); done

  # isolation: its own compose project, never the development stack or a test project
  p="$(project)"
  [[ "$p" =~ ^agenttrace-pilot(-[a-z0-9]+)?$ ]] || problems+=("AGENTTRACE_PROJECT must be agenttrace-pilot (or agenttrace-pilot-<name>), not '$p'")

  # no secret values in the configuration file: secrets come from files only
  if grep -Ei '^[[:space:]]*[A-Z0-9_]*(SECRET|PASSWORD|TOKEN|API_KEY|DATABASE_URL)[A-Z0-9_]*=' "$ENV_FILE" | grep -Evq '_FILE='; then
    problems+=("$ENV_FILE holds a secret-looking setting; secrets belong in the secrets directory")
  fi
  # settings the pilot never changes (the dedicated profile would refuse most of them anyway)
  for v in AGENTTRACE_AUTH_MODE AGENTTRACE_DEPLOYMENT_PROFILE AGENTTRACE_DEMO_AGENTS AGENTTRACE_OIDC_ALLOW_INSECURE_LOCALHOST \
           AGENTTRACE_HTTPS_BIND AGENTTRACE_HTTP_BIND AGENTTRACE_CORS_ORIGINS AGENTTRACE_REQUIRE_SOURCE_BINDING; do
    [[ -z "$(envval "$v")" ]] || problems+=("$v must not be set for the pilot (the overlay and dedicated profile fix it)")
  done

  url="$(envval AGENTTRACE_PUBLIC_URL)"; host="$(envval AGENTTRACE_PUBLIC_HOST)"
  [[ "$url" == "https://$host" ]] || problems+=("AGENTTRACE_PUBLIC_URL must be exactly https://<AGENTTRACE_PUBLIC_HOST> (no port or path)")
  [[ "$(envval AGENTTRACE_OIDC_ISSUER)" == https://* ]] || problems+=("AGENTTRACE_OIDC_ISSUER must be https")
  for v in AGENTTRACE_BACKEND_IMAGE AGENTTRACE_WEB_IMAGE; do
    f="$(envval "$v")"
    if [[ -n "$f" ]]; then
      [[ "$f" == *:* && "$f" != *:latest ]] || problems+=("$v must name a pinned tag or digest, not '$f'")
      docker image inspect "$f" >/dev/null 2>&1 || problems+=("$v image '$f' is not present on this machine (build it)")
    fi
  done

  # secrets: outside the repository, private directory, all present, origin certificate valid for the host
  dir="$(envval AGENTTRACE_SECRETS_DIR)"
  if [[ -n "$dir" ]]; then
    case "$(cd "$dir" 2>/dev/null && pwd -P)/" in "$(cd "$ROOT" && pwd -P)/"*) problems+=("the secrets directory is inside the repository");; esac
    [[ -d "$dir" && "$(perm "$dir")" == "700" ]] || problems+=("$dir must exist with mode 700")
    for f in postgres_password database_url oidc_client_secret tls_cert.pem tls_key.pem; do
      [[ -s "$dir/$f" ]] || problems+=("missing secret file $dir/$f")
    done
    if [[ -s "$dir/database_url" ]]; then
      grep -Eq '^postgresql\+psycopg://agenttrace:[^@]+@postgres:5432/agenttrace$' "$dir/database_url" \
        || problems+=("database_url must point at the pilot's own internal PostgreSQL (host 'postgres'), nothing else")
    fi
    if [[ -s "$dir/tls_cert.pem" && -n "$host" ]]; then
      openssl x509 -in "$dir/tls_cert.pem" -noout -checkhost "$host" 2>/dev/null | grep -q 'does match' \
        || problems+=("the origin certificate does not name $host (./scripts/pilot.sh origin-cert)")
      openssl x509 -in "$dir/tls_cert.pem" -noout -checkend 1209600 >/dev/null 2>&1 \
        || problems+=("the origin certificate expires within 14 days")
    fi
  fi

  if ((${#problems[@]})); then
    echo "pilot preflight FAILED:" >&2
    printf '  - %s\n' "${problems[@]}" >&2
    return 1
  fi
  echo "pilot preflight ok: project $p, $url, loopback port $(port)"
}

wait_healthy() {
  local st=""
  for _ in $(seq 1 120); do
    st=$(dc ps --format '{{.Service}}={{.Health}}' | sort | tr '\n' ' ')
    [[ "$st" == *"api=healthy"* && "$st" == *"web=healthy"* && "$st" == *"worker=healthy"* && "$st" == *"edge=healthy"* ]] && { echo "healthy: $st"; return 0; }
    sleep 2
  done
  echo "not healthy after 4 minutes: $st" >&2; return 1
}

case "${1:-}" in
  init) cmd_init ;;
  origin-cert) cmd_origin_cert ;;
  preflight) cmd_preflight ;;
  up) cmd_preflight && dc up -d --no-build && wait_healthy ;;
  stop) dc stop ;;                                   # keeps containers and volumes
  restart) shift; dc restart "$@" && wait_healthy ;;
  status) dc ps; curl -s -o /dev/null -w 'edge /api/ready: %{http_code}\n' -k "https://127.0.0.1:$(port)/api/ready" || true ;;
  logs) shift; dc logs --no-color --tail 200 "$@" ;;
  admin) shift; dc exec -T api python -m app.admin "$@" ;;
  compose) shift                                     # escape hatch for operators; never deletes volumes
    for a in "$@"; do [[ "$a" == "-v" || "$a" == "--volumes" || "$a" == "rm" ]] && die "refused: '$a' could delete pilot data (see OPERATIONS.md)"; done
    dc "$@" ;;
  *) sed -n '2,17p' "$0"; exit 2 ;;
esac
