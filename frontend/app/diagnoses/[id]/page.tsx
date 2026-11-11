"use client";

import Link from "next/link";
import { use } from "react";
import { ArrowLeft, Bot, CheckCircle2, Eye, FlaskConical, Lightbulb, ListChecks, ScrollText, Wrench, XCircle } from "lucide-react";
import { api, type Diagnosis, type Finding } from "@/lib/api";
import { isActive, useResource } from "@/lib/hooks";
import { label, ms, pct } from "@/lib/format";
import { Badge, ButtonLink, Card, CardHeader, ErrorBox, IdChip, InfoNote, LoadingBlock, PageHeader, StatusBadge, SyntheticBadge } from "@/components/ui";

const METHOD: Record<string, string> = { deterministic: "Deterministic rules", model_inferred: "Model-inferred",
  hybrid: "Deterministic + model-inferred", none: "No failure to explain" };

function Confidence({ v, method }: { v: number; method: string }) {
  return (
    <div title={method === "model_inferred" ? "Model-reported confidence, capped at 80% and not calibrated" : "Rule-based: the cause is recorded in the trace"}>
      <div className="flex justify-between text-[11px] text-muted"><span>confidence</span><span className="tabular-nums">{pct(v)}</span></div>
      <div className="mt-1 h-1.5 w-32 overflow-hidden rounded-full bg-panel-2"><div className={`h-full rounded-full ${method === "deterministic" ? "bg-info" : "bg-accent-2"}`} style={{ width: `${v * 100}%` }} /></div>
    </div>
  );
}

function FindingCard({ f, traceId, primary }: { f: Finding; traceId: string; primary?: boolean }) {
  const det = f.method === "deterministic";
  return (
    <Card className={primary ? "border-accent/40" : f.contradicted_by ? "opacity-70" : ""}>
      {f.contradicted_by && <div className="rounded-t-xl border-b border-warn/30 bg-warn/10 px-5 py-2 text-xs text-warn">Contradicted by recorded evidence: {f.contradicted_by}. Shown for transparency; not a supported conclusion.</div>}
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line px-5 py-3.5">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            {primary && <Badge tone="accent">Primary finding</Badge>}
            <Badge tone={det ? "info" : "violet"}>{det ? <ListChecks className="h-3 w-3" /> : <Bot className="h-3 w-3" />}{det ? `Deterministic rule ${f.rule_id ?? ""}` : "Model-inferred hypothesis"}</Badge>
            <Badge tone={f.severity === "critical" ? "bad" : f.severity === "high" ? "warn" : "neutral"}>{f.severity}</Badge>
          </div>
          <h3 className="mt-2 text-base font-semibold">{f.title}{label(f.category) !== f.title && <span className="font-normal text-muted"> · {label(f.category)}</span>}</h3>
        </div>
        <Confidence v={f.confidence} method={f.method} />
      </div>
      <div className="grid gap-px bg-line md:grid-cols-2">
        <div className="bg-panel px-5 py-4">
          <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-info"><Eye className="h-3.5 w-3.5" />{det ? "Observed in the trace" : "Evidence cited by the model"}</div>
          <p className="text-sm leading-relaxed">{f.observed}</p>
          {f.evidence_span_ids.length > 0 && <div className="mt-2.5 flex flex-wrap items-center gap-1.5 text-xs text-muted">Supporting spans:
            {f.evidence_span_ids.map((s) => <Link key={s} href={`/runs/${traceId}?span=${s}`} className="rounded bg-panel-2 px-1.5 py-0.5 font-mono text-[11px] text-accent hover:underline">{s.slice(0, 8)}</Link>)}</div>}
          {f.evidence.length > 0 && <ul className="mt-2 space-y-1">{f.evidence.map((e, i) => <li key={i} className="break-words font-mono text-[11px] text-faint">{e}</li>)}</ul>}
        </div>
        <div className="bg-panel px-5 py-4">
          <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-accent-2"><Lightbulb className="h-3.5 w-3.5" />Root-cause hypothesis (interpretation)</div>
          <p className="text-sm leading-relaxed">{f.hypothesis}</p>
          {f.alternatives.length > 0 && <><div className="mt-3 text-[11px] font-medium text-faint">Alternative explanations</div>
            <ul className="mt-1 list-disc space-y-0.5 pl-4 text-xs text-muted">{f.alternatives.map((a, i) => <li key={i}>{a}</li>)}</ul></>}
        </div>
      </div>
      <div className="grid gap-px rounded-b-xl bg-line md:grid-cols-2">
        <div className="bg-panel px-5 py-3.5"><div className="mb-1 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted"><FlaskConical className="h-3.5 w-3.5" />Suggested verification</div><p className="text-sm text-muted">{f.verification}</p></div>
        <div className="bg-panel px-5 py-3.5"><div className="mb-1 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted"><Wrench className="h-3.5 w-3.5" />Recommended remediation</div><p className="text-sm text-muted">{f.remediation} <span className="text-faint">(not yet validated)</span></p></div>
      </div>
    </Card>
  );
}

