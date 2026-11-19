#!/usr/bin/env bash
# Start a separate AgentTrace background worker (M1 PR 2).
#
# Use it with the API started without its in-process worker:
#   AGENTTRACE_WORKER_ENABLED=false ./scripts/run_backend.sh
#   ./scripts/run_worker.sh                      # both lanes
#   ./scripts/run_worker.sh --lanes batch        # e.g. a dedicated batch worker
#
# The worker does not run migrations: it refuses to start (exit 2) unless the database is at the migration head, so
# run ./scripts/run_backend.sh (which upgrades) or `alembic upgrade head` first. Ctrl-C / SIGTERM drains it.
# Heavy jobs: keep one batch worker on a 16 GB machine (see CLAUDE.md).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/backend"
export PYTHONPATH="$ROOT/backend:$ROOT/examples${PYTHONPATH:+:$PYTHONPATH}"
exec "$ROOT/.venv/bin/python" -m app.worker_main "$@"
