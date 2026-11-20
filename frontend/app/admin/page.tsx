"use client";

// S1.3c administration: members, invitations, API keys, audit. Admins only, oidc mode only; the API enforces both
// (this page only decides what to show). The tab is in the URL so re-authentication returns to the same place.

import { Suspense } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { PageHeader } from "@/components/ui";
import { AuditLog, Denials } from "@/components/admin/Audit";
import { Keys } from "@/components/admin/Keys";
import { Invitations, Members } from "@/components/admin/People";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/cn";

const TABS = [
  { id: "members", label: "Members" }, { id: "invitations", label: "Invitations" }, { id: "keys", label: "API keys" },
  { id: "audit", label: "Audit log" }, { id: "denials", label: "Refused access" },
] as const;

function Admin() {
  const { me } = useAuth();
  const tab = useSearchParams().get("tab") ?? "members";
  if (me && me.mode !== "oidc") {
    return <p data-testid="admin-dev" className="text-sm text-muted">Administration in the UI needs oidc mode. In {me.mode} mode use
      <code className="mx-1">python -m app.admin</code>and<code className="mx-1">python -m app.keys</code>.</p>;
  }
  if (me && !me.can_admin) {
    return <p data-testid="admin-denied" className="text-sm text-muted">Administrators only. Your role is {me.role}.</p>;
  }
  return (
    <>
      <PageHeader title="Administration" description="Members, invitations and API keys for this deployment. Every change is audited." />
      <nav className="mb-4 flex gap-1 border-b border-line" aria-label="Administration">
        {TABS.map((t) => (
          <Link key={t.id} href={`/admin?tab=${t.id}`} aria-current={tab === t.id ? "page" : undefined}
                className={cn("-mb-px border-b-2 px-3 py-2 text-sm", tab === t.id ? "border-accent text-fg" : "border-transparent text-muted hover:text-fg")}>
            {t.label}</Link>))}
      </nav>
      {tab === "members" && <Members />}
      {tab === "invitations" && <Invitations />}
      {tab === "keys" && <Keys />}
      {tab === "audit" && <AuditLog />}
      {tab === "denials" && <Denials />}
    </>
  );
}

export default function AdminPage() {
  return <Suspense fallback={null}><Admin /></Suspense>;
}
