"use client";

import Link from "next/link";
import { use } from "react";
import { ArrowLeft } from "lucide-react";
import { api, type AgentOverview } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { ago, ms, pct } from "@/lib/format";
import { Badge, Card, CardHeader, ErrorBox, LoadingBlock, PageHeader, Stat } from "@/components/ui";
import TraceTable from "@/components/TraceTable";
import { CapabilityBadges } from "@/components/v3/Capability";

const ratio = (r: { count: number; of: number }) => (r.of ? `${pct(r.count / r.of, 1)}` : "unknown");

export default function AgentPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { data, error, reload } = useResource(() => api.get<AgentOverview>(`/v3/agents/${id}/overview`), [id]);
  if (error) return <ErrorBox error={error} onRetry={reload} />;
  if (!data) return <LoadingBlock rows={6} />;
  const r = data.registration;
  return (
    <div className="mx-auto max-w-7xl">
      <Link href="/agents" className="mb-3 inline-flex items-center gap-1 text-xs text-muted hover:text-fg"><ArrowLeft className="h-3 w-3" />Agents</Link>
      <PageHeader eyebrow={r.integration === "builtin" ? "Built-in agent" : `SDK agent · ${r.sdk_version ?? "unknown SDK"}`} title={r.display_name}
        description={<span className="flex flex-wrap items-center gap-2"><span className="font-mono text-xs">{r.agent_id} · v{r.agent_version}</span><CapabilityBadges level={r.effective_level} declared={r.declared_capabilities} /></span>}
        right={<div className="flex gap-3 text-sm"><Link className="text-accent hover:underline" href={`/runs?agent=${encodeURIComponent(r.agent_id)}`}>Traces</Link>
          <Link className="text-accent hover:underline" href={`/configurations/history?agent=${encodeURIComponent(r.agent_id)}`}>Configuration history</Link>
          <Link className="text-accent hover:underline" href={`/release?agent=${encodeURIComponent(r.agent_id)}`}>Release readiness</Link></div>} />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-6">
        <Stat label="Runs" value={data.runs.total} hint={`${data.runs.finished_sample} finished (sample)`} />
        <Stat label="Completed" value={ratio(data.runs.completed ?? data.runs.success)} hint={`${(data.runs.completed ?? data.runs.success).count} of ${(data.runs.completed ?? data.runs.success).of} · not a correctness measure`} tone="ok" />
        <Stat label="Completed · complete telemetry" value={data.runs.completed_with_complete_telemetry ? ratio(data.runs.completed_with_complete_telemetry) : "unknown"}
          hint={data.runs.telemetry ? `${data.runs.telemetry.incomplete} incomplete · ${data.runs.telemetry.unknown} unknown of ${data.runs.telemetry.of}` : "telemetry not tracked"} />
        <Stat label="Failed" value={ratio(data.runs.failed)} hint={`${data.runs.failed.count} of ${data.runs.failed.of}`} tone={data.runs.failed.count ? "bad" : undefined} />
        <Stat label="Latency p50 / p95" value={data.latency_ms.n ? ms(data.latency_ms.p50) : "unknown"} hint={data.latency_ms.n ? `p95 ${ms(data.latency_ms.p95)} · n=${data.latency_ms.n}` : "no finished runs with timing"} />
        <Stat label="Tool executions" value={data.tool_calls.executions ?? data.tool_calls.total}
          hint={data.tool_calls.executions !== undefined ? `${data.tool_calls.failed_executions} failed · ${data.tool_calls.nested_tool_spans} nested tool spans · ${data.tool_calls.writes} write/irreversible` : `${data.tool_calls.errors} errors · ${data.tool_calls.writes} write/irreversible`} />
      </div>
      <p className="mt-2 text-xs text-faint">{data.note}</p>
      <div className="mt-5 grid gap-5 lg:grid-cols-[1fr_380px]">
        <Card className="min-w-0"><CardHeader title="Recent runs" /><TraceTable traces={data.recent} compact /></Card>
        <div className="space-y-5">
          <Card><CardHeader title="Capabilities" />
            <ul className="space-y-1.5 px-5 py-4 text-sm text-muted">{r.capability_notes.map((n) => <li key={n}>{n}</li>)}
              {r.adapters.map((a) => <li key={a.adapter_id} className="rounded-lg border border-line bg-bg/50 p-2 text-xs"><b className="text-fg">{a.kind} adapter</b> {a.adapter_id}: {a.description}. Environment: {a.environment}. Side effects: {a.side_effects}.{a.knobs.length ? ` Knobs: ${a.knobs.join(", ")}.` : ""}</li>)}</ul></Card>
          <Card><CardHeader title="Declared tools" />
            <ul className="divide-y divide-line">{r.tools.length === 0 ? <li className="px-5 py-3 text-sm text-faint">none declared</li> : r.tools.map((t) => (
              <li key={t.name} className="flex items-center justify-between px-5 py-2 text-sm"><span className="font-mono text-xs">{t.name}</span>
                <Badge tone={t.effect === "read" ? "ok" : t.effect === "unknown" ? "neutral" : "warn"}>{t.effect}</Badge></li>))}</ul></Card>
          <Card><CardHeader title="Configuration versions" />
            <ul className="divide-y divide-line">{data.config_versions.length === 0 ? <li className="px-5 py-3 text-sm text-faint">No registry versions (configuration not managed by AgentTrace)</li> : data.config_versions.map((v) => (
              <li key={v.version_id} className="flex justify-between px-5 py-2 text-sm"><span>v{v.version} <span className="text-xs text-faint">{v.source}</span></span><span className="text-xs text-muted">{ago(v.created_at)}</span></li>))}</ul></Card>
          {data.evaluations.recorded > 0 && <Card className="space-y-1 p-4 text-sm">
            <div>Agent-reported evaluations (claims by the agent, not AgentTrace verdicts): {data.evaluations.recorded} recorded.</div>
            {data.evaluations.scorable ? <>
              <div>Scorable (complete telemetry): <b>{data.evaluations.scorable.passed}</b> passed, <b>{data.evaluations.scorable.failed}</b> failed.</div>
              {(data.evaluations.not_scorable?.count ?? 0) > 0 && <div className="text-warn">Not scorable: {data.evaluations.not_scorable!.count} reported on runs with incomplete telemetry ({data.evaluations.not_scorable!.reported_passed} claimed pass).</div>}
              {(data.evaluations.telemetry_unknown ?? 0) > 0 && <div className="text-muted">Telemetry unknown: {data.evaluations.telemetry_unknown}.</div>}
            </> : <div>{data.evaluations.passed} passed, {data.evaluations.failed} failed.</div>}
          </Card>}
        </div>
      </div>
    </div>
  );
}
