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
// * Only /api/<segments> on the configured base can be reached: "." and ".." segments are refused, and so are
//   segments that decode to "/", "\\" or control characters.
// * S1.1: the backend's HttpOnly sign-in cookies (AUTH_COOKIES) pass in both directions; every other cookie is
//   dropped. In oidc mode the backend authenticates the user from that cookie; the proxy holds no user credential.
//   (In oidc mode the backend also refuses the shared web key, so configuring both cannot bypass sign-in.)
// * Browser-origin protections (the proxy holds a credential, so it must only serve this UI):
//   - Host allow-list (DNS rebinding): only localhost, 127.0.0.1 and [::1], plus AGENTTRACE_WEB_ALLOWED_HOSTS;
//   - Sec-Fetch-Site: cross-site is refused for every method; writes (anything but GET/HEAD/OPTIONS) are also refused
//     with a foreign or "null" Origin or Sec-Fetch-Site: same-site (CSRF);
//   - CORS headers are never passed through, so other origins cannot read responses;
//   - request bodies are capped (MAX_BODY_BYTES).
import { readFileSync } from "node:fs";

export const MAX_BODY_BYTES = 8 * 1024 * 1024;
// S1.1: the only cookies that cross the proxy, in either direction: the backend's HttpOnly sign-in cookies. Any other
// browser cookie is dropped, and the backend never sees one.
export const AUTH_COOKIES = new Set(["__Host-agenttrace_session", "__Host-agenttrace_login"]);

export function authCookieHeader(cookieHeader: string | null): string | null {
  if (!cookieHeader) return null;
  const kept = cookieHeader.split(";").map((c) => c.trim()).filter((c) => AUTH_COOKIES.has(c.split("=", 1)[0].trim()));
  return kept.length ? kept.join("; ") : null;
}
const DEFAULT_ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"];
const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);
// S1.3b: the one place a cross-site request is expected. The identity provider sends the browser back to the OIDC
// callback with a top-level GET navigation, which browsers mark Sec-Fetch-Site: cross-site whenever the user clicked
// "Sign in" (only a typed URL is "none"). The callback is protected by its single-use state, the nonce and the
// browser-bound login cookie (login CSRF). Nothing else is reachable cross-site, and never with another method.
const CROSS_SITE_NAVIGATION_ENTRYPOINTS = new Set(["/api/auth/callback"]);
const BAD_SEGMENT = /[\/\\\u0000-\u001f\u007f]/;

const HOP_BY_HOP = ["connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
  "transfer-encoding", "upgrade"];
// Request headers that are never forwarded: hop-by-hop, the browser's own credentials, and client-controlled
// forwarding/host headers.
// S1.1: set on every forwarded request; browsers cannot supply it (dropped below). In oidc mode the backend refuses
// any API key on a request carrying it, so a key configured here can never stand in for a user's session.
export const PROXY_MARKER = ["x-agenttrace-client", "web"] as const;
const DROP_REQUEST = new Set([...HOP_BY_HOP, "host", "content-length", "authorization", "cookie", "forwarded", PROXY_MARKER[0],
  "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-forwarded-port", "x-real-ip"]);
// Response headers that are never returned to the browser.
const DROP_RESPONSE = new Set([...HOP_BY_HOP, "content-length", "content-encoding", "set-cookie", "authorization",
  "access-control-allow-origin", "access-control-allow-credentials", "access-control-allow-headers",
  "access-control-allow-methods", "access-control-expose-headers", "access-control-max-age"]);

export function allowedHosts(env: NodeJS.ProcessEnv = process.env): Set<string> {
  const extra = (env.AGENTTRACE_WEB_ALLOWED_HOSTS ?? "").split(",").map((h) => h.trim().toLowerCase()).filter(Boolean);
  return new Set([...DEFAULT_ALLOWED_HOSTS, ...extra]);
}

function hostnameOf(hostOrUrl: string, isUrl: boolean): string | null {
  try {
    return new URL(isUrl ? hostOrUrl : `http://${hostOrUrl}`).hostname.toLowerCase();
  } catch {
    return null;
  }
}

