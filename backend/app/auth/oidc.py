"""OpenID Connect relying party (S1.1), built on Authlib (OAuth 2.0 client, PKCE) and joserfc (JWS/JWT validation).

HTTP goes through httpx2, the client Authlib's httpx integration uses, so all provider traffic shares one client
implementation (and one test transport).

Nothing here implements cryptography: Authlib builds the authorization request (S256 PKCE) and performs the
authorization-code exchange; joserfc verifies the ID token's signature against the provider's JWKS and validates
its claims. This module adds the checks the OIDC specification requires of a relying party:

* discovery: the discovered ``issuer`` must equal the configured issuer exactly (mix-up protection);
* ID token: signature (asymmetric algorithms only: no ``none``, no HMAC with a public key), ``iss``, ``aud``
  (must contain our client id; with several audiences ``azp`` must be our client id), ``nonce`` (bound to the
  login attempt), ``exp``/``iat`` (60 s leeway) and ``sub``;
* ``auth_time`` (S1.3a), when present, must be a number not in the future; a re-authentication requires it;
* an unknown ``kid`` triggers one JWKS refresh (provider key rotation), never a fallback to an unverified token.
"""

from __future__ import annotations

import json
import ssl
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import certifi
import httpx2
from authlib.integrations.httpx_client import OAuth2Client
from joserfc import jwt
from joserfc.errors import InvalidKeyIdError, JoseError
from joserfc.jwk import KeySet

from app.core.config import Settings, get_settings, oidc_client_secret

ID_TOKEN_ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"]
CLOCK_LEEWAY_S = 60
_CACHE_TTL_S = 3600


class OIDCError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


@dataclass(frozen=True)
class ProviderMetadata:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str


