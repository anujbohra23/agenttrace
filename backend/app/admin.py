"""Deployment administration for oidc mode: ``python -m app.admin bootstrap | invite | disable-user | enable-user |
set-role | revoke-invitation | audit | list``.

S1.3a: every change goes through ``app.auth.admin_service`` (the same rules as the admin API, except the fresh
authentication requirement: shell access to the server already implies database access) and is audited as
``cli:<os user>``.

A dedicated deployment has exactly one organization and one workspace (shared multi-tenant SaaS is S2). Access is
granted by inviting a *verified* email with a role; the first sign-in with that email accepts the invitation.
"""

from __future__ import annotations

import argparse
import re
import sys
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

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


def _refused(exc: Any) -> AdminError:
    return AdminError(f"{exc.message} ({exc.code})")


def invite(s: Session, *, email: str, role: str, days: int = 7, actor: str | None = None,
           sources: list[str] | None = None) -> str:
    """S1.3a: through the shared, audited service. The CLI names the role explicitly, which is the confirmation an
    admin invitation needs."""
    from app.auth import admin_service as svc

    if role not in ROLES:
        raise AdminError(f"role must be one of {', '.join(ROLES)}")
    try:
        return str(svc.create_invitation(s, svc.Actor.for_cli(actor), email=email, role=role, days=days,
                                         confirm_admin=True, sources=sources)["id"])
    except svc.AdminRefused as exc:
        raise _refused(exc) from exc


def _user_id(s: Session, email: str | None, user_id: str | None) -> str:
    if user_id:
        return user_id
    u = s.scalar(select(User).where(User.email == (email or "").strip().lower()))
    if u is None:
        raise AdminError("no such user")
    return u.id


def disable_user(s: Session, *, email: str | None = None, user_id: str | None = None, actor: str | None = None) -> int:
    from app.auth import admin_service as svc

    try:
        return int(svc.disable_user(s, svc.Actor.for_cli(actor), user_id=_user_id(s, email, user_id))["sessions_revoked"])
    except svc.AdminRefused as exc:
        raise _refused(exc) from exc


def enable_user(s: Session, *, email: str | None = None, user_id: str | None = None, actor: str | None = None) -> None:
    from app.auth import admin_service as svc

    try:
        svc.enable_user(s, svc.Actor.for_cli(actor), user_id=_user_id(s, email, user_id))
    except svc.AdminRefused as exc:
        raise _refused(exc) from exc


