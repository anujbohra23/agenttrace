"use client";

import Link from "next/link";
import { ArrowRight } from "lucide-react";
import { api, type TraceEvents } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { Badge, Card, CardHeader } from "@/components/ui";

function val(v: unknown): string {
  if (v === null || v === undefined) return "—";
  return typeof v === "object" ? JSON.stringify(v).slice(0, 80) : String(v);
}

export default function CausalEvents({ traceId, onSpan }: { traceId: string; onSpan?: (id: string) => void }) {
  const { data } = useResource(() => api.get<TraceEvents>(`/v3/traces/${traceId}/events`), [traceId]);
  if (!data) return null;
  const empty = !data.tool_calls.length && !data.handoffs.length && !data.state_transitions.length && !data.metrics.length && !data.links.length && !data.incoming_links.length;
  if (empty) return null;
  const spanLink = (id: string | null) => id ? <button className="font-mono text-[11px] text-accent hover:underline" onClick={() => onSpan?.(id)}>{id.slice(0, 8)}</button> : <span className="text-faint">—</span>;
  return (
    <Card>
      <CardHeader title="Causal events" subtitle="Tool calls, handoffs, state changes and evaluations recorded for this run (as reported; nothing inferred)" />
      <div className="space-y-4 px-5 py-4 text-sm">
        {data.tool_calls.length > 0 && <div>
          <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-faint">Tool calls</div>
          <ul className="space-y-1.5">{data.tool_calls.map((t) => (
            <li key={t.id} className="flex flex-wrap items-center gap-1.5 text-xs">
              <span className="font-mono text-fg">{t.tool_name}</span>
              <Badge tone={t.effect === "read" ? "ok" : t.effect === "unknown" ? "neutral" : "warn"}>{t.effect}</Badge>
              <Badge tone={t.status === "ok" ? "ok" : t.status === "blocked" ? "violet" : t.status === "error" ? "bad" : "neutral"}>{t.status}</Badge>
              {t.simulated && <Badge tone="violet">simulated</Badge>}
              {t.enforcement === "enforced" && <Badge tone="info">policy enforced</Badge>}
              {t.effect !== "read" && <span className="text-muted">attempted {t.attempted ? "yes" : "no"} · effect applied {t.applied_effect === null ? "unknown" : t.applied_effect ? "yes" : "no"}</span>}
              {t.idempotency_key && <span className="font-mono text-[11px] text-faint">key {t.idempotency_key}</span>}
              {t.attempt > 1 && <Badge>attempt {t.attempt}</Badge>}
              <span className="text-faint">span</span>{spanLink(t.span_id)}
            </li>))}</ul></div>}
        {data.handoffs.length > 0 && <div>
          <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-faint">Handoffs</div>
          <ul className="space-y-2">{data.handoffs.map((h) => (
            <li key={h.id} className="rounded-lg border border-line bg-bg/50 p-2 text-xs">
              <div className="flex flex-wrap items-center gap-1.5"><b className="text-fg">{h.from_agent}</b><ArrowRight className="h-3 w-3 text-faint" /><b className="text-fg">{h.to_agent}</b>
                {h.payload_schema && <Badge>{h.payload_schema}</Badge>}<Badge tone={h.delivery === "delivered" ? "ok" : "warn"}>{h.delivery}</Badge>
                <span className="text-faint">from span</span>{spanLink(h.from_span_id)}</div>
              <div className="mt-1 flex flex-wrap gap-1.5">{h.fields.map((f) => <span key={f.name} className="rounded border border-line-2 px-1.5 py-0.5 font-mono text-[11px]">{f.name}={val(f.value)}{f.unit ? ` ${f.unit}` : <span className="text-warn"> (no unit)</span>}{f.source_ref ? <span className="text-faint"> ← {f.source_ref}</span> : null}</span>)}</div>
              {h.transformations.length > 0 && <div className="mt-1 text-faint">transformations: {h.transformations.join(", ")}</div>}
            </li>))}</ul></div>}
        {data.state_transitions.length > 0 && <div>
          <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-faint">State changes</div>
          <ul className="space-y-1">{data.state_transitions.map((x) => (
            <li key={x.id} className="text-xs"><span className="font-mono text-fg">{x.entity}</span> <Badge tone={x.observation === "captured" ? "ok" : "warn"}>{x.observation}</Badge>{" "}
              {x.changes.map((c) => <span key={c.field} className="mr-2 font-mono text-muted">{c.field}: {val(c.before)} → {val(c.after)}</span>)}</li>))}</ul></div>}
        {data.metrics.length > 0 && <div>
          <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-faint">Agent-reported metrics &amp; evaluations</div>
          <div className="flex flex-wrap gap-1.5">{data.metrics.map((m) => <Badge key={m.id} tone={m.passed === false ? "bad" : m.passed ? "ok" : "neutral"}>{m.name}{m.value !== null ? ` = ${m.value}${m.unit ? " " + m.unit : ""}` : ""}{m.passed !== null ? (m.passed ? " ✓" : " ✗") : ""}</Badge>)}</div></div>}
        {(data.links.length > 0 || data.incoming_links.length > 0) && <div className="text-xs text-muted">
          {data.links.filter((l) => l.to_trace_id).map((l) => <div key={l.id}>{l.link_type} → <Link href={`/runs/${l.to_trace_id}`} className="text-accent hover:underline">linked run {l.to_trace_id!.slice(0, 8)}</Link></div>)}
          {data.incoming_links.map((l) => <div key={l.id}>started by <Link href={`/runs/${l.from_trace_id}?span=${l.from_span_id}`} className="text-accent hover:underline">run {l.from_trace_id.slice(0, 8)}</Link> ({l.link_type})</div>)}
        </div>}
      </div>
    </Card>
  );
}
