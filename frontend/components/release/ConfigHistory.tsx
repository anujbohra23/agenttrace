"use client";

// W4: configuration history for runner and SDK agents (GET /api/v3/agents/{id}/configurations). Each configuration is
// its content hash; its names, origins and parents are what records say. Settings and diffs appear only where a record
// stores the settings; otherwise the page says the diff is unavailable. Recorded releases are marked; nothing here
// implies a deployment.

import Link from "next/link";
import { useMemo } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { GitBranch, Lock } from "lucide-react";
import { api, ApiError, type AgentReg } from "@/lib/api";
import { configApi, diffSettings, ORIGIN_LABEL, originHref, type ConfigVersion } from "@/lib/releaseWorkspace";
import { useResource } from "@/lib/hooks";
import { datetime } from "@/lib/format";
import { Badge, Card, CardHeader, Empty, ErrorBox, IdChip, InfoNote, LoadingBlock, Select, Td, Th } from "@/components/ui";
import { cn } from "@/lib/cn";

const show = (v: unknown) => (v === undefined ? "(absent)" : typeof v === "string" ? v : JSON.stringify(v));

function Diff({ from, to }: { from: ConfigVersion | undefined; to: ConfigVersion }) {
  const d = diffSettings(from, to);
  if (!d.available) return <p className="text-xs text-muted" data-testid="diff-unavailable">Diff unavailable: {d.reason}.</p>;
  if (!d.changes.length) return <p className="text-xs text-muted">No setting differs.</p>;
  return (
    <div className="overflow-x-auto" data-testid="diff">
      <table className="w-full text-xs">
        <thead><tr><Th>Setting</Th><Th>Change</Th><Th>Before</Th><Th>After</Th></tr></thead>
        <tbody className="divide-y divide-line">{d.changes.map((c) => (
          <tr key={c.path}><Td className="font-mono">{c.path}</Td><Td><Badge tone={c.kind === "changed" ? "warn" : c.kind === "added" ? "ok" : "bad"}>{c.kind}</Badge></Td>
            <Td><pre className="prose-preview max-w-[360px] text-muted">{c.kind === "added" ? "—" : show(c.before)}</pre></Td>
            <Td><pre className="prose-preview max-w-[360px] text-fg">{c.kind === "removed" ? "—" : show(c.after)}</pre></Td></tr>))}</tbody>
      </table>
    </div>
  );
}

function Version({ c, byHash, focused }: { c: ConfigVersion; byHash: Map<string, ConfigVersion>; focused: boolean }) {
  return (
    <li className={cn("space-y-2 px-4 py-3", focused && "bg-accent/5")} data-testid={`config-${c.config_hash.slice(0, 12)}`} id={`c-${c.config_hash}`}>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <IdChip id={c.config_hash} n={12} title={`config hash ${c.config_hash}`} />
        {c.names.map((n) => <span key={n} className="font-mono text-xs">{n}</span>)}
        {c.released && <Badge tone="ok" title="someone recorded applying this configuration; AgentTrace never deploys">recorded as released</Badge>}
        <span className="text-xs text-muted">{c.first_seen ? `first seen ${datetime(c.first_seen)}` : ""}{c.last_seen && c.last_seen !== c.first_seen ? ` · last ${datetime(c.last_seen)}` : ""}</span>
      </div>
      <div className="flex flex-wrap gap-1.5">{c.origins.map((o) => {
        const href = originHref(o);
        const chip = <Badge tone={o.kind === "released" ? "ok" : o.kind.startsWith("release") ? "violet" : "neutral"} title={`${o.kind} ${o.id}${o.by ? ` by ${o.by}` : ""}${o.status ? ` · ${o.status}` : ""}`}>
          {ORIGIN_LABEL[o.kind] ?? o.kind} {o.id.slice(0, 6)}</Badge>;
        return href ? <Link key={`${o.kind}-${o.id}`} href={href} className="hover:opacity-80">{chip}</Link> : <span key={`${o.kind}-${o.id}`}>{chip}</span>;
      })}</div>
      {c.parents.length > 0 ? c.parents.map((p) => (
        <div key={p} className="space-y-1">
          <div className="text-xs text-muted">Derived from <a className="font-mono text-accent hover:underline" href={`#c-${p}`}>{p.slice(0, 12)}</a> (recorded relationship)</div>
          <Diff from={byHash.get(p)} to={c} />
        </div>)) : <p className="text-xs text-faint">No recorded parent.</p>}
      {c.settings && c.parents.length === 0 && (
        <details className="text-xs"><summary className="cursor-pointer text-muted">Recorded settings (from {c.settings_from})</summary>
          <pre className="prose-preview mt-1 max-h-48 overflow-auto rounded border border-line bg-bg p-2 text-muted">{JSON.stringify(c.settings, null, 2)}</pre></details>)}
    </li>
  );
}

