// @vitest-environment node
// M1 PR 3 security regression tests for the server-side API proxy.
import { mkdtempSync, readdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { describe, expect, it, vi } from "vitest";

import { MAX_BODY_BYTES, authCookieHeader, proxyToApi, serverApiKey } from "@/lib/server/apiProxy";

const KEY = "atk_test_" + "k".repeat(40);

function keyFile(content = KEY): string {
  const dir = mkdtempSync(path.join(tmpdir(), "at-proxy-"));
  const f = path.join(dir, "web_api_key");
  writeFileSync(f, content + "\n");
  return f;
}

function upstream(init: ResponseInit & { body?: string } = {}) {
  const calls: { url: string; init: RequestInit }[] = [];
  const fetchMock = vi.fn(async (url: URL | string, i?: RequestInit) => {
    calls.push({ url: String(url), init: i ?? {} });
    return new Response(init.body ?? "{}", { status: init.status ?? 200, headers: init.headers });
  });
  return { fetchMock: fetchMock as unknown as typeof fetch, calls };
}

const env = (extra: Record<string, string> = {}) =>
  ({ AGENTTRACE_API_URL: "http://api:8000", ...extra }) as unknown as NodeJS.ProcessEnv;

describe("server-side API proxy", () => {
  it("adds the server's key and drops the browser's own credentials and forwarding headers", async () => {
    const { fetchMock, calls } = upstream();
    const req = new Request("http://localhost:3000/api/v3/agents?x=1", {
      headers: { authorization: "Bearer browser-supplied", cookie: "s=1", "x-forwarded-for": "1.2.3.4",
        "idempotency-key": "abc" },
    });
    await proxyToApi(req, ["v3", "agents"], env({ AGENTTRACE_WEB_API_KEY_FILE: keyFile() }), fetchMock);
    const h = new Headers(calls[0].init.headers);
    expect(calls[0].url).toBe("http://api:8000/api/v3/agents?x=1");
    expect(h.get("authorization")).toBe(`Bearer ${KEY}`);
    expect(h.get("cookie")).toBeNull();
    expect(h.get("x-forwarded-for")).toBeNull();
    expect(h.get("idempotency-key")).toBe("abc");
  });

  it("adds no credentials in source mode and does not forward a browser Authorization header", async () => {
    const { fetchMock, calls } = upstream();
    const req = new Request("http://localhost:3000/api/health", { headers: { authorization: "Bearer x" } });
    await proxyToApi(req, ["health"], env(), fetchMock);
    expect(new Headers(calls[0].init.headers).get("authorization")).toBeNull();
  });

  it("never returns credentials, cookies or the internal API host to the browser", async () => {
    const { fetchMock } = upstream({ status: 307, headers: { location: "http://api:8000/api/executions/1",
      "set-cookie": "a=b", authorization: "Bearer leak" } });
    const res = await proxyToApi(new Request("http://localhost:3000/api/executions/1/"), ["executions", "1"],
      env({ AGENTTRACE_WEB_API_KEY_FILE: keyFile() }), fetchMock);
    expect(res.status).toBe(307);
    expect(res.headers.get("location")).toBe("/api/executions/1");
    expect(res.headers.get("set-cookie")).toBeNull();
    expect(res.headers.get("authorization")).toBeNull();
    expect([...res.headers.values()].join(" ")).not.toContain(KEY);
  });

  it("refuses dot segments without calling the API", async () => {
    for (const segs of [["..", "admin"], ["v3", ".", "x"], [""], []]) {
      const { fetchMock } = upstream();
      const res = await proxyToApi(new Request("http://localhost:3000/api/x"), segs, env(), fetchMock);
      expect(res.status).toBe(400);
      expect(fetchMock).not.toHaveBeenCalled();
    }
  });

  it("encodes segments so they cannot change the target path, query or host", async () => {
    const { fetchMock, calls } = upstream();
    await proxyToApi(new Request("http://localhost:3000/api/x"), ["traces", "a?admin=1#x", "%2e%2e", "@evil.example"],
      env(), fetchMock);
    expect(calls[0].url).toBe("http://api:8000/api/traces/a%3Fadmin%3D1%23x/%252e%252e/%40evil.example");
    expect(new URL(calls[0].url).host).toBe("api:8000");
    // a segment that decodes to a slash is refused outright (see below), not merely encoded
    const { fetchMock: f2 } = upstream();
    expect((await proxyToApi(new Request("http://localhost:3000/api/x"), ["traces", "a/../../b"], env(), f2)).status)
      .toBe(400);
  });

  it("forwards method, body and status", async () => {
    const { fetchMock, calls } = upstream({ status: 202, body: '{"ok":true}' });
    const res = await proxyToApi(new Request("http://localhost:3000/api/executions", {
      method: "POST", body: '{"a":1}', headers: { "content-type": "application/json" } }), ["executions"], env(), fetchMock);
    expect(calls[0].init.method).toBe("POST");
    expect(new TextDecoder().decode(calls[0].init.body as ArrayBuffer)).toBe('{"a":1}');
    expect(res.status).toBe(202);
    expect(await res.json()).toEqual({ ok: true });
  });

  it("fails closed when the key file is missing or malformed: never forwards unauthenticated", async () => {
    for (const file of [path.join(tmpdir(), "does-not-exist-at-key"), keyFile("short")]) {
      const { fetchMock } = upstream();
      const res = await proxyToApi(new Request("http://localhost:3000/api/v3/agents"), ["v3", "agents"],
        env({ AGENTTRACE_WEB_API_KEY_FILE: file }), fetchMock);
      expect(res.status).toBe(500);
      expect(fetchMock).not.toHaveBeenCalled();
    }
  });

  it("reports an unreachable API as 502 with the standard error envelope", async () => {
    const failing = vi.fn(async () => { throw new Error("ECONNREFUSED"); }) as unknown as typeof fetch;
    const res = await proxyToApi(new Request("http://localhost:3000/api/health"), ["health"], env(), failing);
    expect(res.status).toBe(502);
    expect((await res.json()).error.code).toBe("api_unreachable");
  });

  it("reads the key per request so a rotated secret applies at once", () => {
    const f = keyFile();
    expect(serverApiKey(env({ AGENTTRACE_WEB_API_KEY_FILE: f }))).toBe(KEY);
    writeFileSync(f, "atk_rotated_" + "r".repeat(40));
    expect(serverApiKey(env({ AGENTTRACE_WEB_API_KEY_FILE: f }))).toBe("atk_rotated_" + "r".repeat(40));
  });
});

describe("S1.1 sign-in cookies", () => {
  const SESSION = "__Host-agenttrace_session";
  const LOGIN = "__Host-agenttrace_login";

  it("forwards only the backend's sign-in cookies to the API", async () => {
    const { fetchMock, calls } = upstream();
    const req = new Request("http://localhost:3000/api/auth/me", { headers: { host: "localhost:3000",
      cookie: `theme=dark; ${SESSION}=sess123; analytics=1; ${LOGIN}=bind456; __Host-agenttrace_sessionX=evil` } });
    await proxyToApi(req, ["auth", "me"], env(), fetchMock);
    expect(new Headers(calls[0].init.headers).get("cookie")).toBe(`${SESSION}=sess123; ${LOGIN}=bind456`);
  });

  it("forwards no cookie header when the browser has no sign-in cookie", async () => {
    const { fetchMock, calls } = upstream();
    await proxyToApi(new Request("http://localhost:3000/api/traces", { headers: { cookie: "theme=dark" } }), ["traces"],
      env(), fetchMock);
    expect(new Headers(calls[0].init.headers).get("cookie")).toBeNull();
  });

  it("passes the backend's sign-in Set-Cookie headers to the browser and drops any other cookie", async () => {
    const h = new Headers();
    h.append("set-cookie", `${SESSION}=new; HttpOnly; Secure; SameSite=lax; Path=/; Max-Age=43200`);
    h.append("set-cookie", `${LOGIN}=""; Max-Age=0; Path=/; Secure; HttpOnly; SameSite=lax`);
    h.append("set-cookie", "tracking=1; Path=/");
    h.append("set-cookie", "__Host-agenttrace_session_shadow=x; Path=/");
    const fetchMock = vi.fn(async () => new Response(null, { status: 302, headers: h })) as unknown as typeof fetch;
    const res = await proxyToApi(new Request("http://localhost:3000/api/auth/callback?code=c&state=s"), ["auth", "callback"],
      env(), fetchMock);
    const cookies = res.headers.getSetCookie();
    expect(cookies.map((c) => c.split("=", 1)[0])).toEqual([SESSION, LOGIN]);
    expect(cookies[0]).toContain("HttpOnly");
  });

  it("passes the provider redirect (an external Location) through unchanged", async () => {
    const fetchMock = vi.fn(async () => new Response(null, { status: 302, headers: {
      location: "https://idp.example/authorize?client_id=x&state=s" } })) as unknown as typeof fetch;
    const res = await proxyToApi(new Request("http://localhost:3000/api/auth/login"), ["auth", "login"], env(), fetchMock);
    expect(res.status).toBe(302);
    expect(res.headers.get("location")).toBe("https://idp.example/authorize?client_id=x&state=s");
  });

  it("marks every forwarded request as coming from the UI, and a browser cannot change or remove the mark", async () => {
    for (const sent of [undefined, "sdk", ""]) {
      const { fetchMock, calls } = upstream();
      const headers: Record<string, string> = { host: "localhost:3000" };
      if (sent !== undefined) headers["x-agenttrace-client"] = sent;
      await proxyToApi(new Request("http://localhost:3000/api/traces", { headers }), ["traces"], env(), fetchMock);
      expect(new Headers(calls[0].init.headers).get("x-agenttrace-client")).toBe("web");
    }
  });

  it("parses cookie headers strictly by name", () => {
    expect(authCookieHeader(null)).toBeNull();
    expect(authCookieHeader(`x=1;${SESSION}=a`)).toBe(`${SESSION}=a`);
    expect(authCookieHeader(`${SESSION}2=a; agenttrace_session=b`)).toBeNull();
  });
});

describe("browser-origin protections (the proxy holds a credential)", () => {
  const keyed = () => env({ AGENTTRACE_WEB_API_KEY_FILE: keyFile() });

  it("refuses requests for a foreign Host (DNS rebinding) without calling the API", async () => {
    for (const host of ["evil.example", "evil.example:3000", "127.0.0.1.evil.example", "localhost.evil.example"]) {
      const { fetchMock } = upstream();
      const res = await proxyToApi(new Request("http://localhost:3000/api/v3/agents", { headers: { host } }),
        ["v3", "agents"], keyed(), fetchMock);
      expect(res.status).toBe(403);
      expect((await res.json()).error.code).toBe("host_not_allowed");
      expect(fetchMock).not.toHaveBeenCalled();
    }
  });

  it("accepts loopback hosts on any port, and hosts added explicitly", async () => {
    for (const host of ["localhost:3000", "127.0.0.1:53000", "[::1]:3000", "LOCALHOST"]) {
      const { fetchMock } = upstream();
      const res = await proxyToApi(new Request("http://x/api/health", { headers: { host } }), ["health"], keyed(), fetchMock);
      expect(res.status).toBe(200);
    }
    const { fetchMock } = upstream();
    const res = await proxyToApi(new Request("http://x/api/health", { headers: { host: "agenttrace.internal:3000" } }),
      ["health"], env({ AGENTTRACE_WEB_ALLOWED_HOSTS: "agenttrace.internal" }), fetchMock);
    expect(res.status).toBe(200);
  });

  it("refuses cross-site writes (CSRF) but allows same-origin writes and non-browser clients", async () => {
    const post = (headers: Record<string, string>) => new Request("http://localhost:3000/api/v3/optimizations/j/cancel",
      { method: "POST", headers: { host: "localhost:3000", ...headers } });
    const crossSite: Record<string, string>[] = [{ origin: "http://evil.example" }, { origin: "null" },
      { "sec-fetch-site": "cross-site" }, { "sec-fetch-site": "same-site" }, { origin: "http://localhost.evil.example" }];
    for (const h of crossSite) {
      const { fetchMock } = upstream();
      const res = await proxyToApi(post(h), ["v3", "optimizations", "j", "cancel"], keyed(), fetchMock);
      expect(res.status).toBe(403);
      expect(fetchMock).not.toHaveBeenCalled();
    }
    const sameOrigin: Record<string, string>[] = [{ origin: "http://localhost:3000", "sec-fetch-site": "same-origin" }, {}];
    for (const h of sameOrigin) {
      const { fetchMock } = upstream();
      const res = await proxyToApi(post(h), ["v3", "optimizations", "j", "cancel"], keyed(), fetchMock);
      expect(res.status).toBe(200);
    }
  });

  it("refuses cross-site reads, and never lets another origin read a response (no CORS headers)", async () => {
    const { fetchMock: f1 } = upstream();
    const blocked = await proxyToApi(new Request("http://localhost:3000/api/traces", {
      headers: { host: "localhost:3000", "sec-fetch-site": "cross-site" } }), ["traces"], keyed(), f1);
    expect(blocked.status).toBe(403);
    expect(f1).not.toHaveBeenCalled();
    const { fetchMock } = upstream({ headers: { "access-control-allow-origin": "*",
      "access-control-allow-credentials": "true" } });
    const res = await proxyToApi(new Request("http://localhost:3000/api/traces", {
      headers: { host: "localhost:3000", origin: "http://evil.example" } }), ["traces"], keyed(), fetchMock);
    expect(res.headers.get("access-control-allow-origin")).toBeNull();
    expect(res.headers.get("access-control-allow-credentials")).toBeNull();
  });

  it("lets only the OIDC callback navigation through cross-site (S1.3b), nothing else", async () => {
    const nav = { host: "localhost:3000", "sec-fetch-site": "cross-site", "sec-fetch-mode": "navigate", "sec-fetch-dest": "document" };
    const { fetchMock } = upstream();
    const ok = await proxyToApi(new Request("http://localhost:3000/api/auth/callback?code=c&state=s", { headers: nav }),
      ["auth", "callback"], keyed(), fetchMock);
    expect(ok.status).toBe(200);
    const refused: [string, string, Record<string, string>][] = [
      ["GET", "/api/auth/callback", { ...nav, "sec-fetch-mode": "cors" }],        // a script fetch, not a navigation
      ["GET", "/api/auth/callback", { ...nav, "sec-fetch-dest": "iframe" }],      // framed
      ["POST", "/api/auth/callback", nav],                                          // another method
      ["GET", "/api/auth/login", nav],                                              // another auth endpoint
      ["GET", "/api/traces", nav],                                                  // any other API path
      ["GET", "/api/auth/callback/../../traces", nav],
    ];
    for (const [method, path, headers] of refused) {
      const { fetchMock: f } = upstream();
      const res = await proxyToApi(new Request(`http://localhost:3000${path}`, { method, headers }),
        path.split("/").slice(2), keyed(), f);
      expect([400, 403], `${method} ${path}`).toContain(res.status); // refused either way, never forwarded
      expect(f).not.toHaveBeenCalled();
    }
  });

  it("refuses segments that decode to a slash, backslash or control character", async () => {
    for (const s of ["a/b", "..\\..", "a\u0000b", "a\nb", "a\u007fb"]) {
      const { fetchMock } = upstream();
      const res = await proxyToApi(new Request("http://localhost:3000/api/x"), ["traces", s], env(), fetchMock);
      expect(res.status).toBe(400);
      expect(fetchMock).not.toHaveBeenCalled();
    }
  });

  it("caps the request body", async () => {
    const { fetchMock } = upstream();
    const big = new Uint8Array(MAX_BODY_BYTES + 1);
    const res = await proxyToApi(new Request("http://localhost:3000/api/v3/ingest", { method: "POST", body: big }),
      ["v3", "ingest"], keyed(), fetchMock);
    expect(res.status).toBe(413);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("the key can never reach browser code", () => {
  const root = path.resolve(__dirname, "../..");
  const files = (dir: string): string[] => readdirSync(dir).flatMap((n) => {
    const p = path.join(dir, n);
    return statSync(p).isDirectory() ? files(p) : /\.(ts|tsx)$/.test(n) ? [p] : [];
  });
  const sources = ["app", "components", "lib"].flatMap((d) => files(path.join(root, d)));

  it("only the API route handler imports the server-side proxy, and it is not a client component", () => {
    const importers = sources.filter((f) => /lib\/server\/apiProxy/.test(readFileSync(f, "utf8")));
    expect(importers.map((f) => path.relative(root, f))).toEqual([path.join("app", "api", "[...path]", "route.ts")]);
    expect(readFileSync(importers[0], "utf8")).not.toMatch(/["']use client["']/);
  });

  it("no NEXT_PUBLIC_ variable carries a key or secret", () => {
    const pub = sources.flatMap((f) => readFileSync(f, "utf8").match(/NEXT_PUBLIC_[A-Z0-9_]+/g) ?? []);
    expect(pub.filter((n) => /KEY|SECRET|TOKEN/.test(n))).toEqual([]);
  });
});
