"use client";

// S1.3b: sign-in gate, session expiry, re-authentication prompt, user menu and the development-mode badge.

import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";
import { KeyRound, LogOut, ShieldAlert, ShieldCheck, Wrench } from "lucide-react";
import { loginUrl, useAuth } from "@/lib/auth";
import { cn } from "@/lib/cn";

const PUBLIC_PATHS = ["/signin"];

function currentPath(): string {
  if (typeof window === "undefined") return "/";
  return window.location.pathname + window.location.search;
}

/** oidc mode: pages render only for a signed-in user; anyone else goes to /signin with a safe return path. */
export function AuthGate({ children }: { children: ReactNode }) {
  const { me, loading } = useAuth();
  const path = usePathname();
  const router = useRouter();
  const isPublic = PUBLIC_PATHS.includes(path);
  const mustSignIn = !isPublic && me?.mode === "oidc" && !me.authenticated;
  useEffect(() => {
    if (mustSignIn) router.replace(`/signin?next=${encodeURIComponent(currentPath())}`);
  }, [mustSignIn, router]);
  if (isPublic) return <>{children}</>;
  if (loading || mustSignIn) {
    return <div role="status" className="py-24 text-center text-sm text-muted">Checking your session…</div>;
  }
  return <>{children}</>;
}

function Modal({ title, icon, children, testId }: { title: string; icon: ReactNode; children: ReactNode; testId: string }) {
  return (
    <div className="fixed inset-0 z-50 grid place-items-center bg-black/60 px-4" role="dialog" aria-modal="true"
         aria-labelledby={`${testId}-title`} data-testid={testId}>
      <div className="w-full max-w-md rounded-xl border border-line bg-panel p-5 shadow-xl">
        <div className="mb-2 flex items-center gap-2">
          {icon}
          <h2 id={`${testId}-title`} className="text-base font-semibold">{title}</h2>
        </div>
        {children}
      </div>
    </div>
  );
}

const primaryBtn = "inline-flex h-9 items-center gap-1.5 rounded-lg bg-accent px-3.5 text-sm font-medium text-[#0b0d12] hover:bg-accent/90";
const secondaryBtn = "inline-flex h-9 items-center rounded-lg border border-line-2 bg-panel-2 px-3.5 text-sm hover:bg-line";

/** Shown when any API call answers 401 in oidc mode: the session expired, was revoked, or the user was disabled. */
export function SessionExpiredDialog() {
  const { expired } = useAuth();
  if (!expired) return null;
  return (
    <Modal title="Your session has ended" icon={<ShieldAlert className="h-4 w-4 text-warn" />} testId="session-expired">
      <p className="text-sm text-muted">
        It expired, you signed out elsewhere, or an administrator revoked it. Sign in again to continue on this page.
      </p>
      <div className="mt-4 flex justify-end">
        <a className={primaryBtn} href={loginUrl(currentPath())}><KeyRound className="h-4 w-4" />Sign in again</a>
      </div>
    </Modal>
  );
}

/** Shown when a sensitive action answers reauth_required: the provider must authenticate the user again. */
export function ReauthDialog() {
  const { reauth, dismissReauth } = useAuth();
  if (!reauth) return null;
  return (
    <Modal title="Confirm it's you" icon={<ShieldCheck className="h-4 w-4 text-accent" />} testId="reauth-required">
      <p className="text-sm text-muted">
        This action needs a recent sign-in (within the last 15 minutes). You will sign in with your identity provider
        again and come back to this page; then repeat the action.
      </p>
      <div className="mt-4 flex justify-end gap-2">
        <button type="button" className={secondaryBtn} onClick={dismissReauth}>Cancel</button>
        <a className={primaryBtn} href={loginUrl(currentPath(), { reauth: true })}><KeyRound className="h-4 w-4" />Sign in again</a>
      </div>
    </Modal>
  );
}

export function DevModeBadge() {
  const { me } = useAuth();
  if (!me || me.mode === "oidc") return null;
  const text = me.mode === "local"
    ? "Development mode (local): no sign-in, loopback only"
    : "Development mode (token): API keys, no user sign-in";
  return (
    <div data-testid="dev-mode" className="flex items-center gap-1.5 rounded-md border border-warn/30 bg-warn/10 px-2 py-1.5 text-[11px] text-warn">
      <Wrench className="h-3 w-3 shrink-0" />{text}
    </div>
  );
}

export function UserMenu({ compact = false }: { compact?: boolean }) {
  const { me } = useAuth();
  const [busy, setBusy] = useState(false);
  if (!me || me.mode !== "oidc" || !me.authenticated || !me.user) return null;
  async function signOut() {
    setBusy(true);
    try {
      await fetch("/api/auth/logout", { method: "POST" });
    } finally {
      window.location.assign("/signin?reason=signed_out");
    }
  }
  return (
    <div data-testid="user-menu" className={cn("rounded-lg border border-line bg-bg/50 px-3 py-2.5", compact && "border-0 bg-transparent p-0")}>
      <div className="truncate text-sm font-medium" title={me.user.email ?? undefined}>{me.user.name || me.user.email}</div>
      <div className="truncate text-[11px] text-faint">{me.user.email}</div>
      <div className="mt-1 flex items-center justify-between">
        <span className="rounded bg-panel-2 px-1.5 py-0.5 text-[11px] text-muted" data-testid="user-role">{me.role}</span>
        <button type="button" onClick={signOut} disabled={busy}
                className="inline-flex items-center gap-1 text-xs text-muted hover:text-fg disabled:opacity-50">
          <LogOut className="h-3.5 w-3.5" />Sign out
        </button>
      </div>
    </div>
  );
}
