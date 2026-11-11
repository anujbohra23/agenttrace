#!/usr/bin/env bash
# Start the AgentTrace API (with its in-process background worker) on :8000.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/backend"
export PYTHONPATH="$ROOT/backend:$ROOT/examples${PYTHONPATH:+:$PYTHONPATH}"
"$ROOT/.venv/bin/alembic" upgrade head
exec "$ROOT/.venv/bin/uvicorn" app.main:app --host 127.0.0.1 --port "${PORT:-8000}" "$@"
