"""API key administration: ``python -m app.keys create | rotate | revoke | list | ensure``.

S1.2: ``create`` makes a source-bound key (types sdk / runner / service), printing the secret once; ``rotate`` issues a
new secret with the same bindings and lets the old one expire after a grace period; ``revoke`` is immediate. Keys
expire after ``key_default_expiry_days`` unless created with ``--no-expiry --reason`` (recorded, shown in listings).
``ensure`` (M1 PR 3) provisions the Compose development key from a secret file (a legacy, unbound key).

``ensure`` provisions a key from a secret the operator generated (e.g. ``scripts/compose_secrets.sh``), so the raw
key never passes through the database or the logs: only its SHA-256 hash is stored, as for every key. It is
idempotent: the same name and secret is a no-op; a changed secret revokes the previous key of that name (rotation).

The Compose ``migrate`` service runs it to provision the key the web container's server-side proxy uses.
"""

from __future__ import annotations

import argparse
import logging
import re
import secrets
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.db.models import ApiKey
from app.v3.auth import KEY_TYPE_SCOPES, SCOPES, hash_key

log = logging.getLogger(__name__)

MIN_SECRET_CHARS = 32


def read_secret(path: Path) -> str:
    raw = path.read_text().strip()
    if len(raw) < MIN_SECRET_CHARS or any(c.isspace() for c in raw):
        raise ValueError(f"secret in {path} must be at least {MIN_SECRET_CHARS} non-whitespace characters")
    return raw


def ensure_key(session: Session, name: str, scopes: list[str], raw: str) -> str:
    """Returns 'unchanged', 'created' or 'rotated'."""
    bad = set(scopes) - set(SCOPES)
    if bad or not scopes:
        raise ValueError(f"scopes must be a non-empty subset of {SCOPES}")
    if len(raw) < MIN_SECRET_CHARS:
        raise ValueError(f"secret must be at least {MIN_SECRET_CHARS} characters")
    h, wanted = hash_key(raw), sorted(set(scopes))
    active = list(session.scalars(select(ApiKey).where(ApiKey.name == name, ApiKey.revoked_at.is_(None))))
    if any(k.key_hash == h and sorted(k.scopes) == wanted for k in active):
        return "unchanged"
    for k in active:
        k.revoked_at = datetime.now(UTC)
    clash = session.scalar(select(ApiKey).where(ApiKey.key_hash == h))
    if clash is not None:  # same secret already used (revoked, other name or other scopes): never reuse it
        raise ValueError("this secret was already used for an API key; generate a new one")
    session.add(ApiKey(id=new_id(), name=name, key_hash=h, scopes=wanted))
    return "rotated" if active else "created"


# ---- S1.2 source-bound keys -----------------------------------------------------------------------------------

_NAME = re.compile(r"^[A-Za-z0-9_.:\-]{1,64}$")  # the same pattern the ingest contract uses for sources and agents


@dataclass(frozen=True)
class CreatedKey:
    key: ApiKey
    secret: str  # shown once; never stored


def _check_names(kind: str, names: list[str]) -> list[str]:
    from app.v3.ingest import is_reserved_source

    out = []
    for n in names:
        n = n.strip()
        if not _NAME.match(n):
            raise ValueError(f"invalid {kind} name {n!r}")
        if kind == "source" and is_reserved_source(n):
            raise ValueError(f"source name {n!r} is reserved for AgentTrace itself")
        out.append(n)
    if len(set(out)) != len(out):
        raise ValueError(f"duplicate {kind} names")
    return out


