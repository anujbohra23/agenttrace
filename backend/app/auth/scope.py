"""P4-C: source-scoped members (the pilot's isolation between testers).

A membership may carry ``allowed_sources``: the member then reads and operates only on records owned by those sources.
With ``AGENTTRACE_MEMBER_ISOLATION=source`` every non-admin member must have sources assigned (fail closed).

Two layers, both required:

1. **Deny by default** (``app.v3.auth``): a scoped member's session is served only on the routes in ``ALLOWED``; every
   other route is refused (403 ``outside_member_scope``) before it runs, so a route that has not been made source-aware
   can never leak another source's records.
2. **Per-route filtering** (this module): each allowed route restricts its queries to the member's sources. A record
   of another source is answered exactly like one that does not exist (404, or absent from a list and its total).

Administrators are never scoped. API keys are unaffected (they have their own source binding, S1.2).
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import HTTPException

# (methods, path pattern) a scoped member may call. Keep in sync with the filtering in each route; the test
# tests/test_member_scope_p4c.py fails for any route that is listed here without being covered by the isolation matrix.
_ID = r"[0-9a-f]{32}"
_GET = frozenset({"GET", "HEAD"})
_POST = frozenset({"POST"})
ALLOWED: tuple[tuple[frozenset[str], re.Pattern[str]], ...] = tuple((m, re.compile(f"^{p}$")) for m, p in (
    # traces (workflow 1)
    (_GET, r"/api/traces"), (_GET, rf"/api/traces/{_ID}"), (_GET, rf"/api/traces/{_ID}/spans/[0-9a-f]{{16}}"),
    (_GET, rf"/api/v3/traces/{_ID}/events"), (_GET, rf"/api/v3/traces/{_ID}/findings"),
    (_GET, rf"/api/v3/traces/{_ID}/evaluation-runs"),
    (_GET, r"/api/v3/agents"), (_GET, r"/api/v3/agents/[A-Za-z0-9_.:-]{1,64}"),
    (_GET, r"/api/v3/onboarding/status"),
    # own-source keys (workflow 1)
    (_GET, r"/api/v3/member/sources"), (_GET | _POST, r"/api/v3/member/keys"),
    (_POST, rf"/api/v3/member/keys/{_ID}/(rotate|revoke)"),
    # datasets, suites, gates (workflow 2)
    (_GET | _POST, r"/api/v3/datasets"), (_GET, rf"/api/v3/datasets/{_ID}"),
    (_GET | _POST, rf"/api/v3/datasets/{_ID}/versions"), (_GET, rf"/api/v3/datasets/{_ID}/versions/[0-9]{{1,9}}"),
    (_GET, rf"/api/v3/datasets/{_ID}/role"),
    (_GET | _POST, r"/api/v3/(suites|gates)"), (_GET, rf"/api/v3/(suites|gates)/{_ID}"),
    (_GET | _POST, rf"/api/v3/(suites|gates)/{_ID}/versions"),
    (_GET, rf"/api/v3/(suites|gates)/{_ID}/versions/[0-9]{{1,9}}"),
    # evaluations, scores, verdicts, comparisons (workflow 2)
    (_GET, r"/api/v3/evaluations"), (_GET, rf"/api/v3/evaluations/{_ID}"), (_GET, rf"/api/v3/evaluations/{_ID}/runs"),
    (_GET | _POST, rf"/api/v3/evaluations/{_ID}/scores"), (_GET, rf"/api/v3/evaluations/{_ID}/scores/{_ID}"),
    (_GET, rf"/api/v3/evaluations/{_ID}/interventions"), (_GET, r"/api/v3/comparisons/preview"),
    (_GET | _POST, r"/api/v3/verdicts"), (_GET, rf"/api/v3/verdicts/{_ID}"), (_GET, rf"/api/v3/verdicts/{_ID}/cases"),
    # diagnoses, proposals, experiments, loops (workflow 3): reads, and requesting a diagnosis
    (_GET | _POST, r"/api/v3/agent-diagnoses"), (_GET, rf"/api/v3/agent-diagnoses/{_ID}"),
    (_GET, r"/api/v3/proposal-generations"), (_GET, rf"/api/v3/proposal-generations/{_ID}"),
    (_GET, r"/api/v3/proposals"), (_GET, rf"/api/v3/proposals/{_ID}"),
    (_GET, r"/api/v3/improvement-experiments"), (_GET, rf"/api/v3/improvement-experiments/{_ID}"),
    (_GET, r"/api/v3/improvement-loops"), (_GET, rf"/api/v3/improvement-loops/{_ID}"),
    # release readiness (workflow 4): reads only
    (_GET, r"/api/v3/heldout-validations"), (_GET, rf"/api/v3/heldout-validations/{_ID}"),
    (_GET, r"/api/v3/release-proposals"), (_GET, rf"/api/v3/release-proposals/{_ID}"),
    (_GET, r"/api/v3/agents/[A-Za-z0-9_.:-]{1,64}/configurations"),
    (_GET, r"/api/v3/released-configurations"), (_GET, rf"/api/v3/released-configurations/{_ID}/signals"),
))


def path_allowed(method: str, path: str) -> bool:
    if method == "OPTIONS":
        return True
    return any(method in methods and rx.match(path) for methods, rx in ALLOWED)


def scope_member(request: Any, principal: dict[str, Any], sources: Any, isolation: str) -> dict[str, Any]:
    """A signed-in person's principal, limited to their sources (P4-C). Fail closed: with isolation "source" a
    non-admin without sources is refused; a scoped member is refused on every route outside ``ALLOWED``."""
    if sources is None:
        if principal.get("role") != "admin" and isolation == "source":
            raise HTTPException(403, detail={"code": "no_sources_assigned",
                                             "message": "no sources are assigned to your account yet; ask an admin"})
        return principal
    if not path_allowed(request.method, request.url.path):
        raise HTTPException(403, detail={"code": "outside_member_scope",
                                         "message": "this is not available to members limited to their own sources"})
    return {**principal, "member_sources": list(sources)}


def member_sources(auth: dict[str, Any] | None) -> list[str] | None:
    """The sources a scoped member may see, or None when the caller is not a scoped member (admins, keys, local)."""
    if not auth:
        return None
    ms = auth.get("member_sources")
    return list(ms) if ms is not None else None


def source_visible(auth: dict[str, Any] | None, source: str | None) -> bool:
    ms = member_sources(auth)
    return ms is None or (source is not None and source in ms)


def restrict(q: Any, auth: dict[str, Any] | None, column: Any) -> Any:
    """``q`` limited to the member's sources (unchanged for everyone else). Used for pages *and* their totals."""
    ms = member_sources(auth)
    return q if ms is None else q.where(column.in_(ms))


def require_source(auth: dict[str, Any] | None, source: str | None, what: str = "record") -> None:
    """For writes naming a source: refuse (403) when it is outside the member's assigned sources. This discloses
    nothing: the member knows which sources they were assigned (``GET /api/v3/member/sources``)."""
    if not source_visible(auth, source):
        raise HTTPException(403, detail={"code": "source_not_assigned",
                                         "message": f"this {what} names a source you are not assigned"})


def auth_of(request: Any) -> dict[str, Any]:
    return getattr(request.state, "auth", None) or {}