def set_role(s: Session, *, role: str, email: str | None = None, user_id: str | None = None,
             actor: str | None = None) -> None:
    from app.auth import admin_service as svc

    try:
        svc.change_role(s, svc.Actor.for_cli(actor), user_id=_user_id(s, email, user_id), role=role, expected_role=None)
    except svc.AdminRefused as exc:
        raise _refused(exc) from exc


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
    i.add_argument("--sources", default=None, help="P4-C: comma-separated sources a non-admin member is limited to")
    ss = sub.add_parser("set-sources", help="replace a non-admin member's sources (P4-C)")
    ss.add_argument("--email")
    ss.add_argument("--user-id")
    ss.add_argument("--sources", required=True, help="comma-separated source names")
    d = sub.add_parser("disable-user", help="disable a user and revoke all their sessions")
    d.add_argument("--email")
    d.add_argument("--user-id")
    en = sub.add_parser("enable-user", help="re-enable a disabled user")
    en.add_argument("--email")
    en.add_argument("--user-id")
    sr = sub.add_parser("set-role", help="change a member's role (the last active admin is protected)")
    sr.add_argument("--email")
    sr.add_argument("--user-id")
    sr.add_argument("--role", required=True, choices=ROLES)
    ri = sub.add_parser("revoke-invitation", help="revoke a pending invitation")
    ri.add_argument("--id", required=True)
    au = sub.add_parser("audit", help="show the administrative audit log (newest first)")
    au.add_argument("--limit", type=int, default=50)
    sub.add_parser("list")
    a = p.parse_args(argv)
    try:
        with session_scope(get_session_factory()) as s:
            if a.cmd == "bootstrap":
                print(f"workspace {a.workspace!r}: {bootstrap(s, org_name=a.org, workspace_id=a.workspace, workspace_name=a.workspace_name or a.org)}")
            elif a.cmd == "invite":
                srcs = [x.strip() for x in a.sources.split(",") if x.strip()] if a.sources else None
                inv_id = invite(s, email=a.email, role=a.role, days=a.days, sources=srcs)
                print(f"invitation {inv_id} ({a.role}{', sources ' + ','.join(srcs) if srcs else ''}) for {a.email.lower()}")
            elif a.cmd == "set-sources":
                from app.auth import admin_service as svc

                try:
                    out = svc.set_member_sources(s, svc.Actor.for_cli(), user_id=_user_id(s, a.email, a.user_id),
                                                 sources=[x.strip() for x in a.sources.split(",") if x.strip()])
                except svc.AdminRefused as exc:
                    raise _refused(exc) from exc
                print(f"sources set to {','.join(out['sources'] or [])}")
            elif a.cmd == "disable-user":
                print(f"disabled; {disable_user(s, email=a.email, user_id=a.user_id)} session(s) revoked")
            elif a.cmd == "enable-user":
                enable_user(s, email=a.email, user_id=a.user_id)
                print("enabled")
            elif a.cmd == "set-role":
                set_role(s, role=a.role, email=a.email, user_id=a.user_id)
                print(f"role set to {a.role}")
            elif a.cmd == "revoke-invitation":
                from app.auth import admin_service as svc

                try:
                    svc.revoke_invitation(s, svc.Actor.for_cli(), invitation_id=a.id)
                except svc.AdminRefused as exc:
                    raise _refused(exc) from exc
                print(f"invitation {a.id} revoked")
            elif a.cmd == "audit":
                from app.db.models import AdminAuditEvent

                for e in s.scalars(select(AdminAuditEvent).order_by(AdminAuditEvent.at.desc()).limit(a.limit)):
                    print(f"{e.at:%Y-%m-%d %H:%M:%S}  {e.outcome:8} {e.action:22} {e.actor:40} "
                          f"{e.target_type or '-'}:{e.target_id or '-'}  {e.details}")
            else:
                for w in s.scalars(select(Workspace)):
                    print(f"workspace {w.id} ({w.name})")
                for m, u in s.execute(select(Membership, User).join(User, User.id == Membership.user_id)):
                    scope = (" sources=" + ",".join(m.allowed_sources)) if m.allowed_sources and m.role != "admin" else ""
                    print(f"  member {u.email or u.subject} role={m.role}{scope}{' DISABLED' if u.disabled_at else ''}")
                for inv in s.scalars(select(Invitation).where(Invitation.accepted_at.is_(None), Invitation.revoked_at.is_(None))):
                    scope = (" sources=" + ",".join(inv.allowed_sources)) if inv.allowed_sources else ""
                    print(f"  invitation {inv.id} {inv.email} role={inv.role}{scope} expires {inv.expires_at:%Y-%m-%d}")
    except AdminError as exc:
        _audit_cli_refusal(a.cmd, str(exc))
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


def _audit_cli_refusal(cmd: str, message: str) -> None:
    """A refused CLI change is audited too, in its own transaction (the refused change was rolled back)."""
    from app.auth import admin_service as svc
    from app.auth.audit import record_refusal
    from app.db.session import get_session_factory

    action = {"invite": "invitation.created", "disable-user": "user.disabled", "enable-user": "user.enabled",
              "set-role": "member.role_changed", "revoke-invitation": "invitation.revoked",
              "set-sources": "member.sources_changed"}.get(cmd)
    if action:
        code = message.rsplit("(", 1)[-1].rstrip(")") if message.endswith(")") else "refused"
        record_refusal(get_session_factory(), actor=svc.Actor.for_cli().name, action=action, code=code, message=message)


if __name__ == "__main__":
    sys.exit(main())