export function ConfigHistory() {
  const sp = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const agent = (sp.get("agent") ?? "").slice(0, 64);
  const source = (sp.get("source") ?? "").slice(0, 64);
  const focus = /^[0-9a-f]{64}$/.test(sp.get("hash") ?? "") ? sp.get("hash")! : "";
  const agents = useResource(() => api.get<{ items: AgentReg[] }>("/v3/agents"), []);
  const h = useResource(agent ? () => configApi.history(agent, source || undefined) : null, [agent, source]);
  const byHash = useMemo(() => new Map((h.data?.items ?? []).map((c) => [c.config_hash, c])), [h.data]);
  const refused = h.error instanceof ApiError && (h.error.status === 401 || h.error.status === 403);
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <Select label="Agent" value={agent} className="w-64" onChange={(v) => router.replace(v ? `${pathname}?agent=${encodeURIComponent(v)}` : pathname, { scroll: false })}
          options={[{ value: "", label: "Choose an agent" }, ...(agents.data?.items ?? []).map((a) => ({ value: a.agent_id, label: a.display_name })),
            ...(agent && !agents.data?.items.some((a) => a.agent_id === agent) ? [{ value: agent, label: agent }] : [])]} />
        {source && <span className="h-9 content-center text-xs text-muted">source {source}</span>}
      </div>
      <InfoNote>Built from existing records: evaluations, proposals, experiments and release records. Settings appear only where a record stores them,
        parents only from recorded relationships, and &ldquo;recorded as released&rdquo; only when a person recorded applying the configuration.</InfoNote>
      {!agent ? <Card><Empty title="Choose an agent" icon={<GitBranch className="h-6 w-6" />}>Its configurations are listed by content hash.</Empty></Card>
        : refused ? <Card><Empty title="You can't view configuration history" icon={<Lock className="h-6 w-6" />}>{h.error!.message}</Empty></Card>
        : h.error ? <ErrorBox error={h.error} onRetry={h.reload} title="Could not load configuration history" />
        : !h.data ? <LoadingBlock rows={4} /> : (
        <Card data-testid="config-history">
          <CardHeader title={`${h.data.items.length} configuration${h.data.items.length === 1 ? "" : "s"}`} subtitle="Oldest first, by when a record first named them" />
          {h.data.truncated.length > 0 && <div className="px-4 pb-2"><InfoNote tone="warn">Bounded history: only the most recent {h.data.truncated.join(", ")} records were read.</InfoNote></div>}
          {h.data.items.length === 0 ? <Empty title="No recorded configurations">No readable record names a configuration for this agent.</Empty> : (
            <>
              <ul className="divide-y divide-line">{h.data.items.map((c) => <Version key={c.config_hash} c={c} byHash={byHash} focused={c.config_hash === focus} />)}</ul>
              <div className="overflow-x-auto border-t border-line">
                <table className="w-full text-xs"><thead><tr><Th>Hash</Th><Th>Names</Th><Th>Records</Th><Th>Released</Th></tr></thead>
                  <tbody className="divide-y divide-line">{h.data.items.map((c) => <tr key={c.config_hash}><Td className="font-mono">{c.config_hash.slice(0, 12)}</Td>
                    <Td className="font-mono">{c.names.join(", ") || "—"}</Td><Td>{c.origins.length}</Td><Td>{c.released ? "yes (recorded)" : "no"}</Td></tr>)}</tbody></table>
              </div>
            </>)}
        </Card>)}
    </div>
  );
}
