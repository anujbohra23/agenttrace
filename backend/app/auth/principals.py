"""Who is answerable for an action, for the independent-approval rules (I2 review, I3/I4 experiment approval, I5).

Principals are strings: ``user:<id>`` for a signed-in person, ``key:<name>`` for an API key, ``local-user`` in local
mode. Comparing those strings alone lets one person act as two principals: an administrator creates a service key in
the admin UI (recorded as ``created_by = user:<id>``), creates an experiment with it, then approves that experiment as
themselves. ``responsible_people`` closes that: an API key also stands for the signed-in administrator who created it.

Keys created from a shell (``created_by = cli:<os user>``, or unknown for keys made before S1.3a) have no recorded
person: they are only themselves. That keeps local development (token mode, keys from the CLI) as it was.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import ApiKey


def responsible_people(s: Session, actor: str) -> set[str]:
    """The actor itself, plus, for an API key, every signed-in user recorded as having created a key with that name
    (names are not unique, so every match counts: a conservative answer can only refuse more)."""
    out = {actor[:64]}
    if actor.startswith("key:"):
        prefix = actor[4:]
        for name, created_by in s.execute(select(ApiKey.name, ApiKey.created_by).where(ApiKey.name.startswith(prefix))):
            if f"key:{name}"[:64] == actor[:64] and created_by and str(created_by).startswith("user:"):
                out.add(str(created_by)[:64])
    return out


def same_person(s: Session, a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return bool(responsible_people(s, a) & responsible_people(s, b))


def review_authorization(s: Session, requested_by: str | None, reviewed_by: str | None) -> dict[str, str | None]:
    """W3: how independent a recorded review was, derived at read time from the recorded principals (never stored,
    never rewriting the review). Conservative: two different principal strings are only called independent when both
    resolve to recorded signed-in people who do not overlap; otherwise the reviewer's independence is "unverified".

    * ``not_reviewed``: no review recorded;
    * ``unknown``: the requester or reviewer principal was not recorded;
    * ``self_review``: the same person (``same_person``): possible only outside oidc mode, a development exception;
    * ``independent``: different recorded people;
    * ``unverified``: different principals, but at least one (a key made from a shell, ``local-user``) has no
      recorded person, so it could be the same human."""
    if not reviewed_by:
        return {"status": "not_reviewed", "requested_by": requested_by, "reviewed_by": None, "basis": None}
    if not requested_by:
        return {"status": "unknown", "requested_by": None, "reviewed_by": reviewed_by,
                "basis": "the requester was not recorded"}
    a, b = responsible_people(s, requested_by), responsible_people(s, reviewed_by)
    if a & b:
        return {"status": "self_review", "requested_by": requested_by, "reviewed_by": reviewed_by,
                "basis": "reviewed by the principal that requested it (allowed only outside oidc mode: a development "
                         "exception, not an independent review)"}
    people = lambda x: {p for p in x if p.startswith("user:")}  # noqa: E731
    if people(a) and people(b):
        return {"status": "independent", "requested_by": requested_by, "reviewed_by": reviewed_by,
                "basis": "different recorded people"}
    return {"status": "unverified", "requested_by": requested_by, "reviewed_by": reviewed_by,
            "basis": "different principals, but at least one has no recorded person (for example a key created from a "
                     "shell), so independence is not verified"}
