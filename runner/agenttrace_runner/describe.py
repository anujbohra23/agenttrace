"""E6: describe an entrypoint registry without importing it into the supervisor.

    python -m agenttrace_runner.describe --registry MODULE:ATTR

Runs inside the agent container (no network, no relay, read-only code) and prints the registry's metadata as JSON:
names, versions, agent ids, sources, tool declarations, instrumentation, and whether the entrypoint has a parent-side
``prepare`` hook. The supervisor builds inert stubs from it, so in container mode it never executes agent code: not to
load the registry, not to score, not to prepare. Everything printed is agent-declared and validated by the supervisor.
"""

from __future__ import annotations

import argparse
import json
import sys


def main(argv: list[str] | None = None) -> int:
    from agenttrace_runner.isolation import install_egress_guard

    install_egress_guard()
    ap = argparse.ArgumentParser()
    ap.add_argument("--registry", required=True)
    a = ap.parse_args(argv)
    from agenttrace_runner.interface import load_registry

    out = []
    for name, ep in load_registry(a.registry).items():
        out.append({"name": name, "version": ep.version, "agent_id": ep.agent_id, "agent_version": ep.agent_version,
                    "display_name": ep.display_name, "source": ep.source, "run_name": ep.run_name,
                    "tools": [t.model_dump(mode="json") for t in ep.tools], "instrumentation": ep.instrumentation,
                    "has_prepare": ep.prepare is not None, "has_make_client": ep.make_client is not None,
                    "external": ep.external})
    sys.stdout.write("AGENTTRACE-REGISTRY " + json.dumps(out) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