class OIDCClient:
    def __init__(self, settings: Settings, transport: httpx2.BaseTransport | None = None) -> None:
        self.settings = settings
        self._transport = transport
        self._metadata: tuple[float, ProviderMetadata] | None = None
        self._jwks: tuple[float, KeySet] | None = None

    @property
    def redirect_uri(self) -> str:
        assert self.settings.public_url
        return self.settings.public_url.rstrip("/") + "/api/auth/callback"

    def _verify(self) -> ssl.SSLContext | bool:
        """S1.4: the provider's TLS is verified against the public CAs plus AGENTTRACE_OIDC_CA_FILE if set (a private
        enterprise CA, or the deployment smoke test's CA). Verification is never disabled."""
        ca = self.settings.oidc_ca_file
        if ca is None:
            return True
        ctx = ssl.create_default_context(cafile=certifi.where())
        ctx.load_verify_locations(cafile=str(ca))
        return ctx

    def _http(self) -> httpx2.Client:
        return httpx2.Client(transport=self._transport, timeout=10.0, follow_redirects=False, verify=self._verify())

    def _check_url(self, url: str, what: str) -> str:
        p = urlparse(url)
        local = self.settings.oidc_allow_insecure_localhost and p.hostname in {"localhost", "127.0.0.1", "::1"}
        if p.scheme != "https" and not (local and p.scheme == "http"):
            raise OIDCError("provider_misconfigured", f"the provider's {what} must use https")
        return url

    def metadata(self) -> ProviderMetadata:
        if self._metadata and time.monotonic() - self._metadata[0] < _CACHE_TTL_S:
            return self._metadata[1]
        issuer = (self.settings.oidc_issuer or "").rstrip("/")
        try:
            with self._http() as h:
                r = h.get(f"{issuer}/.well-known/openid-configuration")
            r.raise_for_status()
            doc = r.json()
        except (httpx2.HTTPError, ValueError) as exc:
            raise OIDCError("provider_unavailable", f"OIDC discovery failed: {type(exc).__name__}") from exc
        if doc.get("issuer") != self.settings.oidc_issuer and doc.get("issuer") != issuer:
            raise OIDCError("issuer_mismatch", "the provider's discovery document names a different issuer")
        try:
            md = ProviderMetadata(issuer=doc["issuer"],
                                  authorization_endpoint=self._check_url(doc["authorization_endpoint"], "authorization endpoint"),
                                  token_endpoint=self._check_url(doc["token_endpoint"], "token endpoint"),
                                  jwks_uri=self._check_url(doc["jwks_uri"], "JWKS URI"))
        except KeyError as exc:
            raise OIDCError("provider_misconfigured", f"discovery document lacks {exc.args[0]}") from exc
        self._metadata = (time.monotonic(), md)
        return md

    def jwks(self, *, refresh: bool = False) -> KeySet:
        if not refresh and self._jwks and time.monotonic() - self._jwks[0] < _CACHE_TTL_S:
            return self._jwks[1]
        try:
            with self._http() as h:
                r = h.get(self.metadata().jwks_uri)
            r.raise_for_status()
            keys = KeySet.import_key_set(r.json())
        except (httpx2.HTTPError, ValueError, JoseError) as exc:
            raise OIDCError("provider_unavailable", f"could not load the provider's signing keys: {type(exc).__name__}") from exc
        self._jwks = (time.monotonic(), keys)
        return keys

    def _oauth(self) -> OAuth2Client:
        return OAuth2Client(client_id=self.settings.oidc_client_id, client_secret=oidc_client_secret(self.settings),
                            scope=self.settings.oidc_scopes, redirect_uri=self.redirect_uri,
                            code_challenge_method="S256", token_endpoint_auth_method=self.settings.oidc_token_auth_method,
                            transport=self._transport, timeout=10.0, follow_redirects=False, verify=self._verify())

    def authorization_url(self, *, state: str, nonce: str, code_verifier: str, max_age: int | None = None) -> str:
        extra: dict[str, Any] = {}
        if max_age is not None:  # S1.3a re-authentication: the provider must authenticate the user again now
            extra = {"max_age": str(max_age), "prompt": "login"}
        if self.settings.oidc_request_auth_time:  # P4-C: OIDC Core 5.5 `claims`; some providers send auth_time only so
            extra["claims"] = json.dumps({"id_token": {"auth_time": {"essential": True}}}, separators=(",", ":"))
        with self._oauth() as c:
            url, _ = c.create_authorization_url(self.metadata().authorization_endpoint, state=state,
                                                code_verifier=code_verifier, nonce=nonce, **extra)
        return str(url)

    def exchange_code(self, *, code: str, code_verifier: str) -> dict[str, Any]:
        try:
            with self._oauth() as c:
                token = c.fetch_token(self.metadata().token_endpoint, grant_type="authorization_code", code=code,
                                      code_verifier=code_verifier)
        except OIDCError:
            raise
        except Exception as exc:  # Authlib raises OAuthError for provider errors, httpx errors for transport
            raise OIDCError("token_exchange_failed", f"the provider refused the authorization code ({type(exc).__name__})") from exc
        if not isinstance(token, dict) or not token.get("id_token"):
            raise OIDCError("token_exchange_failed", "the provider returned no ID token")
        return dict(token)

    def validate_id_token(self, id_token: str, *, nonce: str) -> dict[str, Any]:
        client_id = self.settings.oidc_client_id
        if not client_id:  # validate_auth_settings guarantees it in oidc mode
            raise OIDCError("provider_misconfigured", "no OIDC client id configured")

        def decode(keys: KeySet) -> Any:
            return jwt.decode(id_token, keys, algorithms=ID_TOKEN_ALGORITHMS)

        try:
            try:
                tok = decode(self.jwks())
            except InvalidKeyIdError:  # the provider may have rotated its keys: refresh once
                tok = decode(self.jwks(refresh=True))
            claims = dict(tok.claims)
            jwt.JWTClaimsRegistry(
                leeway=CLOCK_LEEWAY_S,
                iss={"essential": True, "value": self.metadata().issuer},
                aud={"essential": True, "value": client_id},
                nonce={"essential": True, "value": nonce},
                sub={"essential": True}, exp={"essential": True}, iat={"essential": True},
            ).validate(claims)
        except OIDCError:
            raise
        except JoseError as exc:
            raise OIDCError("invalid_id_token", f"ID token rejected: {exc.error}") from exc
        except ValueError as exc:
            raise OIDCError("invalid_id_token", "ID token is malformed") from exc
        aud = claims.get("aud")
        if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != client_id:
            raise OIDCError("invalid_id_token", "ID token has several audiences and is not authorized for this client")
        return claims


def auth_time_of(claims: dict[str, Any]) -> datetime | None:
    """S1.3a: the ID token's ``auth_time`` (when the provider actually authenticated the user) as UTC, or None when
    the provider did not send one. A malformed value, or one in the future beyond the clock leeway, is rejected."""
    raw = claims.get("auth_time")
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        raise OIDCError("invalid_id_token", "ID token auth_time is not a number")
    now = time.time()
    if raw > now + CLOCK_LEEWAY_S:
        raise OIDCError("invalid_id_token", "ID token auth_time is in the future")
    return datetime.fromtimestamp(min(float(raw), now), UTC)


_CLIENT: OIDCClient | None = None


def get_client() -> OIDCClient:
    """The process-wide relying party (metadata and keys are cached). Tests replace ``_CLIENT``."""
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = OIDCClient(get_settings())
    return _CLIENT
