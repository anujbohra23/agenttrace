#!/usr/bin/env bash
# Run the external, unmodified LangGraph ReAct agent (langchain-ai/react-agent @ d3b77136) under AgentTrace:
# one normal run and one run with a deliberately injected Tavily HTTP 500 (local fixture). Observation only.
# Needs: the AgentTrace API on :8000 (./scripts/run_backend.sh) and Ollama with qwen2.5:7b-instruct.
set -euo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python
"$PY" -c "import langchain, langchain_tavily, langchain_ollama" 2>/dev/null || {
  echo "installing pinned dependencies from examples/external_react_agent/requirements.txt"
  .venv/bin/pip install -q -r examples/external_react_agent/requirements.txt; }
export PYTHONPATH=sdk:examples
mode="${1:-both}"
if [ "$mode" = "ok" ] || [ "$mode" = "both" ]; then "$PY" -m external_react_agent.run --mode ok; fi
if [ "$mode" = "http_500" ] || [ "$mode" = "both" ]; then echo; "$PY" -m external_react_agent.run --mode http_500; fi
