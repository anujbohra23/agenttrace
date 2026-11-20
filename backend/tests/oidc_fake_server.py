"""Serve tests/oidc_fake.FakeIdP over real HTTP for live browser checks (S1.1): ``python -m tests.oidc_fake_server PORT``.

/authorize auto-approves (as if the user signed in as alice@example.com) and redirects back to the relying party's
redirect_uri with the code and state. Test tooling only; never part of a deployment.
"""

from __future__ import annotations

import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import httpx2

from tests.oidc_fake import FakeIdP


def serve(port: int) -> None:
    idp = FakeIdP(issuer=f"http://127.0.0.1:{port}")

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
                code, state = idp.authorize(f"{idp.issuer}{self.path}")
                self.send_response(302)
                self.send_header("location", f"{q['redirect_uri']}?{urlencode({'code': code, 'state': state})}")
                self.send_header("content-length", "0")
                self.end_headers()
                return
            self._send(idp.handler(httpx2.Request("GET", f"{idp.issuer}{self.path}")))

        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers.get("content-length") or 0))
            self._send(idp.handler(httpx2.Request("POST", f"{idp.issuer}{self.path}", content=body,
                                                  headers={k: v for k, v in self.headers.items()})))

        def log_message(self, *a: object) -> None:
            pass

    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()


if __name__ == "__main__":
    serve(int(sys.argv[1]))
