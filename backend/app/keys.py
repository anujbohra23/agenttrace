"""API key administration (M1 PR 3): ``python -m app.keys ensure|revoke|list``.

``ensure`` provisions a key from a secret the operator generated (e.g. ``scripts/compose_secrets.sh``), so the raw
key never passes through the database or the logs: only its SHA-256 hash is stored, as for every key. It is
idempotent: the same name and secret is a no-op; a changed secret revokes the previous key of that name (rotation).

The Compose ``migrate`` service runs it to provision the key the web container's server-side proxy uses.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.ids import new_id
from app.db.models import ApiKey
from app.v3.auth import SCOPES, hash_key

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
    r = sub.add_parser("revoke")
    r.add_argument("--name", required=True)
    sub.add_parser("list")
    a = p.parse_args(argv)
    with session_scope(get_session_factory()) as s:
        if a.cmd == "ensure":
            try:
                result = ensure_key(s, a.name, [x.strip() for x in a.scopes.split(",") if x.strip()],
                                    read_secret(a.secret_file))
            except (ValueError, OSError) as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            print(f"key {a.name!r}: {result}")  # never prints the secret or its hash
        elif a.cmd == "revoke":
            print(f"revoked {revoke(s, a.name)} key(s) named {a.name!r}")
        else:
            for k in s.scalars(select(ApiKey).order_by(ApiKey.created_at)):
                print(f"{k.name}\t{','.join(k.scopes)}\t{'revoked' if k.revoked_at else 'active'}\t{k.created_at:%Y-%m-%d}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
