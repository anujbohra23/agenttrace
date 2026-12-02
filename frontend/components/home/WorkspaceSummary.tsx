"use client";

// W5: the Home page's cross-agent summary. Every number is a server total (or a counted server list, marked when the
// list is capped) and links to the filtered view it came from. A failed request shows "—", never a guess.

import Link from "next/link";
import { ClipboardCheck, ListTree, Rocket, ShieldAlert, Workflow } from "lucide-react";
import { api } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { Card } from "@/components/ui";

interface Tile { label: string; href: string; icon: typeof Rocket; hint: string; load: () => Promise<string> }

const total = (path: string) => async () => String((await api.get<{ total?: number }>(path)).total ?? "—");
const counted = (path: string, cap: number, pick: (x: { status?: string }) => boolean) => async () => {
  const r = await api.get<{ items?: { status?: string }[] }>(path);
  const items = r.items ?? [];
  const n = items.filter(pick).length;
  return items.length >= cap ? `${n}+` : String(n);
};

export const TILES: Tile[] = [
  { label: "Traces with problems", href: "/runs?issues=1", icon: ListTree, hint: "runs with errors or issues (all agents)", load: total("/traces?has_errors=true&limit=1") },
  { label: "Evaluations", href: "/agent-evaluations", icon: ClipboardCheck, hint: "recorded evaluations of external agents", load: total("/v3/evaluations?limit=1") },
  { label: "Proposals awaiting review", href: "/improve?review=PROPOSED&screen=VALID", icon: Workflow, hint: "valid proposals nobody has reviewed", load: total("/v3/proposals?review_status=PROPOSED&screen_status=VALID&limit=1") },
  { label: "Experiments awaiting approval", href: "/improve?tab=experiments", icon: ShieldAlert, hint: "created, not yet approved to run", load: counted("/v3/improvement-experiments?status=CREATED&limit=200", 200, () => true) },
  { label: "Releases awaiting review", href: "/release", icon: Rocket, hint: "release proposals waiting for a reviewer", load: counted("/v3/release-proposals", 100, (x) => x.status === "PROPOSED") },
];

function TileView({ t }: { t: Tile }) {
  const r = useResource(() => t.load(), []);
  const Icon = t.icon;
  return (
    <Link href={t.href} className="block rounded-xl border border-line bg-panel px-4 py-3.5 transition-colors hover:border-line-2 hover:bg-panel-2/40" data-testid={`tile-${t.label}`}>
      <div className="flex items-center gap-1.5 text-xs font-medium text-muted"><Icon className="h-3.5 w-3.5" aria-hidden />{t.label}</div>
      <div className="mt-1.5 text-2xl font-semibold tabular-nums tracking-tight" title={r.error ? r.error.message : undefined}>{r.error ? "—" : r.data ?? "…"}</div>
      <div className="mt-0.5 text-xs text-faint">{t.hint}</div>
    </Link>
  );
}

export function WorkspaceSummary() {
  return (
    <Card className="mb-6 p-4" data-testid="workspace-summary">
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold">Workspace</h2>
        <Link className="text-xs text-accent hover:underline" href="/onboarding">Connect an agent</Link>
      </div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-5">{TILES.map((t) => <TileView key={t.label} t={t} />)}</div>
    </Card>
  );
}
