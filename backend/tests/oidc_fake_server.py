"""Serve tests/oidc_fake.FakeIdP over real HTTP for live browser checks (S1.1): ``python -m tests.oidc_fake_server PORT``.

/authorize auto-approves (as if the user signed in as alice@example.com) and redirects back to the relying party's
redirect_uri with the code and state. Test tooling only; never part of a deployment.

S1.3b: ``POST /_test/identity {"email": ..., "sub"?: ..., "auth_time_offset_s"?: ...}`` chooses who signs in next
(browser tests sign in as several people). ``--tls CERT KEY`` serves HTTPS (S1.4 deployment smoke test).
"""

from __future__ import annotations

import json
import ssl
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import httpx2

from tests.oidc_fake import FakeIdP


def serve(port: int, *, issuer: str | None = None, tls: tuple[str, str] | None = None, host: str = "127.0.0.1") -> None:
    idp = FakeIdP(issuer=issuer or f"http://127.0.0.1:{port}")
    who: dict[str, object] = {"email": "alice@example.com", "sub": "user-1", "auth_time_offset_s": 0}

    class H(BaseHTTPRequestHandler):
        def _send(self, r: httpx2.Response) -> None:
            self.send_response(r.status_code)
            for k, v in r.headers.items():
                if k.lower() not in ("content-length", "transfer-encoding", "connection"):
                    self.send_header(k, v)
            self.send_header("content-length", str(len(r.content)))
            self.end_headers()
            self.wfile.write(r.content)

        def do_GET(self) -> None:
            if self.path.startswith("/authorize"):
                q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
                email = str(who["email"])
                code, state = idp.authorize(f"{idp.issuer}{self.path}", sub=str(who["sub"]), email=email,
                                            auth_time=int(time.time()) - int(who["auth_time_offset_s"]))  # type: ignore[call-overload]
                self.send_response(302)
                self.send_header("location", f"{q['redirect_uri']}?{urlencode({'code': code, 'state': state})}")
                self.send_header("content-length", "0")
                self.end_headers()
                return
            self._send(idp.handler(httpx2.Request("GET", f"{idp.issuer}{self.path}")))

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("content-length") or 0))
            if self.path == "/_test/identity":
                data = json.loads(body or b"{}")
                who.update(email=data["email"], sub=data.get("sub") or f"sub-{data['email']}",
                           auth_time_offset_s=int(data.get("auth_time_offset_s", 0)))
                self.send_response(204)
                self.send_header("content-length", "0")
                self.end_headers()
                return
            self._send(idp.handler(httpx2.Request("POST", f"{idp.issuer}{self.path}", content=body,
                                                  headers={k: v for k, v in self.headers.items()})))

        def log_message(self, *a: object) -> None:
            pass

    server = ThreadingHTTPServer((host, port), H)
    if tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(*tls)
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


if __name__ == "__main__":
    args = sys.argv[1:]
    tls_files = None
    if "--tls" in args:
        i = args.index("--tls")
        tls_files = (args[i + 1], args[i + 2])
        del args[i:i + 3]
    iss = None
    if "--issuer" in args:
        i = args.index("--issuer")
        iss = args[i + 1]
        del args[i:i + 2]
    bind = "127.0.0.1"
    if "--host" in args:
        i = args.index("--host")
        bind = args[i + 1]
        del args[i:i + 2]
    serve(int(args[0]), issuer=iss, tls=tls_files, host=bind)
