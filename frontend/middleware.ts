import { NextResponse, type NextRequest } from "next/server";
import { buildCsp, newNonce, STATIC_SECURITY_HEADERS } from "@/lib/security";

// S1.3b: a fresh CSP nonce and security headers for every page. Next.js reads the nonce from the request's
// Content-Security-Policy header and puts it on the scripts it renders (pages are dynamic: app/layout.tsx).
// /api responses come from the FastAPI backend through the proxy and are not pages.
export function middleware(request: NextRequest) {
  const nonce = newNonce();
  const csp = buildCsp(nonce, { dev: process.env.NODE_ENV === "development" });
  const headers = new Headers(request.headers);
  headers.set("x-nonce", nonce);
  headers.set("Content-Security-Policy", csp);
  const response = NextResponse.next({ request: { headers } });
  response.headers.set("Content-Security-Policy", csp);
  for (const [k, v] of Object.entries(STATIC_SECURITY_HEADERS)) response.headers.set(k, v);
  return response;
}

export const config = {
  matcher: [{
    source: "/((?!api/|_next/static|_next/image|favicon.ico).*)",
    missing: [{ type: "header", key: "next-router-prefetch" }, { type: "header", key: "purpose", value: "prefetch" }],
  }],
};
