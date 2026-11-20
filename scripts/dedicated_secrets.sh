#!/usr/bin/env bash
# Generate the database secrets of a dedicated deployment (S1.4). Never overwrites, never prints a secret.
#
#   ./scripts/dedicated_secrets.sh /srv/agenttrace/secrets
#
# Creates (when missing): postgres_password (32 random bytes, hex) and database_url (the URL the API, worker and
# migrations use). You add the other three yourself (see docs/deploy/dedicated.md):
#   oidc_client_secret   your identity provider's client secret for this application
#   tls_cert.pem         the certificate chain for AGENTTRACE_PUBLIC_HOST
#   tls_key.pem          its private key
#
# The directory is 0700 (only you can enter it on the host). Files are 0644 because non-swarm Compose bind-mounts
# secret files with their host permissions and the non-root container users must read them; protect the directory.
set -euo pipefail
DIR="${1:?usage: dedicated_secrets.sh <secrets directory>}"
mkdir -p "$DIR"
chmod 700 "$DIR"
umask 022
if [[ ! -s "$DIR/postgres_password" ]]; then
  od -An -tx1 -N32 /dev/urandom | tr -d ' \n' > "$DIR/postgres_password.tmp"
  mv "$DIR/postgres_password.tmp" "$DIR/postgres_password"
  echo "wrote $DIR/postgres_password"
else
  echo "kept $DIR/postgres_password"
fi
if [[ ! -s "$DIR/database_url" ]]; then
  printf 'postgresql+psycopg://agenttrace:%s@postgres:5432/agenttrace' "$(cat "$DIR/postgres_password")" > "$DIR/database_url.tmp"
  mv "$DIR/database_url.tmp" "$DIR/database_url"
  echo "wrote $DIR/database_url"
else
  echo "kept $DIR/database_url"
fi
chmod 644 "$DIR/postgres_password" "$DIR/database_url"
for f in oidc_client_secret tls_cert.pem tls_key.pem; do
  [[ -s "$DIR/$f" ]] && echo "found $DIR/$f" || echo "missing $DIR/$f: add it before starting (see docs/deploy/dedicated.md)"
done
