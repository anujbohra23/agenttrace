#!/usr/bin/env bash
# One-time local setup: Python venv, frontend deps, PostgreSQL, migrations, retrieval models.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
PY="${PYTHON:-python3.12}"
command -v "$PY" >/dev/null || { echo "Python 3.12 is required (set PYTHON=...)"; exit 1; }
command -v docker >/dev/null || { echo "Docker is required for PostgreSQL"; exit 1; }
command -v node >/dev/null || { echo "Node.js 20+ is required"; exit 1; }

[ -f .env ] || cp .env.example .env
[ -d .venv ] || "$PY" -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -e "backend[dev]"

echo "Starting PostgreSQL…"
docker compose up -d --wait postgres

echo "Running migrations…"
(cd backend && PYTHONPATH="$ROOT/backend:$ROOT/examples" ../.venv/bin/alembic upgrade head)

echo "Downloading retrieval models (~180 MB, cached)…"
.venv/bin/python -c "from sentence_transformers import SentenceTransformer, CrossEncoder; SentenceTransformer('sentence-transformers/all-MiniLM-L6-v2'); CrossEncoder('cross-encoder/ms-marco-MiniLM-L-6-v2')"

echo "Installing frontend dependencies…"
(cd frontend && npm install --no-audit --no-fund)

if command -v ollama >/dev/null; then
  ollama list | grep -q "qwen2.5:7b-instruct" || echo "Tip: run 'ollama pull qwen2.5:7b-instruct' for real agent runs."
else
  echo "Ollama not found: history/evaluation views work, but agent runs will fail with provider_connection."
fi
echo "Done. Start the API with scripts/run_backend.sh and the UI with scripts/run_frontend.sh"
