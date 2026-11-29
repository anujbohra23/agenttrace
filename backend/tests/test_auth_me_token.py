"""Token mode: GET /api/auth/me reports the presented key's UI scopes (display only), so the UI can disable what the
key would be refused. It must authorize nothing, have no side effects, and treat bad keys as unauthenticated."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app import keys as key_admin
from app.core.config import get_settings
from app.db.models import ApiKey
from app.db.session import session_scope
from app.main import create_app
from app.v3.auth import create_key


def bearer(k: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {k}"}


def test_me_reports_the_presented_keys_scopes_for_display_only(factory, migrated, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "auth_mode", "token")
    with session_scope(factory) as s:
        viewer = key_admin.create_key(s, name="ui-read", key_type="service", sources=[], scopes=["read"]).secret
        full = key_admin.create_key(s, name="ui-full", key_type="service", sources=[],
                                    scopes=["read", "operate", "approve"]).secret
        runner = key_admin.create_key(s, name="ui-runner", key_type="runner", sources=["src"]).secret
        legacy = create_key(s, "ui-legacy", ["read", "ingest", "approve"])
        revoked = key_admin.create_key(s, name="ui-revoked", key_type="service", sources=[], scopes=["read"]).secret
        expired = key_admin.create_key(s, name="ui-expired", key_type="service", sources=[], scopes=["read"]).secret
    with session_scope(factory) as s:
        key_admin.revoke_key(s, "ui-revoked")
        s.execute(update(ApiKey).where(ApiKey.name == "ui-expired")
                  .values(expires_at=datetime.now(UTC) - timedelta(minutes=1)))
        s.execute(update(ApiKey).values(last_used_at=None))
    with TestClient(create_app(start_worker=False, warm=False, database_url=migrated)) as c:
        def me(h: dict[str, str] | None = None) -> dict:
            r = c.get("/api/auth/me", headers=h or {})
            assert r.status_code == 200
            return r.json()

        m = me(bearer(viewer))
        assert (m["mode"], m["authenticated"], m["principal"], m["scopes"]) == ("token", True, "key:ui-read", ["read"])
        assert m["can_admin"] is False and m["user"] is None and m["role"] is None
        assert me(bearer(full))["scopes"] == ["approve", "operate", "read"]
        assert me(bearer(legacy))["scopes"] == ["approve", "read"]  # ingest is not a UI scope
        assert me(bearer(runner))["scopes"] == []  # evaluate/ingest/read_own: nothing the UI offers
        for bad in ({}, bearer(revoked), bearer(expired), bearer("atk_" + "x" * 40), {"Authorization": "Basic abc"}):
            m = me(bad)
            assert (m["authenticated"], m["principal"], m["scopes"]) == (False, None, [])

        # display only: the read-only key is still refused an approval, and /me touched nothing
        r = c.post(f"/api/v3/improvement-experiments/{'0' * 32}/approve", json={}, headers=bearer(viewer))
        assert r.status_code == 403
    with session_scope(factory) as s:
        used = {k.name: k.last_used_at for k in s.scalars(select(ApiKey))}
    assert used["ui-full"] is None and used["ui-legacy"] is None and used["ui-runner"] is None
