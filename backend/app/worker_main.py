"""Separate background worker process (M1 PR 2): ``python -m app.worker_main [--lanes interactive,batch]``.

Run it with the API started as ``AGENTTRACE_WORKER_ENABLED=false`` (see ``scripts/run_worker.sh``). Running it next to
an in-process worker is also safe: claims are exclusive (``FOR UPDATE SKIP LOCKED``).

Startup refuses (exit code 2) when the database schema is not at the head revision shipped with this code, and
(exit code 3) when the database is unreachable. SIGTERM/SIGINT drain the worker; a second signal exits at once
(leases then expire normally). Exit code 1 means jobs ignored cancellation and the process ended with them running.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
from types import FrameType

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.migrations import schema_status
from app.db.session import check_database, get_engine, get_session_factory

log = logging.getLogger("app.worker_main")

EXIT_OK, EXIT_HUNG, EXIT_SCHEMA, EXIT_DATABASE, EXIT_CONFIG, EXIT_FORCED = 0, 1, 2, 3, 4, 130


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m app.worker_main", description="AgentTrace background worker")
    p.add_argument("--lanes", default="interactive,batch", help="comma-separated: interactive, batch")
    p.add_argument("--concurrency", type=int, default=None, help="threads per lane (default AGENTTRACE_WORKER_CONCURRENCY)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    configure_logging(settings.log_level)
    from app.core.config import validate_auth_settings, validate_deployment_settings

    try:  # the same startup guards as the API (S1.1, S1.4)
        validate_auth_settings(settings)
        validate_deployment_settings(settings)
    except RuntimeError as exc:
        log.error("refusing to start: %s", exc)
        print(f"agenttrace worker refused to start: {exc}", file=sys.stderr, flush=True)
        return EXIT_CONFIG
    lanes = tuple(x.strip() for x in args.lanes.split(",") if x.strip())
    engine = get_engine()
    try:
        check_database(engine)
    except Exception as exc:
        log.error("database unreachable; worker not started", extra={"error": str(exc)[:300]})
        return EXIT_DATABASE
    status = schema_status(engine)
    if not status["ok"]:
        log.error("database schema is not at this code's migration head; worker not started", extra=status)
        return EXIT_SCHEMA

    from app.main import build_worker

    stop = threading.Event()
    signals = {"count": 0}

    def on_signal(signum: int, _frame: FrameType | None) -> None:
        signals["count"] += 1
        if signals["count"] > 1:
            log.error("second signal: exiting immediately; leases of running jobs expire normally")
            logging.shutdown()
            os._exit(EXIT_FORCED)
        log.info("shutdown requested", extra={"signal": signal.Signals(signum).name})
        stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    worker = build_worker(get_session_factory(engine), lanes=lanes, concurrency=args.concurrency, mode="separate",
                          on_hung=lambda _jobs: stop.set())
    worker.start()
    print(f"agenttrace worker ready {worker.worker_id}", flush=True)  # readiness line for scripts and tests
    while not stop.wait(1.0):
        pass
    report = worker.stop()
    if not report.clean:
        log.error("exiting with hung jobs; they are recovered after their leases expire", extra={"jobs": report.hung})
        logging.shutdown()
        os._exit(EXIT_HUNG)  # hung threads must not keep the process (and their writes) alive
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
