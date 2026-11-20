"""Deployment administration for oidc mode (S1.1): ``python -m app.admin bootstrap | invite | disable-user | list``.

A dedicated deployment has exactly one organization and one workspace (shared multi-tenant SaaS is S2). Access is
granted by inviting a *verified* email with a role; the first sign-in with that email accepts the invitation.
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.sessions import revoke_user_sessions
from app.core.ids import new_id
from app.db.models import Invitation, Membership, Organization, User, Workspace
from app.v3.auth import ROLES

_SLUG = re.compile(r"^[a-z][a-z0-9-]{1,62}$")


class AdminError(Exception):
    pass


def bootstrap(s: Session, *, org_name: str, workspace_id: str, workspace_name: str) -> str:
    """Idempotent for the same workspace; refuses a second workspace (one per deployment until S2)."""
    if not _SLUG.match(workspace_id):
        raise AdminError("workspace id must be a lowercase slug (letters, digits, dashes)")
    existing = list(s.scalars(select(Workspace)))
    if existing:
        if [w.id for w in existing] == [workspace_id]:
            return "unchanged"
        raise AdminError(f"this deployment already has workspace {existing[0].id!r}; one workspace per deployment")
    org = Organization(id=new_id(), name=org_name[:200])
    s.add(org)
    s.flush()
    s.add(Workspace(id=workspace_id, org_id=org.id, name=workspace_name[:200], settings={}))
    return "created"


def invite(s: Session, *, email: str, role: str, days: int = 7, actor: str = "admin-cli") -> str:
    if role not in ROLES:
        raise AdminError(f"role must be one of {', '.join(ROLES)}")
    if "@" not in email or len(email) > 320:
        raise AdminError("invalid email")
    ws = s.scalar(select(Workspace).order_by(Workspace.created_at))
    if ws is None:
        raise AdminError("run bootstrap first")
    inv = Invitation(id=new_id(), workspace_id=ws.id, email=email.strip().lower(), role=role, created_by=actor,
                     expires_at=datetime.now(UTC) + timedelta(days=days))
    s.add(inv)
    return inv.id


def disable_user(s: Session, *, email: str | None = None, user_id: str | None = None) -> int:
    q = select(User).where(User.id == user_id) if user_id else select(User).where(User.email == (email or "").lower())
    users = list(s.scalars(q))
    if not users:
        raise AdminError("no such user")
    revoked = 0
    for u in users:
        u.disabled_at = datetime.now(UTC)
        revoked += revoke_user_sessions(s, u.id, "user_disabled")
    return revoked


def main(argv: list[str] | None = None) -> int:
    from app.db.session import get_session_factory, session_scope

    p = argparse.ArgumentParser(prog="python -m app.admin")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bootstrap", help="create this deployment's organization and workspace")
    b.add_argument("--org", required=True)
    b.add_argument("--workspace", required=True, help="slug, e.g. acme")
    b.add_argument("--workspace-name", default=None)
    i = sub.add_parser("invite", help="grant a role to the first sign-in with this verified email")
    i.add_argument("--email", required=True)
    i.add_argument("--role", required=True, choices=ROLES)
    i.add_argument("--days", type=int, default=7)
    d = sub.add_parser("disable-user", help="disable a user and revoke all their sessions")
    d.add_argument("--email")
    d.add_argument("--user-id")
    sub.add_parser("list")
    a = p.parse_args(argv)
    try:
        with session_scope(get_session_factory()) as s:
            if a.cmd == "bootstrap":
                print(f"workspace {a.workspace!r}: {bootstrap(s, org_name=a.org, workspace_id=a.workspace, workspace_name=a.workspace_name or a.org)}")
            elif a.cmd == "invite":
                print(f"invitation {invite(s, email=a.email, role=a.role, days=a.days)} ({a.role}) for {a.email.lower()}")
            elif a.cmd == "disable-user":
                print(f"disabled; {disable_user(s, email=a.email, user_id=a.user_id)} session(s) revoked")
            else:
                for w in s.scalars(select(Workspace)):
                    print(f"workspace {w.id} ({w.name})")
                for m, u in s.execute(select(Membership, User).join(User, User.id == Membership.user_id)):
                    print(f"  member {u.email or u.subject} role={m.role}{' DISABLED' if u.disabled_at else ''}")
                for inv in s.scalars(select(Invitation).where(Invitation.accepted_at.is_(None), Invitation.revoked_at.is_(None))):
                    print(f"  invitation {inv.email} role={inv.role} expires {inv.expires_at:%Y-%m-%d}")
    except AdminError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
