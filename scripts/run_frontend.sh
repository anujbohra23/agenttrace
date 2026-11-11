#!/usr/bin/env bash
# Start the Next.js UI on :3000 (proxies /api to the backend on :8000).
set -euo pipefail
cd "$(dirname "$0")/../frontend"
exec npm run dev -- --port "${PORT:-3000}"