/** Why a request must not be proxied (browser-origin checks), or null when it may be. */
export function originRefusal(req: Request, env: NodeJS.ProcessEnv = process.env): string | null {
  const allowed = allowedHosts(env);
  const host = hostnameOf(req.headers.get("host") ?? new URL(req.url).host, false); // HTTP/1.1 always sends Host
  if (!host || !allowed.has(host)) return "host_not_allowed";
  const site = (req.headers.get("sec-fetch-site") ?? "").toLowerCase();
  if (site === "cross-site" && !isCallbackNavigation(req)) return "cross_site_request"; // any method otherwise
  if (SAFE_METHODS.has(req.method.toUpperCase())) return null;
  if (site === "same-site") return "cross_site_request";
  const origin = req.headers.get("origin");
  if (origin !== null) {
    const o = origin === "null" ? null : hostnameOf(origin, true);
    if (!o || !allowed.has(o)) return "cross_site_request";
  }
  return null;
}

function isCallbackNavigation(req: Request): boolean {
  let path: string;
  try {
    path = new URL(req.url).pathname;
  } catch {
    return false;
  }
  return req.method.toUpperCase() === "GET" && CROSS_SITE_NAVIGATION_ENTRYPOINTS.has(path)
    && (req.headers.get("sec-fetch-mode") ?? "").toLowerCase() === "navigate"
    && ["document", ""].includes((req.headers.get("sec-fetch-dest") ?? "").toLowerCase());
}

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
  if (segments.length === 0 || segments.some((s) => s === "" || s === "." || s === ".." || BAD_SEGMENT.test(s))) {
    return errorResponse(400, "bad_path", "invalid API path");
  }
  const refusal = originRefusal(req, env);
  if (refusal !== null) {
    return errorResponse(403, refusal, "request refused: the API proxy only serves this UI's own origin");
  }
  const base = apiBase(env);
  const target = new URL(`${base}/api/${segments.map(encodeURIComponent).join("/")}`);
  target.search = new URL(req.url).search;

  const headers = new Headers();
  req.headers.forEach((value, name) => {
    if (!DROP_REQUEST.has(name.toLowerCase())) headers.set(name, value);
  });
  const cookies = authCookieHeader(req.headers.get("cookie")); // only the backend's sign-in cookies
  if (cookies) headers.set("cookie", cookies);
  headers.set(PROXY_MARKER[0], PROXY_MARKER[1]);
  let key: string | undefined;
  try {
    key = serverApiKey(env);
  } catch {
    return errorResponse(500, "proxy_misconfigured", "the web server's API credential is unavailable");
  }
  if (key) headers.set("authorization", `Bearer ${key}`);

  const method = req.method.toUpperCase();
  let body: ArrayBuffer | undefined;
  if (method !== "GET" && method !== "HEAD") {
    if (Number(req.headers.get("content-length") ?? 0) > MAX_BODY_BYTES) {
      return errorResponse(413, "body_too_large", `request body exceeds ${MAX_BODY_BYTES} bytes`);
    }
    body = await req.arrayBuffer();
    if (body.byteLength > MAX_BODY_BYTES) {
      return errorResponse(413, "body_too_large", `request body exceeds ${MAX_BODY_BYTES} bytes`);
    }
  }
  let upstream: Response;
  try {
    upstream = await doFetch(target, { method, headers, redirect: "manual", cache: "no-store", body });
  } catch {
    return errorResponse(502, "api_unreachable", "Cannot reach the AgentTrace API.");
  }
  const out = new Headers();
  upstream.headers.forEach((value, name) => {
    if (!DROP_RESPONSE.has(name.toLowerCase())) out.set(name, value);
  });
  for (const raw of upstream.headers.getSetCookie()) { // only the backend's sign-in cookies
    if (AUTH_COOKIES.has(raw.split("=", 1)[0].trim())) out.append("set-cookie", raw);
  }
  const location = out.get("location");
  if (location?.startsWith(base)) out.set("location", location.slice(base.length)); // never expose the internal host
  return new Response(method === "HEAD" ? null : upstream.body, { status: upstream.status, headers: out });
}