def create_key(session: Session, *, name: str, key_type: str, sources: list[str], agents: list[str] | None = None,
               scopes: list[str] | None = None, expires_days: int | None = None, no_expiry_reason: str | None = None,
               created_by: str = "admin-cli", rotated_from: str | None = None) -> CreatedKey:
    """A source-bound key. ``sdk``/``runner`` keys must name their sources; ``service`` keys never ingest. Keys
    expire (default ``key_default_expiry_days``) unless ``no_expiry_reason`` is given, which is stored and audited."""
    from app.core.config import get_settings

    if key_type not in ("sdk", "runner", "service"):
        raise ValueError("key type must be sdk, runner or service")
    if not _NAME.match(name):
        raise ValueError("invalid key name")
    ceiling = KEY_TYPE_SCOPES[key_type]
    defaults = {"sdk": {"ingest", "read_own"}, "runner": {"ingest", "read_own", "evaluate"}, "service": {"read"}}
    wanted = set(scopes) if scopes else defaults[key_type]
    if not wanted <= ceiling:
        raise ValueError(f"a {key_type} key may only hold {sorted(ceiling)}; got {sorted(wanted - ceiling)}")
    srcs = _check_names("source", sources)
    if key_type in ("sdk", "runner") and not srcs:
        raise ValueError(f"a {key_type} key must be bound to at least one source")
    if key_type == "service" and srcs:
        raise ValueError("a service key never ingests: do not bind sources")
    agts = _check_names("agent", agents) if agents else None
    if no_expiry_reason is not None and not no_expiry_reason.strip():
        raise ValueError("a non-expiring key needs a reason (it is recorded and shown in every listing)")
    now = datetime.now(UTC)
    expires = None if no_expiry_reason else now + timedelta(days=expires_days or get_settings().key_default_expiry_days)
    raw = "atk_" + secrets.token_urlsafe(32)
    k = ApiKey(id=new_id(), name=name, key_hash=hash_key(raw), scopes=sorted(wanted), key_type=key_type,
               allowed_sources=srcs if key_type != "service" else None, allowed_agents=agts, key_prefix=raw[:12],
               expires_at=expires, expiry_override=no_expiry_reason.strip() if no_expiry_reason else None,
               created_by=created_by[:64], rotated_from=rotated_from)
    session.add(k)
    session.flush()
    if no_expiry_reason:
        log.warning("non-expiring API key created", extra={"key_id": k.id, "key_name": name, "reason": no_expiry_reason})
    return CreatedKey(k, raw)


def _find(session: Session, ref: str) -> ApiKey:
    k = session.get(ApiKey, ref) or session.scalar(
        select(ApiKey).where(ApiKey.name == ref, ApiKey.revoked_at.is_(None)).order_by(ApiKey.created_at.desc()))
    if k is None:
        raise ValueError(f"no active key {ref!r}")
    return k


def rotate_key(session: Session, ref: str, *, grace_hours: float = 24, created_by: str = "admin-cli") -> CreatedKey:
    """A new key with the same type, scopes and bindings; the old one keeps working for ``grace_hours`` (so CI
    secrets can be switched), then expires."""
    old = _find(session, ref)
    if old.revoked_at is not None:
        raise ValueError("cannot rotate a revoked key")
    if (old.key_type or "legacy") == "legacy":
        raise ValueError("legacy keys cannot be rotated into bound keys; create a source-bound key instead")
    now = datetime.now(UTC)
    days = None
    if old.expires_at is not None:
        days = max(1, round((old.expires_at - old.created_at).total_seconds() / 86400))
    new = create_key(session, name=old.name, key_type=old.key_type, sources=list(old.allowed_sources or []),
                     agents=list(old.allowed_agents) if old.allowed_agents is not None else None,
                     scopes=list(old.scopes), expires_days=days, no_expiry_reason=old.expiry_override,
                     created_by=created_by, rotated_from=old.id)
    cutoff = now + timedelta(hours=grace_hours)
    old.expires_at = cutoff if old.expires_at is None or old.expires_at > cutoff else old.expires_at
    return new


def revoke_key(session: Session, ref: str) -> ApiKey:
    k = _find(session, ref)
    k.revoked_at = datetime.now(UTC)
    return k


def describe(k: ApiKey) -> str:
    now = datetime.now(UTC)
    state = ("revoked" if k.revoked_at else "expired" if k.expires_at and k.expires_at <= now else "active")
    expiry = f"expires {k.expires_at:%Y-%m-%d}" if k.expires_at else f"NON-EXPIRING ({k.expiry_override or 'legacy'})"
    sources = ",".join(k.allowed_sources) if k.allowed_sources is not None else "UNBOUND"
    agents = ",".join(k.allowed_agents) if k.allowed_agents is not None else "*"
    used = f"{k.last_used_at:%Y-%m-%d %H:%M}" if k.last_used_at else "never"
    return (f"{k.id}  {k.key_prefix or '-':12}  {k.name}  type={k.key_type or 'legacy'}  scopes={','.join(k.scopes)}  "
            f"sources={sources}  agents={agents}  {expiry}  last_used={used}  {state}")


def revoke(session: Session, name: str) -> int:
    rows = list(session.scalars(select(ApiKey).where(ApiKey.name == name, ApiKey.revoked_at.is_(None))))
    for k in rows:
        k.revoked_at = datetime.now(UTC)
    return len(rows)


