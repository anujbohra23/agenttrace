"use client";

// S1.3b sign-in. Signing in is a top-level navigation to the backend's /api/auth/login (OIDC authorization code +
// PKCE); this page never handles credentials or tokens. `next` is reduced to a same-origin path here and again by the
// backend.

import { Suspense } from "react";
import { useSearchParams } from "next/navigation";
import { Activity, KeyRound } from "lucide-react";
import { loginUrl, safeNext, useAuth } from "@/lib/auth";
import { reasonText } from "@/lib/signin";

function SignIn() {
  const params = useSearchParams();
  const { me } = useAuth();
  const next = safeNext(params.get("next"));
  const notice = reasonText(params.get("error") ?? params.get("reason"));
  const isError = Boolean(params.get("error"));
  const oidc = !me || me.mode === "oidc";
  return (
    <div className="mx-auto mt-16 max-w-sm">
      <div className="mb-6 flex items-center gap-2">
        <div className="grid h-9 w-9 place-items-center rounded-lg bg-gradient-to-br from-accent to-accent-2"><Activity className="h-4 w-4 text-on-accent" /></div>
        <div className="text-lg font-semibold">Sign in to AgentTrace</div>
      </div>
      {notice && (
        <div role={isError ? "alert" : "status"} data-testid="signin-notice"
             className={isError ? "mb-4 rounded-lg border border-bad/30 bg-bad/5 px-3 py-2 text-sm text-bad"
                                : "mb-4 rounded-lg border border-line bg-panel px-3 py-2 text-sm text-muted"}>
          {notice}
        </div>
      )}
      {oidc ? (
        <>
          {me?.authenticated && <p className="mb-3 text-sm text-muted">You are signed in as {me.user?.email}.</p>}
          <a href={loginUrl(next)} data-testid="signin-button"
             className="inline-flex h-10 w-full items-center justify-center gap-2 rounded-lg bg-accent text-sm font-medium text-on-accent hover:bg-accent/90">
            <KeyRound className="h-4 w-4" />Sign in with your identity provider
          </a>
          <p className="mt-3 text-xs text-faint">Access is by invitation. Your administrator grants your role.</p>
        </>
      ) : (
        <p className="text-sm text-muted" data-testid="signin-dev">
          This deployment runs in development mode ({me.mode}); there is no user sign-in. <a className="text-accent" href={next}>Continue</a>
        </p>
      )}
    </div>
  );
}

export default function SignInPage() {
  return <Suspense fallback={null}><SignIn /></Suspense>;
}
