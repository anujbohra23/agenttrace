"use client";

// S1.3b: who is signed in, and what the UI may offer them.
//
// The API is the only authority: every action is authorized by FastAPI. `can()` exists so the UI can disable what
// would be refused anyway and say why. It never grants anything:
// * oidc mode: the signed-in user's scopes from GET /api/auth/me;
// * token mode: the scopes of the key the server-side proxy presents, as reported by GET /api/auth/me (the browser
//   never sees the key itself). A missing or invalid key offers nothing;
// * local mode (loopback development): everything except administration; the API still decides.

import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

export type Scope = "read" | "operate" | "approve" | "admin";

export interface Me {
  mode: "local" | "token" | "oidc";
  authenticated: boolean;
  bootstrapped?: boolean;
  role: string | null;
  workspace_id: string | null;
  user: { id: string; email: string | null; name: string | null } | null;
  scopes: string[];
  principal?: string | null; // token mode: the proxy key's principal (key:<name>), display only
  can_admin: boolean;
  features?: { demo_agents: boolean; model_features?: boolean }; // S1.4/P4-C: what this deployment offers (API enforces)
  /** P4-C: the sources a member is limited to (absent or null: the whole workspace, e.g. administrators). */
  sources?: string[] | null;
  member_isolation?: "workspace" | "source";
  session: {
    expires_at: string; idle_expires_at: string; auth_time: string | null; fresh_until: string | null;
    fresh: boolean; reauth_window_s: number; reauth_url: string;
  } | null;
}

// Events raised by lib/api.ts for any API response, so every page reacts the same way.
export const UNAUTHENTICATED_EVENT = "agenttrace:unauthenticated";
export const REAUTH_EVENT = "agenttrace:reauth-required";

const SAFE_PATH = /^\/(?!\/)[A-Za-z0-9\-._~/?#[\]@!$&'()*+,;=%]{0,500}$/;

/** Only a same-origin relative path; anything else becomes "/". The backend applies the same rule to `next`. */
export function safeNext(value: string | null | undefined): string {
  if (!value || value.includes("\\") || !SAFE_PATH.test(value) || value.startsWith("/api/") || value === "/signin"
      || value.startsWith("/signin?")) {
    return "/";
  }
  return value;
}

export function loginUrl(next: string, opts: { reauth?: boolean } = {}): string {
  const q = new URLSearchParams({ next: safeNext(next) });
  if (opts.reauth) q.set("reauth", "1");
  return `/api/auth/login?${q.toString()}`;
}

export function canWith(me: Me | null, scope: Scope): boolean {
  if (!me) return false;
  if (me.mode === "local") return scope !== "admin"; // loopback development: the API decides; no admin UI outside oidc
  if (me.mode === "token") return scope !== "admin" && me.authenticated && me.scopes.includes(scope);
  return me.authenticated && me.scopes.includes(scope);
}

const ROLE_FOR: Record<Scope, string> = { read: "viewer", operate: "operator", approve: "approver", admin: "admin" };

export function deniedReason(me: Me | null, scope: Scope): string | undefined {
  if (canWith(me, scope)) return undefined;
  if (!me) return "Checking your access…";
  if (me.mode === "oidc" && !me.authenticated) return "Sign in to do this";
  if (me.mode === "token") {
    if (scope === "admin") return "Administration requires a signed-in administrator (oidc mode)";
    return me.authenticated
      ? `Requires the '${scope}' scope (this UI's API key has: ${me.scopes.join(", ") || "none"})`
      : "This UI has no valid API key";
  }
  return `Requires the ${ROLE_FOR[scope]} role${me.role ? ` (you are ${me.role})` : ""}`;
}

interface AuthState {
  me: Me | null;
  loading: boolean;
  expired: boolean;
  reauth: { message: string } | null;
  refresh: () => Promise<void>;
  can: (scope: Scope) => boolean;
  reason: (scope: Scope) => string | undefined;
  dismissReauth: () => void;
}

// Without a provider (unit tests of individual components) nothing is disabled: the API still decides.
const AuthContext = createContext<AuthState>({
  me: null, loading: false, expired: false, reauth: null, refresh: async () => {}, can: () => true,
  reason: () => undefined, dismissReauth: () => {},
});

export function useAuth(): AuthState {
  return useContext(AuthContext);
}

async function fetchMe(): Promise<Me | null> {
  try {
    const r = await fetch("/api/auth/me", { cache: "no-store" });
    return r.ok ? ((await r.json()) as Me) : null;
  } catch {
    return null;
  }
}

export function AuthProvider({ children, initial = null }: { children: ReactNode; initial?: Me | null }) {
  const [me, setMe] = useState<Me | null>(initial);
  const [loading, setLoading] = useState(initial === null);
  const [expired, setExpired] = useState(false);
  const [reauth, setReauth] = useState<{ message: string } | null>(null);

  const refresh = useCallback(async () => {
    const m = await fetchMe();
    if (m) setMe(m);
    setLoading(false);
    if (m && (m.mode !== "oidc" || m.authenticated)) setExpired(false);
  }, []);

  useEffect(() => {
    if (initial === null) void refresh();
    // Re-check when the tab regains focus (not on a timer: polling /me would keep an idle session alive forever).
    const onFocus = () => void refresh();
    const onUnauth = () => setExpired(true);
    const onReauth = (e: Event) => setReauth({ message: (e as CustomEvent<{ message: string }>).detail?.message ?? "" });
    window.addEventListener("focus", onFocus);
    window.addEventListener(UNAUTHENTICATED_EVENT, onUnauth);
    window.addEventListener(REAUTH_EVENT, onReauth);
    return () => {
      window.removeEventListener("focus", onFocus);
      window.removeEventListener(UNAUTHENTICATED_EVENT, onUnauth);
      window.removeEventListener(REAUTH_EVENT, onReauth);
    };
  }, [initial, refresh]);

  const value = useMemo<AuthState>(() => ({
    me, loading, expired: expired && me?.mode === "oidc", reauth, refresh,
    can: (scope) => canWith(me, scope),
    reason: (scope) => deniedReason(me, scope),
    dismissReauth: () => setReauth(null),
  }), [me, loading, expired, reauth, refresh]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

/** P4-C: true when the signed-in member sees only their assigned sources (the API filters; this only shapes the UI). */
export function isScoped(me: Me | null | undefined): boolean {
  return Array.isArray(me?.sources);
}

/** P4-C: false when this deployment has no model configured (diagnosis and AI proposals are refused, never faked). */
export function modelFeatures(me: Me | null | undefined): boolean {
  return me?.features?.model_features !== false;
}

export const MODEL_OFF_REASON = "Model-backed features are off in this deployment (no model is configured): nothing is generated or simulated";
