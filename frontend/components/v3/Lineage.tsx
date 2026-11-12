"use client";

import { ArrowDown } from "lucide-react";
import { api, type Localization } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { Badge, Card, CardHeader } from "@/components/ui";

const TONE = { ok: "ok", corrupt: "bad", unverifiable: "warn", propagated: "violet", unchecked: "neutral" } as const;
const fmt = (v: unknown) => (v === null || v === undefined ? "—" : typeof v === "object" ? JSON.stringify(v) : String(v));

export default function LineagePanel({ traceId, onSpan }: { traceId: string; onSpan?: (id: string) => void }) {
  const { data } = useResource(() => api.get<Localization>(`/v3/traces/${traceId}/localization`), [traceId]);
  if (!data || data.status === "no_handoffs") return null;
  const r = data.root;
  return (
    <Card>
      <CardHeader title="Handoff lineage" subtitle="Each handoff is checked against evidence the checker resolves itself (cited sources, upstream payloads). Deterministic, not an AI diagnosis." />
      <div className="space-y-3 px-5 py-4 text-sm">
        <div className={`rounded-lg border p-3 text-xs ${data.status === "clean" ? "border-ok/30 bg-ok/5" : data.status === "unverifiable" ? "border-warn/30 bg-warn/5" : "border-bad/30 bg-bad/5"}`}>
          {data.status === "clean" ? <>All checked handoff fields verified.</> : r && <>
            <b className="text-fg">{data.status === "corruption_found" ? "Earliest corruption" : "Earliest unverifiable point"}:</b>{" "}
            <span className="font-mono">{r.agent}</span> → field <span className="font-mono">{r.field}</span>: {r.reason}
            {r.observed !== undefined && <> (observed {fmt(r.observed)}{r.expected !== undefined ? `, evidence says ${fmt(r.expected)}` : ""})</>}
            {r.span_id && <button className="ml-2 text-accent hover:underline" onClick={() => onSpan?.(r.span_id!)}>open span</button>}
            {r.downstream_corruption && <div className="mt-1 text-muted">Later corruption: {r.downstream_corruption.agent}.{r.downstream_corruption.field}: {r.downstream_corruption.reason}</div>}
          </>}
          {!!data.unchecked_schemas?.length && <div className="mt-1 text-faint">No trusted checker for: {data.unchecked_schemas.join(", ")}</div>}
        </div>
        <ol className="space-y-1">{data.chain.map((e, i) => (
          <li key={e.handoff_id}>
            {i > 0 && <ArrowDown className="mx-auto my-0.5 h-3 w-3 text-faint" />}
            <div className="rounded-lg border border-line bg-bg/50 p-2 text-xs">
              <div className="flex flex-wrap items-center gap-1.5"><b className="text-fg">{e.from_agent}</b> → <b className="text-fg">{e.to_agent}</b>
                {e.payload_schema && <Badge>{e.payload_schema}</Badge>}<Badge tone={TONE[e.status]}>{e.status}</Badge></div>
              <ul className="mt-1 space-y-0.5">{e.checks.map((c) => (
                <li key={c.field} className="flex flex-wrap gap-1.5"><Badge tone={TONE[c.status]}>{c.status}</Badge><span className="font-mono">{c.field}</span>
                  <span className="text-muted">{c.reason}</span>
                  {typeof c.evidence?.source_line === "string" && <span className="text-faint">source: “{c.evidence.source_line as string}” ({c.evidence.source_ref as string})</span>}</li>))}</ul>
            </div>
          </li>))}</ol>
      </div>
    </Card>
  );
}
