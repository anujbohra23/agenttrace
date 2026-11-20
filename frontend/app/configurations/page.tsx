"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { GitBranch, RotateCcw, Wand2 } from "lucide-react";
import { api, type ConfigHistory, type ConfigVersion } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { ago, datetime } from "@/lib/format";
import { cn } from "@/lib/cn";
import { Badge, Button, Card, CardHeader, ErrorBox, IdChip, InfoNote, LoadingBlock, PageHeader, Select } from "@/components/ui";
import { DiffChips } from "@/components/autopilot";

const AGENTS = [
  { value: "research_agent", label: "Research agent" },
  { value: "refund_agent", label: "Refund agent (simulated)" },
  { value: "finance_report_workflow", label: "Finance report workflow" },
];
const RESEARCH_KEYS = ["retrieval_strategy", "top_k", "candidate_k", "max_passages", "max_followups", "prompt_variant", "synthesis_instructions", "model"];

function diff(a: Record<string, unknown> | undefined, b: Record<string, unknown>) {
  const out: Record<string, { from: unknown; to: unknown }> = {};
  if (!a) return out;
  for (const k of new Set([...Object.keys(a), ...Object.keys(b)])) if (JSON.stringify(a[k]) !== JSON.stringify(b[k])) out[k] = { from: a[k], to: b[k] };
  return out;
}

export default function ConfigurationsPage() {
  return <Suspense fallback={<LoadingBlock rows={6} />}><Configurations /></Suspense>;
}

function Configurations() {
  const params = useSearchParams();
  const router = useRouter();
  const agent = AGENTS.some((a) => a.value === params.get("agent")) ? params.get("agent")! : "research_agent";
  const agentLabel = AGENTS.find((a) => a.value === agent)!.label;
  const { data, error, reload } = useResource(() => api.get<ConfigHistory>(`/agents/${agent}/configurations`), [agent]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  if (error) return <ErrorBox error={error} onRetry={reload} />;
  if (!data) return <LoadingBlock rows={6} />;
  const byId = Object.fromEntries(data.versions.map((v) => [v.version_id, v]));
  const active = data.versions.find((v) => v.is_active);
  const KEYS = agent === "research_agent" ? RESEARCH_KEYS : Object.keys(active?.config ?? {});

  async function rollback(v: ConfigVersion) {
    if (!window.confirm(`Make v${v.version} active again? Only future runs are affected; history is preserved.`)) return;
    setBusy(true); setErr(null);
    try { await api.post(`/agents/${agent}/rollback`, { to_version_id: v.version_id, expected_revision: data!.active?.revision, actor: "local-user", reason: "rollback from UI" }); reload(); }
    catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }

  return (
    <div className="mx-auto max-w-6xl">
      <PageHeader eyebrow="Configuration registry" title={`${agentLabel} configurations`}
        right={<Select label="Agent" value={agent} onChange={(v) => router.replace(`/configurations?agent=${v}`)} options={AGENTS} />}
        description="Every configuration is an immutable, content-hashed version. Ordinary runs use the active version; promotions require human approval and roll-backs restore a previously approved version. Past runs always keep the exact configuration they ran with." />
      <InfoNote tone="warn">Local deployment: approvals and roll-backs are recorded with a self-declared actor (“local-user”). They are not authenticated production change management.</InfoNote>
      <ErrorBox error={err ? { message: err } : null} title="Rollback failed" />
      {active && (
        <Card className="my-5 border-ok/30">
          <CardHeader title={<span className="flex items-center gap-2"><GitBranch className="h-4 w-4 text-ok" />Active: v{active.version}</span>} subtitle={`${active.note ?? active.source} · revision ${data.active?.revision} · since ${datetime(data.active?.updated_at)}`} right={<Badge tone="ok">active</Badge>} />
          <div className="grid gap-x-6 gap-y-1 px-5 py-4 text-sm sm:grid-cols-2">{KEYS.map((k) => <div key={k} className="flex justify-between gap-4"><span className="text-muted">{k}</span><span className="truncate text-right font-mono text-xs">{Array.isArray(active.config[k]) ? ((active.config[k] as string[]).join(", ") || "none") : String(active.config[k])}</span></div>)}</div>
        </Card>
      )}
      <div className="grid gap-5 lg:grid-cols-[1fr_360px]">
        <Card>
          <CardHeader title="Versions" />
          <ol className="divide-y divide-line">{data.versions.map((v) => (
            <li key={v.version_id} className={cn("px-5 py-3.5", v.is_active && "bg-ok/[0.04]")}>
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold">v{v.version}</span><Badge tone={["optimization", "v3_optimizer"].includes(v.source) ? "violet" : "neutral"}>{v.source}</Badge>
                {v.is_active && <Badge tone="ok">active</Badge>}{v.was_approved && !v.is_active && <Badge>previously active</Badge>}
                <span className="text-xs text-faint">{ago(v.created_at)} by {v.created_by}</span><IdChip id={v.config_hash} />
                {!v.is_active && v.was_approved && <Button scope="approve" size="sm" variant="secondary" className="ml-auto" disabled={busy} onClick={() => rollback(v)}><RotateCcw className="h-3 w-3" />{active && v.version > active.version ? `Restore v${v.version}` : `Roll back to v${v.version}`}</Button>}
              </div>
              {v.note && <div className="mt-1 text-sm text-muted">{v.note}</div>}
              <div className="mt-1.5"><DiffChips diff={diff(v.parent_id ? byId[v.parent_id]?.config : undefined, v.config)} empty={v.parent_id ? "no change from parent" : "initial version"} /></div>
              {v.source_job_id && <Link href={agent === "research_agent" ? `/autopilot/jobs/${v.source_job_id}` : `/optimize?job=${v.source_job_id}`} className="mt-1 inline-flex items-center gap-1 text-xs text-accent hover:underline"><Wand2 className="h-3 w-3" />evidence: optimization job</Link>}
            </li>))}</ol>
        </Card>
        <Card className="self-start">
          <CardHeader title="Audit log" />
          <ol className="max-h-[560px] space-y-2 overflow-y-auto px-5 py-4 text-xs">{data.events.map((e) => (
            <li key={e.id} className="border-l-2 border-line-2 pl-2">
              <div><b className={e.event === "promotion_blocked" ? "text-bad" : "text-fg"}>{e.event.replaceAll("_", " ")}</b> <span className="text-faint">{ago(e.created_at)}</span></div>
              <div className="text-muted">{e.from_version_id && <>v{byId[e.from_version_id]?.version} → </>}{e.to_version_id && <>v{byId[e.to_version_id]?.version}</>} · {e.actor}{e.reason && <> · {e.reason}</>}</div>
            </li>))}</ol>
        </Card>
      </div>
    </div>
  );
}
