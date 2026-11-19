"""Container health check for a separate worker (M1 PR 3): ``python -m app.worker_health``.

Healthy when the heartbeat file (``AGENTTRACE_WORKER_HEARTBEAT_FILE``) was touched within ``job_lease_s / 2``. The
worker touches it at start and on every heartbeat (every ``job_lease_s / 3``), so a stopped or wedged heartbeat makes
the container unhealthy. No database access: a database outage is reported by readiness, not by restarting workers.
"""

from __future__ import annotations

import sys
import time

from app.core.config import get_settings


def main() -> int:
    s = get_settings()
    path = s.worker_heartbeat_file
    if path is None:
        print("AGENTTRACE_WORKER_HEARTBEAT_FILE is not set", file=sys.stderr)
        return 2
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        print(f"no heartbeat file at {path}", file=sys.stderr)
        return 1
    limit = max(5.0, s.job_lease_s / 2)
    if age > limit:
        print(f"heartbeat is {age:.0f}s old (limit {limit:.0f}s)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
