"""A fake OpenID Connect provider for tests (S1.1), plugged into httpx2 via MockTransport.

It behaves like a real provider: discovery, JWKS, authorization codes bound to the PKCE S256 challenge and the
client, client authentication at the token endpoint, and RS256-signed ID tokens (joserfc). Tests can tamper with any
single aspect (claims, signing key, algorithm, discovery issuer) to prove the relying party rejects it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx2 as httpx  # the HTTP client Authlib uses
from joserfc import jwt
from joserfc.jwk import RSAKey

ISSUER = "https://idp.test"
CLIENT_ID = "agenttrace-test"
CLIENT_SECRET = "s3cret-" + "x" * 24


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


@dataclass
class FakeIdP:
    issuer: str = ISSUER
    key: RSAKey = field(default_factory=lambda: RSAKey.generate_key(2048, parameters={"kid": "k1"}, private=True))
    discovery_issuer: str | None = None  # what discovery claims; defaults to issuer (tests set it to simulate mix-up)
    codes: dict[str, dict[str, Any]] = field(default_factory=dict)
    token_calls: int = 0
    fail_token_endpoint: bool = False
    omit_id_token: bool = False
    last_request: dict[str, str] = field(default_factory=dict)

    # ---- what a user does at the provider ----
    def authorize(self, authorization_url: str, *, sub: str = "user-1", email: str = "alice@example.com",
                  email_verified: bool = True, **claim_overrides: Any) -> tuple[str, str]:
        """Simulates the user signing in: returns (code, state) as the provider would put them on the callback."""
        q = {k: v[0] for k, v in parse_qs(urlparse(authorization_url).query).items()}
        assert q["response_type"] == "code" and q["client_id"] == CLIENT_ID
        assert q["code_challenge_method"] == "S256" and "openid" in q["scope"].split()
        code = secrets.token_urlsafe(16)
        self.codes[code] = {"challenge": q["code_challenge"], "redirect_uri": q["redirect_uri"], "nonce": q.get("nonce"),
                            "sub": sub, "email": email, "email_verified": email_verified, "overrides": claim_overrides}
        self.last_request = q  # S1.3a: tests assert max_age / prompt on re-authentication
        return code, q["state"]

    def id_token(self, c: dict[str, Any]) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {"iss": self.issuer, "aud": CLIENT_ID, "sub": c["sub"], "nonce": c["nonce"], "iat": now,
                                  "exp": now + 300, "email": c["email"], "email_verified": c["email_verified"],
                                  "name": "Alice Example", "auth_time": now}  # the user authenticated just now
        ov = dict(c["overrides"])
        signing_key = ov.pop("_signing_key", self.key)
        alg = ov.pop("_alg", "RS256")
        for k, v in ov.items():
            if v is None:
                claims.pop(k, None)
            else:
                claims[k] = v
        if alg == "none":
            header = _b64(json.dumps({"alg": "none", "kid": "k1"}).encode())
            return f"{header}.{_b64(json.dumps(claims).encode())}."
        return jwt.encode({"alg": alg, "kid": "k1"}, claims, signing_key)

    # ---- the provider's HTTP endpoints ----
    def handler(self, request: httpx.Request) -> httpx.Response:
        url, iss = str(request.url).split("?", 1)[0], self.issuer
        if url == f"{iss}/.well-known/openid-configuration":
            return httpx.Response(200, json={"issuer": self.discovery_issuer or iss, "authorization_endpoint": f"{iss}/authorize",
                                             "token_endpoint": f"{iss}/token", "jwks_uri": f"{iss}/jwks",
                                             "id_token_signing_alg_values_supported": ["RS256"]})
        if url == f"{iss}/jwks":
            return httpx.Response(200, json={"keys": [self.key.as_dict(private=False)]})
        if url == f"{iss}/token" and request.method == "POST":
            self.token_calls += 1
            if self.fail_token_endpoint:
                return httpx.Response(400, json={"error": "invalid_grant"})
            auth = request.headers.get("authorization", "")
            expected = "Basic " + base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
            if auth != expected:
                return httpx.Response(401, json={"error": "invalid_client"})
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            c = self.codes.pop(form.get("code", ""), None)  # single use
            if c is None or form.get("grant_type") != "authorization_code" or form.get("redirect_uri") != c["redirect_uri"]:
                return httpx.Response(400, json={"error": "invalid_grant"})
            if _b64(hashlib.sha256(form.get("code_verifier", "").encode()).digest()) != c["challenge"]:
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "PKCE verification failed"})
            body: dict[str, Any] = {"access_token": secrets.token_urlsafe(16), "token_type": "Bearer", "expires_in": 300}
            if not self.omit_id_token:
                body["id_token"] = self.id_token(c)
            return httpx.Response(200, json=body)
        return httpx.Response(404)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)
