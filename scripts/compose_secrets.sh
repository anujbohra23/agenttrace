#!/usr/bin/env bash
# Generate the Docker Compose secrets (M1 PR 3). Development only.
#
#   ./scripts/compose_secrets.sh            create missing secrets (never overwrites)
#   ./scripts/compose_secrets.sh --rotate   replace the web proxy key (migrate re-provisions it; the old key is revoked)
#
# Secrets live in $AGENTTRACE_SECRETS_DIR (default ./.secrets, gitignored). The directory is 0700 so only you can
# enter it on the host; the file inside is 0644 because non-swarm Compose bind-mounts secret files with their host
# permissions and the non-root container users must be able to read them.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIR="${AGENTTRACE_SECRETS_DIR:-$ROOT/.secrets}"
mkdir -p "$DIR"
chmod 700 "$DIR"
key="$DIR/web_api_key"
if [[ -s "$key" && "${1:-}" != "--rotate" ]]; then
  echo "kept existing $key"
else
  umask 022
  printf 'atk_web_%s\n' "$(od -An -tx1 -N32 /dev/urandom | tr -d ' \n')" > "$key.tmp"
  mv "$key.tmp" "$key"
  chmod 644 "$key"
  echo "wrote $key (64 hex characters of entropy; never printed)"
fi