export default function DiagnosisPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { data, error, reload } = useResource(() => api.get<Diagnosis>(`/diagnoses/${id}`), [id], { pollMs: 1000, pollWhile: (d) => isActive(d.status) });
  if (error) return <ErrorBox error={error} onRetry={reload} />;
  if (!data) return <LoadingBlock rows={6} />;
  const r = data.report;
  const ref = r?.reference?.successful as { found?: boolean; reference_trace_id?: string; same_question?: boolean; config_differences?: Record<string, { this: unknown; reference: unknown }>; node_path?: { this: string[]; reference: string[] } } | undefined;

  return (
    <div className="mx-auto max-w-6xl">
      <Link href="/diagnoses" className="mb-3 inline-flex items-center gap-1 text-xs text-muted hover:text-fg"><ArrowLeft className="h-3 w-3" />Diagnoses</Link>
      <PageHeader eyebrow="Diagnosis workspace" title={data.target?.input_preview ?? "Diagnosis"}
        description={<span className="flex flex-wrap items-center gap-2">Run <Link href={`/runs/${data.target_trace_id}`} className="text-accent hover:underline">trace <span className="font-mono">{data.target_trace_id.slice(0, 8)}</span></Link> · <StatusBadge status={data.target?.status} /><SyntheticBadge fault={data.target?.synthetic_fault} /></span>}
        right={<>{r?.failure_observed && <ButtonLink href={`/autopilot?trace=${data.target_trace_id}`} size="sm" variant="primary">Test this hypothesis</ButtonLink>}{data.investigator_trace_id && <ButtonLink href={`/runs/${data.investigator_trace_id}`} size="sm"><ScrollText className="h-3.5 w-3.5" />Investigator&apos;s own trace</ButtonLink>}<StatusBadge status={data.status} /></>} />

      {isActive(data.status) && <Card className="p-6 text-sm text-muted">The Failure Investigator is gathering evidence from the trace… (deterministic diagnoses finish in about a second; model-assisted ones take 20–60 s)</Card>}
      {data.status === "FAILED" && <ErrorBox error={{ message: data.error_message ?? "unknown error" }} title="The diagnosis itself failed" />}

      {r && <div className="space-y-5">
        <Card className="p-5">
          <div className="flex flex-wrap items-start gap-3">
            {r.failure_observed ? <XCircle className="mt-0.5 h-5 w-5 text-bad" /> : <CheckCircle2 className="mt-0.5 h-5 w-5 text-ok" />}
            <div className="min-w-0 flex-1">
              <div className="text-[11px] font-semibold uppercase tracking-wide text-faint">Observed failure</div>
              <p className="mt-1 text-base">{r.summary}</p>
              <div className="mt-3 flex flex-wrap gap-2 text-xs">
                <Badge tone={r.method === "deterministic" ? "info" : r.method === "none" ? "neutral" : "violet"}>Method: {METHOD[r.method] ?? r.method}</Badge>
                <Badge>{r.llm.used ? `LLM consulted (${r.llm.model})` : "No LLM call"}</Badge>
                <Badge>{r.observed_facts.failed_span_count} failed spans · {r.observed_facts.tool_calls} tool calls · {r.observed_facts.llm_calls} LLM calls</Badge>
              </div>
              <p className="mt-2 text-xs text-muted">{r.llm.reason}</p>
            </div>
          </div>
          {r.synthetic_fault && <div className="mt-4"><InfoNote tone="violet">This run used the synthetic fault <b>{label(r.synthetic_fault)}</b>. The investigator was <i>not</i> told about the injection; its reasoning uses only spans, tool results and evaluation records.</InfoNote></div>}
        </Card>

        {r.findings.length === 0 && r.failure_observed && <Card className="p-5 text-sm text-muted">No rule matched and no model hypothesis was produced. Category: unknown cause.</Card>}
        {r.primary_finding && <FindingCard f={r.primary_finding} traceId={data.target_trace_id} primary />}
        {r.findings.slice(1).map((f, i) => <FindingCard key={i} f={f} traceId={data.target_trace_id} />)}

        <div className="grid gap-5 lg:grid-cols-2">
          <Card>
            <CardHeader title="Evidence timeline" subtitle="Failed and supporting spans, in execution order (facts)" />
            {r.evidence_timeline.length === 0 ? <p className="px-5 py-4 text-sm text-muted">No error spans recorded.</p> : (
              <ol className="relative space-y-0 px-5 py-4">
                {r.evidence_timeline.map((e, i) => (
                  <li key={i} className="relative border-l border-line pb-4 pl-5 last:pb-0">
                    <span className={`absolute -left-[5px] top-1.5 h-2.5 w-2.5 rounded-full ${e.status === "ERROR" ? "bg-bad" : "bg-info"}`} />
                    <div className="flex flex-wrap items-center gap-2 text-xs"><span className="tabular-nums text-faint">{e.offset_ms !== null ? `+${ms(e.offset_ms)}` : ""}</span>
                      <Link href={`/runs/${data.target_trace_id}?span=${e.span_id}`} className="font-mono text-accent hover:underline">{e.name}</Link>
                      {e.error_category && <Badge tone="bad">{label(e.error_category)}</Badge>}
                      {r.observed_facts.earliest_error?.span_id === e.span_id && <Badge tone="warn">earliest error</Badge>}</div>
                    {e.error_message && <div className="mt-0.5 break-words text-xs text-muted">{e.error_message}</div>}
                  </li>
                ))}
              </ol>
            )}
            {r.observed_facts.error_chain.length > 1 && <div className="border-t border-line px-5 py-3 text-xs text-muted">Error propagation: <span className="font-mono">{r.observed_facts.error_chain.map((s) => s.slice(0, 6)).join(" → ")}</span> (origin → root)</div>}
          </Card>
          <Card>
            <CardHeader title="Comparison with a successful run" subtitle="Most recent successful trace of the same agent (same question preferred)" />
            {!ref?.found ? <p className="px-5 py-4 text-sm text-muted">No successful reference trace available.</p> : (
              <div className="space-y-3 px-5 py-4 text-sm">
                <div className="flex items-center gap-2">Reference <Link className="text-accent hover:underline" href={`/runs/${ref.reference_trace_id}`}>trace <span className="font-mono">{ref.reference_trace_id?.slice(0, 8)}</span></Link>{ref.same_question ? <Badge tone="ok">same question</Badge> : <Badge>different question</Badge>}</div>
                <div><div className="text-[11px] text-faint">Node path — this run</div><div className="font-mono text-xs">{ref.node_path?.this.map((n) => n.replace("node.", "")).join(" → ") || "—"}</div></div>
                <div><div className="text-[11px] text-faint">Node path — reference</div><div className="font-mono text-xs text-muted">{ref.node_path?.reference.map((n) => n.replace("node.", "")).join(" → ")}</div></div>
                {ref.config_differences && Object.keys(ref.config_differences).length > 0 && <div><div className="text-[11px] text-faint">Configuration differences</div>
                  <ul className="mt-1 space-y-0.5 font-mono text-[11px]">{Object.entries(ref.config_differences).map(([k, v]) => <li key={k}><span className="text-muted">{k}:</span> {String(v.this)} <span className="text-faint">vs</span> {String(v.reference)}</li>)}</ul></div>}
              </div>
            )}
          </Card>
        </div>
        {r.llm.used && r.llm.rejected_span_refs.length > 0 && <InfoNote tone="warn">The model cited {r.llm.rejected_span_refs.length} span ID(s) that do not exist in this trace ({r.llm.rejected_span_refs.join(", ")}). They were removed and the affected hypotheses down-weighted.</InfoNote>}
        <InfoNote>{r.validation_note} To validate a recommendation, run an experiment comparing the current configuration with the proposed fix.</InfoNote>
        <div className="text-xs text-faint">Diagnosis <IdChip id={data.diagnosis_id} /></div>
      </div>}
    </div>
  );
}