def main(argv: list[str] | None = None) -> int:
    from app.db.session import get_session_factory, session_scope

    p = argparse.ArgumentParser(prog="python -m app.keys")
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("ensure", help="provision (or rotate) a named key from a secret file")
    e.add_argument("--name", required=True)
    e.add_argument("--scopes", required=True, help=f"comma-separated subset of {','.join(SCOPES)}")
    e.add_argument("--secret-file", required=True, type=Path)
    c = sub.add_parser("create", help="create a source-bound key; prints the secret once")
    c.add_argument("--name", required=True)
    c.add_argument("--type", required=True, choices=["sdk", "runner", "service"], dest="key_type")
    c.add_argument("--sources", default="", help="comma-separated source names this key may write")
    c.add_argument("--agents", default=None, help="optional comma-separated agent ids")
    c.add_argument("--scopes", default=None, help="default: ingest,read_own (sdk/runner) or read (service)")
    c.add_argument("--expires-days", type=int, default=None)
    c.add_argument("--no-expiry", action="store_true", help="requires --reason; recorded and shown in listings")
    c.add_argument("--reason", default=None)
    ro = sub.add_parser("rotate", help="new secret, same bindings; the old key expires after --grace-hours")
    ro.add_argument("--key", required=True, help="key id or name")
    ro.add_argument("--grace-hours", type=float, default=24)
    r = sub.add_parser("revoke", help="revoke now (by key id or name)")
    r.add_argument("--key", default=None)
    r.add_argument("--name", default=None, help="(legacy) revoke every active key with this name")
    sub.add_parser("list")
    a = p.parse_args(argv)

    from app.auth import admin_service as svc
    from app.auth import audit
    from app.auth.audit import record_refusal

    actor = svc.Actor.for_cli()

    def csv(v: str | None) -> list[str]:
        return [x.strip() for x in (v or "").split(",") if x.strip()]

    try:
        with session_scope(get_session_factory()) as s:
            if a.cmd == "ensure":
                result = ensure_key(s, a.name, csv(a.scopes), read_secret(a.secret_file))
                if result != "unchanged":  # S1.3a: provisioning the development key is audited too
                    k = s.scalar(select(ApiKey).where(ApiKey.name == a.name, ApiKey.revoked_at.is_(None)))
                    audit.record(s, actor=svc.Actor.for_cli("ensure").name,
                                 action="key.created" if result == "created" else "key.rotated",
                                 target_type="api_key", target_id=k.id if k else None,
                                 details={"name": a.name, "type": "legacy", "scopes": sorted(csv(a.scopes)),
                                          "provisioned_from": "secret file"})
                print(f"key {a.name!r}: {result}")  # never prints the secret or its hash
            elif a.cmd == "create":
                if a.no_expiry and not a.reason:
                    raise ValueError("--no-expiry requires --reason")
                res = svc.create_api_key(s, actor, name=a.name, key_type=a.key_type, sources=csv(a.sources),
                                       agents=csv(a.agents) if a.agents is not None else None,
                                       scopes=csv(a.scopes) or None, expires_days=a.expires_days,
                                       no_expiry_reason=a.reason if a.no_expiry else None)
                print(describe(s.get(ApiKey, res.key["id"])))  # type: ignore[arg-type]
                print(f"secret (shown once, store it now): {res.secret}")
            elif a.cmd == "rotate":
                res = svc.rotate_api_key(s, actor, key_id=_find(s, a.key).id, grace_hours=a.grace_hours)
                print(describe(s.get(ApiKey, res.key["id"])))  # type: ignore[arg-type]
                print(f"secret (shown once, store it now): {res.secret}")
                print(f"the previous key stops working after {a.grace_hours:g} h")
            elif a.cmd == "revoke":
                if a.key:
                    out = svc.revoke_api_key(s, actor, key_id=_find(s, a.key).id)
                    print(f"revoked {describe(s.get(ApiKey, out['id']))}")  # type: ignore[arg-type]
                elif a.name:
                    print(f"revoked {revoke(s, a.name)} key(s) named {a.name!r}")
                else:
                    raise ValueError("give --key (id or name)")
            else:
                for k in s.scalars(select(ApiKey).order_by(ApiKey.created_at)):
                    print(describe(k))  # never a secret or its hash
    except svc.AdminRefused as exc:
        record_refusal(get_session_factory(), actor=actor.name, action=exc.action, code=exc.code, message=exc.message,
                       target_type=exc.target_type, target_id=exc.target_id)
        print(f"error: {exc.message}", file=sys.stderr)
        return 2
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
