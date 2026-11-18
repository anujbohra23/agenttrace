"""agenttrace-runner: execute an agent on evaluation cases, one subprocess per case, with virtualized tools.

Isolation is DEVELOPMENT-ONLY (see ``agenttrace_runner.isolation``): subprocess execution and the development
network guard are not production-grade sandboxing.
The runner never imports the AgentTrace backend; it talks to AgentTrace only through the SDK and the HTTP API.
"""

__version__ = "0.1.0"
RUNNER_VERSION = f"agenttrace-runner/{__version__}"
