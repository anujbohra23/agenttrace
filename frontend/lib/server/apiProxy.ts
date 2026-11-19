// Server-side proxy from the UI's same-origin /api/* to the AgentTrace API (M1 PR 3).
//
// SERVER ONLY. Never import this module from a client component: it reads the web container's API key.
//
// * The API base URL is read at request time (AGENTTRACE_API_URL), so one image works for any target.
// * When AGENTTRACE_WEB_API_KEY_FILE is set (Docker Compose: a Docker secret), each proxied request carries
//   `Authorization: Bearer <key>` added here, on the server. The key is never sent to the browser: it is not a
//   NEXT_PUBLIC_* variable, never appears in a response, and the browser's own Authorization/Cookie headers are
//   dropped instead of forwarded. Without the file (source mode) no credentials are added, exactly like the former
//   next.config rewrite.
// * Only /api/<segments> on the configured base can be reached: "." and ".." segments are refused.
import { readFileSync } from "node:fs";

const HOP_BY_HOP = ["connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
  "transfer-encoding", "upgrade"];
// Request headers that are never forwarded: hop-by-hop, the browser's own credentials, and client-controlled
// forwarding/host headers.
const DROP_REQUEST = new Set([...HOP_BY_HOP, "host", "content-length", "authorization", "cookie", "forwarded",
  "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-forwarded-port", "x-real-ip"]);
// Response headers that are never returned to the browser.
const DROP_RESPONSE = new Set([...HOP_BY_HOP, "content-length", "content-encoding", "set-cookie", "authorization"]);

export function apiBase(env: NodeJS.ProcessEnv = process.env): string {
  return (env.AGENTTRACE_API_URL ?? "http://127.0.0.1:8000").replace(/\/+$/, "");
}

export function serverApiKey(env: NodeJS.ProcessEnv = process.env, read: (p: string) => string = (p) =>
  readFileSync(p, "utf8")): string | undefined {
  const file = env.AGENTTRACE_WEB_API_KEY_FILE;
  if (!file) return undefined;
  const key = read(file).trim(); // read per request, so a rotated secret applies without a restart
  if (key.length < 32 || /\s/.test(key)) throw new Error("the web API key file is empty or malformed");
  return key;
}

function errorResponse(status: number, code: string, message: string): Response {
  return Response.json({ error: { code, message, details: null } }, { status });
}

export async function proxyToApi(req: Request, segments: string[], env: NodeJS.ProcessEnv = process.env,
  doFetch: typeof fetch = fetch): Promise<Response> {
  if (segments.length === 0 || segments.some((s) => s === "" || s === "." || s === "..")) {
    return errorResponse(400, "bad_path", "invalid API path");
  }
  const base = apiBase(env);
  const target = new URL(`${base}/api/${segments.map(encodeURIComponent).join("/")}`);
  target.search = new URL(req.url).search;

  const headers = new Headers();
  req.headers.forEach((value, name) => {
    if (!DROP_REQUEST.has(name.toLowerCase())) headers.set(name, value);
  });
  let key: string | undefined;
  try {
    key = serverApiKey(env);
  } catch {
    return errorResponse(500, "proxy_misconfigured", "the web server's API credential is unavailable");
  }
  if (key) headers.set("authorization", `Bearer ${key}`);

  const method = req.method.toUpperCase();
  let upstream: Response;
  try {
    upstream = await doFetch(target, {
      method, headers, redirect: "manual", cache: "no-store",
      body: method === "GET" || method === "HEAD" ? undefined : await req.arrayBuffer(),
    });
  } catch {
    return errorResponse(502, "api_unreachable", "Cannot reach the AgentTrace API.");
  }
  const out = new Headers();
  upstream.headers.forEach((value, name) => {
    if (!DROP_RESPONSE.has(name.toLowerCase())) out.set(name, value);
  });
  const location = out.get("location");
  if (location?.startsWith(base)) out.set("location", location.slice(base.length)); // never expose the internal host
  return new Response(method === "HEAD" ? null : upstream.body, { status: upstream.status, headers: out });
}
