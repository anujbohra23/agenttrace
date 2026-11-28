import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Button } from "@/components/ui";
import { AuthGate, DevModeBadge, ReauthDialog, SessionExpiredDialog, UserMenu } from "@/components/auth/Session";
import { api, ApiError, friendlyMessage } from "@/lib/api";
import { AuthProvider, canWith, deniedReason, loginUrl, REAUTH_EVENT, safeNext, UNAUTHENTICATED_EVENT, type Me } from "@/lib/auth";
import { buildCsp, newNonce, STATIC_SECURITY_HEADERS } from "@/lib/security";
import { reasonText } from "@/lib/signin";

const replace = vi.fn();
let pathname = "/runs";
vi.mock("next/navigation", () => ({
  usePathname: () => pathname,
  useRouter: () => ({ replace, push: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));

function me(over: Partial<Me> = {}): Me {
  return { mode: "oidc", authenticated: true, role: "viewer", workspace_id: "acme",
           user: { id: "u1", email: "v@example.com", name: "Vera" }, scopes: ["read"], can_admin: false,
           session: null, ...over };
}

afterEach(() => { vi.restoreAllMocks(); replace.mockReset(); pathname = "/runs"; });

describe("safeNext / loginUrl", () => {
  it.each([["/runs?x=1", "/runs?x=1"], ["//evil.example", "/"], ["https://evil.example", "/"], ["/\\evil", "/"],
           ["javascript:alert(1)", "/"], ["/api/admin/keys", "/"], ["/signin?next=/x", "/"], [null, "/"], ["", "/"]])(
    "%s -> %s", (input, out) => expect(safeNext(input)).toBe(out));
  it("builds the backend login URL, with reauth when asked", () => {
    expect(loginUrl("/admin")).toBe("/api/auth/login?next=%2Fadmin");
    expect(loginUrl("//x", { reauth: true })).toBe("/api/auth/login?next=%2F&reauth=1");
  });
});

describe("can() is usability only", () => {
  it("follows the signed-in user's scopes in oidc mode", () => {
    const v = me();
    expect(canWith(v, "read")).toBe(true);
    expect(canWith(v, "operate")).toBe(false);
    expect(deniedReason(v, "approve")).toBe("Requires the approver role (you are viewer)");
    expect(canWith(me({ authenticated: false, scopes: [] }), "read")).toBe(false);
    expect(canWith(me({ role: "admin", scopes: ["admin", "approve", "operate", "read"] }), "admin")).toBe(true);
  });
  it("defers to the API in local mode, but never offers administration there", () => {
    const m = me({ mode: "local", authenticated: true, scopes: [] });
    expect(canWith(m, "approve")).toBe(true);
    expect(canWith(m, "admin")).toBe(false);
    expect(canWith(null, "read")).toBe(false);
  });
  it("follows the proxy key's reported scopes in token mode", () => {
    const ro = me({ mode: "token", authenticated: true, role: null, scopes: ["read"], principal: "key:ui-read" });
    expect(canWith(ro, "read")).toBe(true);
    expect(canWith(ro, "operate")).toBe(false);
    expect(canWith(ro, "approve")).toBe(false);
    expect(deniedReason(ro, "approve")).toBe("Requires the 'approve' scope (this UI's API key has: read)");
    const full = me({ mode: "token", authenticated: true, role: null, scopes: ["approve", "operate", "read"] });
    expect(["read", "operate", "approve"].every((x) => canWith(full, x as "read"))).toBe(true);
    expect(canWith(full, "admin")).toBe(false);
    const none = me({ mode: "token", authenticated: false, role: null, scopes: [] });
    expect(canWith(none, "read")).toBe(false);
    expect(deniedReason(none, "operate")).toBe("This UI has no valid API key");
  });
});

describe("role-aware buttons", () => {
  it("disables with the reason for a role that lacks the scope", () => {
    render(<AuthProvider initial={me()}><Button scope="operate">Run</Button><Button scope="read">Look</Button></AuthProvider>);
    const run = screen.getByText("Run").closest("button")!;
    expect(run.disabled).toBe(true);
    expect(run.title).toBe("Requires the operator role (you are viewer)");
    expect(screen.getByText("Look").closest("button")!.disabled).toBe(false);
  });
  it("leaves buttons alone without a provider (the API still decides)", () => {
    render(<Button scope="approve">Approve</Button>);
    expect(screen.getByText("Approve").closest("button")!.disabled).toBe(false);
  });
});

describe("API errors raise one consistent reaction", () => {
  it("a 401 announces an ended session; reauth_required asks to sign in again", async () => {
    const onUnauth = vi.fn(), onReauth = vi.fn();
    window.addEventListener(UNAUTHENTICATED_EVENT, onUnauth);
    window.addEventListener(REAUTH_EVENT, onReauth);
    const respond = (status: number, code: string, message: string) =>
      vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(new Response(JSON.stringify({ error: { code, message } }), { status }));
    respond(401, "unauthenticated", "session expired or revoked; sign in again");
    await expect(api.get("/traces")).rejects.toMatchObject({ status: 401, message: expect.stringMatching(/session has ended/) });
    respond(403, "reauth_required", "sign in again");
    await expect(api.post("/admin/keys", {})).rejects.toBeInstanceOf(ApiError);
    expect(onUnauth).toHaveBeenCalledTimes(1);
    expect(onReauth).toHaveBeenCalledTimes(1);
    window.removeEventListener(UNAUTHENTICATED_EVENT, onUnauth);
    window.removeEventListener(REAUTH_EVENT, onReauth);
  });
  it("explains refusals clearly", () => {
    expect(friendlyMessage(403, "csrf_rejected", "x")).toMatch(/cross-site protection/);
    expect(friendlyMessage(403, "forbidden", "role 'viewer' does not allow 'operate'")).toMatch(/permission.*viewer/);
    expect(friendlyMessage(401, "unauthenticated", "sign in required")).toMatch(/not signed in/);
    expect(friendlyMessage(500, "internal_error", "boom")).toBe("boom");
  });
});

describe("session UI", () => {
  it("sends a signed-out oidc user to /signin with a safe return path", async () => {
    window.history.pushState({}, "", "/runs?status=FAILED");
    render(<AuthProvider initial={me({ authenticated: false, scopes: [], user: null, role: null })}><AuthGate><p>secret page</p></AuthGate></AuthProvider>);
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/signin?next=%2Fruns%3Fstatus%3DFAILED"));
    expect(screen.queryByText("secret page")).toBeNull();
  });
  it("renders pages in development modes without sign-in, with a visible badge", () => {
    render(<AuthProvider initial={me({ mode: "local", authenticated: true })}><AuthGate><p>page</p></AuthGate><DevModeBadge /></AuthProvider>);
    expect(screen.getByText("page")).toBeTruthy();
    expect(screen.getByTestId("dev-mode").textContent).toMatch(/Development mode \(local\)/);
  });
  it("shows the expired-session dialog after a 401 and the re-authentication prompt after reauth_required", async () => {
    render(<AuthProvider initial={me()}><SessionExpiredDialog /><ReauthDialog /></AuthProvider>);
    expect(screen.queryByTestId("session-expired")).toBeNull();
    act(() => { window.dispatchEvent(new CustomEvent(UNAUTHENTICATED_EVENT)); });
    expect(screen.getByTestId("session-expired").querySelector("a")!.getAttribute("href")).toMatch(/^\/api\/auth\/login\?next=/);
    act(() => { window.dispatchEvent(new CustomEvent(REAUTH_EVENT, { detail: { message: "m" } })); });
    expect(screen.getByTestId("reauth-required").querySelector("a")!.getAttribute("href")).toMatch(/reauth=1/);
  });
  it("never shows the expired dialog in development modes", () => {
    render(<AuthProvider initial={me({ mode: "token", authenticated: false })}><SessionExpiredDialog /></AuthProvider>);
    act(() => { window.dispatchEvent(new CustomEvent(UNAUTHENTICATED_EVENT)); });
    expect(screen.queryByTestId("session-expired")).toBeNull();
  });
  it("shows who is signed in and their role", () => {
    render(<AuthProvider initial={me()}><UserMenu /></AuthProvider>);
    expect(screen.getByTestId("user-menu").textContent).toMatch(/Vera.*v@example.com/);
    expect(screen.getByTestId("user-role").textContent).toBe("viewer");
  });
  it("explains sign-in outcomes without leaking details", () => {
    expect(reasonText("no_access")).toMatch(/invitation/);
    expect(reasonText("reauth_not_fresh")).toMatch(/could not be confirmed/);
    expect(reasonText("something_new")).toBe("Sign-in did not complete. Try again.");
    expect(reasonText(null)).toBeNull();
  });
});

describe("security headers", () => {
  it("allows only nonce'd scripts and no framing, other origins or plugins", () => {
    const csp = buildCsp("abc");
    expect(csp).toContain("script-src 'self' 'nonce-abc' 'strict-dynamic'");
    for (const d of ["frame-ancestors 'none'", "object-src 'none'", "base-uri 'none'", "default-src 'self'", "connect-src 'self'"]) {
      expect(csp).toContain(d);
    }
    expect(csp).not.toContain("unsafe-eval");
    expect(buildCsp("abc", { dev: true })).toContain("'unsafe-eval'");
    expect(STATIC_SECURITY_HEADERS["X-Frame-Options"]).toBe("DENY");
    expect(STATIC_SECURITY_HEADERS["X-Content-Type-Options"]).toBe("nosniff");
  });
  it("uses a new random nonce each time", () => {
    const a = newNonce(), b = newNonce();
    expect(a).not.toBe(b);
    expect(atob(a)).toHaveLength(16);
  });
});

describe("S1.4 deployment messages", () => {
  it("explains limits, quotas and disabled demo agents", () => {
    expect(friendlyMessage(413, "payload_too_large", "x")).toMatch(/smaller batches/);
    expect(friendlyMessage(429, "quota_exceeded", "at most 10 events per minute")).toMatch(/quota reached.*10 events/);
    expect(friendlyMessage(429, undefined, undefined)).toMatch(/Too many requests/);
    expect(friendlyMessage(403, "demo_disabled", "x")).toMatch(/demo agents are disabled/);
  });
});
