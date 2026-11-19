// @vitest-environment node
// M1 PR 3 security regression tests for the server-side API proxy.
import { mkdtempSync, readdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { describe, expect, it, vi } from "vitest";

import { proxyToApi, serverApiKey } from "@/lib/server/apiProxy";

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

  it("encodes segments so they cannot change the target path", async () => {
    const { fetchMock, calls } = upstream();
    await proxyToApi(new Request("http://localhost:3000/api/x"), ["traces", "a/../../b"], env(), fetchMock);
    expect(calls[0].url).toBe("http://api:8000/api/traces/a%2F..%2F..%2Fb");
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
