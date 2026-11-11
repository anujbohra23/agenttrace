"use client";

import Link from "next/link";
import { Stethoscope } from "lucide-react";
import { api, type Diagnosis, type Page } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { ago, label, pct } from "@/lib/format";
import { Badge, ButtonLink, Card, CardHeader, Empty, ErrorBox, LoadingBlock, PageHeader, StatusBadge, SyntheticBadge, Td, Th } from "@/components/ui";

export default function DiagnosesPage() {
  const { data, error, loading, reload } = useResource(() => api.get<Page<Diagnosis>>("/diagnoses"), [], { pollMs: 4000 });
  return (
    <div className="mx-auto max-w-7xl">
      <PageHeader eyebrow="Failure diagnosis" title="Why did a run fail?"
        description="The Failure Investigator is a separate LangGraph agent with read-only access to recorded traces and evaluations. Objective failures (timeouts, HTTP 429, schema errors, invalid citations, budget exhaustion) are identified by deterministic rules; the LLM is consulted only when those cannot explain the outcome, and its claims are checked against the trace."
        right={<ButtonLink href="/runs?issues=1">Find a failed run</ButtonLink>} />
      <ErrorBox error={error} onRetry={reload} />
      <Card>
        <CardHeader title="Diagnoses" subtitle="Start one from any trace with the “Diagnose this run” button" />
        {loading && !data ? <LoadingBlock rows={4} /> : data?.items.length === 0 ? (
          <Empty title="No diagnoses yet" icon={<Stethoscope className="h-6 w-6" />} action={<ButtonLink href="/playground" variant="primary">Run a synthetic failure</ButtonLink>}>
            In the playground, pick a failure injection (e.g. “Tool timeout”), run it, then press “Diagnose failure”.
          </Empty>
        ) : (
          <div className="overflow-x-auto"><table className="w-full min-w-[760px]">
            <thead className="border-b border-line"><tr><Th>Diagnosed run</Th><Th>Status</Th><Th>Primary finding</Th><Th>Method</Th><Th className="text-right">Confidence</Th><Th>Created</Th></tr></thead>
            <tbody className="divide-y divide-line">{data?.items.map((d) => (
              <tr key={d.diagnosis_id} className="hover:bg-panel-2/60">
                <Td className="max-w-[340px]"><Link href={`/diagnoses/${d.diagnosis_id}`} className="line-clamp-1 hover:text-accent">{d.target?.input_preview ?? d.target_trace_id}</Link>
                  <div className="mt-0.5 flex gap-1.5"><StatusBadge status={d.target?.status} /><SyntheticBadge fault={d.target?.synthetic_fault} /></div></Td>
                <Td><StatusBadge status={d.status} /></Td>
                <Td>{d.primary ? <span className="text-sm">{label(d.primary.category)}</span> : <span className="text-xs text-muted">{d.summary ? "no failure found" : "—"}</span>}</Td>
                <Td>{d.method && d.method !== "none" ? <Badge tone={d.method === "deterministic" ? "info" : "violet"}>{{ deterministic: "Deterministic", model_inferred: "Model-inferred", hybrid: "Rules + model" }[d.method] ?? d.method}</Badge> : "—"}</Td>
                <Td className="text-right tabular-nums">{d.primary ? pct(d.primary.confidence) : "—"}</Td>
                <Td className="text-xs text-muted">{ago(d.created_at)}</Td>
              </tr>))}
            </tbody></table></div>
        )}
      </Card>
    </div>
  );
}
