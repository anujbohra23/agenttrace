"use client";

import Link from "next/link";
import { use, useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { ArrowLeft, Beaker, Stethoscope, XCircle } from "lucide-react";
import { api, newKey, type Diagnosis, type TraceDetail } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { isScoped, useAuth } from "@/lib/auth";
import { datetime, int, label, ms } from "@/lib/format";
import { KIND_COLORS } from "@/lib/colors";
import { Badge, Button, ButtonLink, Card, CardHeader, ErrorBox, IdChip, InfoNote, LoadingBlock, OutcomeBadge, StatusBadge, SyntheticBadge } from "@/components/ui";
import SpanTree, { kindLabel } from "@/components/SpanTree";
import SpanInspector from "@/components/SpanInspector";
import AnswerPanel from "@/components/AnswerPanel";
import EvaluatePanel from "@/components/EvaluatePanel";
import ReplayPanel from "@/components/autopilot/ReplayPanel";
import CausalEvents from "@/components/v3/CausalEvents";
import { TelemetryBadge } from "@/components/v3/Integrity";
import FindingsPanel from "@/components/v3/Findings";
import LineagePanel from "@/components/v3/Lineage";
import ReplayLab from "@/components/v3/ReplayLab";
import GuardrailPanel from "@/components/trace/GuardrailPanel";
import EvidencePanel from "@/components/trace/EvidencePanel";
import RawTrace from "@/components/trace/RawTrace";
import { configIdentity, guardEvidence, tracesApi } from "@/lib/traces";

export default function TracePage({ params }: { params: Promise<{ traceId: string }> }) {
  const { traceId } = use(params);
  const router = useRouter();
  const { data, error, loading, reload } = useResource(() => api.get<TraceDetail>(`/traces/${traceId}`), [traceId],
    { pollMs: 1500, pollWhile: (d) => d.trace.status === "RUNNING" });
  const [selected, setSelected] = useState<string | null>(null);
  const [diagError, setDiagError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const evalRuns = useResource(() => tracesApi.evaluationRuns(traceId), [traceId]);
  // P4-C: members limited to their own sources are not offered trace diagnosis, lineage localization or replay
  // (those routes are outside their allowlist; the API refuses them anyway).
  const scoped = isScoped(useAuth().me);
  const guard = useMemo(() => (data ? guardEvidence(data) : null), [data]);
  const identity = useMemo(() => (data ? configIdentity(data) : []), [data]);

  const earliestError = useMemo(() => {
    if (!data) return null;
    const errs = data.spans.filter((s) => s.status === "ERROR");
    const parents = new Set(errs.map((s) => s.parent_span_id));
    return errs.filter((s) => !parents.has(s.span_id)).sort((a, b) => a.offset_ms - b.offset_ms)[0] ?? null;
  }, [data]);

  useEffect(() => {
    if (!data || selected) return;
    const fromUrl = new URLSearchParams(window.location.search).get("span");
    const wanted = fromUrl && data.spans.some((s) => s.span_id === fromUrl) ? fromUrl : null;
    setSelected(wanted ?? earliestError?.span_id ?? data.spans[0]?.span_id ?? null);
  }, [data, selected, earliestError]);

  if (error) return <div className="mx-auto max-w-7xl"><ErrorBox error={error} onRetry={reload} title="Could not load trace" /></div>;
  if (loading && !data) return <LoadingBlock rows={8} />;
  if (!data) return null;
  const t = data.trace;
  const running = t.status === "RUNNING";
  const totalMs = t.duration_ms ?? Math.max(...data.spans.map((s) => s.offset_ms + (s.duration_ms ?? 0)), 1);
  const span = data.spans.find((s) => s.span_id === selected) ?? null;
  const breakdown = Object.entries(data.kind_breakdown).filter(([k]) => k !== "agent" && k !== "node").sort((a, b) => b[1].total_ms - a[1].total_ms);
  const canDiagnose = !running && t.agent_id !== "failure_investigator" && !scoped;

  async function diagnose() {
    setStarting(true); setDiagError(null);
    try {
      const d = await api.post<Diagnosis>("/diagnoses", { trace_id: t.trace_id, use_llm: true }, newKey("diag"));
      router.push(`/diagnoses/${d.diagnosis_id}`);
    } catch (e) { setDiagError((e as Error).message); setStarting(false); }
  }

  return (
    <div className="mx-auto max-w-[1400px]">
      <Link href="/runs" className="mb-3 inline-flex items-center gap-1 text-xs text-muted hover:text-fg"><ArrowLeft className="h-3 w-3" aria-hidden />All traces</Link>
      <div className="mb-5 flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0 max-w-4xl">
          <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
            <Link href={`/agents/${encodeURIComponent(t.agent_id)}`} className="font-medium text-fg hover:underline">{t.agent_id}</Link>
            <span className="text-faint">v{t.agent_version}</span>{t.source && <span className="text-faint" title="the source that sent this trace">· {t.source}</span>}
            ·<span>{t.name}</span>·<span>trace</span><IdChip id={t.trace_id} n={12} />
            <SyntheticBadge fault={t.synthetic_fault} />
            <TelemetryBadge status={t.telemetry_status} issues={t.telemetry_issues} />
            {t.environment && t.environment !== "legacy_unknown" && <Badge tone={t.environment === "sandbox" || t.environment === "replay" ? "violet" : "neutral"} title={`source: ${t.source ?? "unknown"}`}>{t.environment}</Badge>}
            {t.experiment_id && <Link href={`/experiments/${t.experiment_id}`}><Badge tone="accent">part of an experiment</Badge></Link>}
            {t.eval_run_id && <Link href={`/evaluations/${t.eval_run_id}`}><Badge tone="accent">part of an evaluation run</Badge></Link>}
          </div>
          {/* W0: a trace without a recorded input (e.g. some SDK runs) still gets a page heading */}
          <h1 className="mt-1.5 text-xl font-semibold leading-snug tracking-tight">
            {t.input_preview || <span className="text-muted">{t.name || "Trace"} · no recorded input</span>}
          </h1>
        </div>
        <div className="flex items-center gap-2">
          {t.evaluation && <OutcomeBadge passed={t.evaluation.passed} correctness={t.evaluation.correctness} />}
          {canDiagnose && <Button scope="operate" onClick={diagnose} disabled={starting} variant={t.status !== "COMPLETED" || t.error_span_count ? "primary" : "secondary"}>
            <Stethoscope className="h-4 w-4" />{starting ? "Starting…" : "Diagnose this run"}</Button>}
        </div>
      </div>
      {diagError && <div className="mb-4"><ErrorBox error={{ message: diagError }} title="Could not start diagnosis" /></div>}

      <div className="mb-5 grid grid-cols-2 gap-px overflow-hidden rounded-xl border border-line bg-line sm:grid-cols-4 lg:grid-cols-9">
        {[
          ["Status", <StatusBadge key="s" status={t.status} />],
          ["Duration", running ? "running…" : ms(t.duration_ms)],
          ["Config", <span key="c" title={t.config_version?.basis}>{t.config_version?.label ?? "unknown"}</span>],
          ["Model", <span key="m" className="font-mono text-xs">{t.model_name ?? "none"}</span>],
          ["Retrieval", label(t.retrieval_strategy)],
          ["Spans", t.span_count || data.spans.length],
          ["LLM calls / tool executions", <span key="lt">{t.llm_call_count} / {t.tool_execution_count ?? t.tool_call_count}
            <span className="text-faint" title="tool spans, including tools nested inside another tool's span"> · {t.tool_call_count} tool span{t.tool_call_count === 1 ? "" : "s"}</span></span>],
          ["Tokens in / out", `${int(t.input_tokens)} / ${int(t.output_tokens)}`],
          ["Started", datetime(t.started_at)],
        ].map(([k, v], i) => (
          <div key={i} className="bg-panel px-4 py-3"><div className="text-[11px] text-faint">{k}</div><div className="mt-1 truncate text-sm">{v}</div></div>
        ))}
      </div>

      {identity.length > 0 && (
        <dl className="mb-5 flex flex-wrap gap-x-6 gap-y-1.5 rounded-xl border border-line bg-panel px-4 py-2.5 text-xs" data-testid="config-identity">
          {identity.map((i) => (
            <div key={`${i.label}-${i.value}`} className="flex min-w-0 items-center gap-1.5" title={i.basis}>
              <dt className="text-faint">{i.label}</dt>
              <dd className="min-w-0 truncate font-mono text-fg">{/^[0-9a-f]{64}$/.test(i.value) ? <IdChip id={i.value} n={12} title={`${i.value} · ${i.basis}`} /> : i.value}</dd>
            </div>
          ))}
        </dl>
      )}

      {running && <div className="mb-5"><InfoNote>This execution is running. Spans appear here as they are recorded (refreshing every 1.5 s).</InfoNote></div>}

      {(t.status !== "COMPLETED" && !running) && (
        <div role="alert" className="mb-5 flex flex-wrap items-start gap-3 rounded-xl border border-bad/30 bg-bad/5 px-4 py-3">
          <XCircle className="mt-0.5 h-5 w-5 text-bad" />
          <div className="min-w-0 flex-1">
            <div className="font-medium text-bad">{t.status === "TIMED_OUT" ? "Execution timed out" : "Execution failed"} · {label(t.error_category)}</div>
            <div className="mt-0.5 break-words text-sm text-muted">{t.error_message}</div>
            {earliestError && <button className="mt-1.5 text-xs text-accent hover:underline" onClick={() => setSelected(earliestError.span_id)}>
              Error originated in <span className="font-mono">{earliestError.name}</span> at +{ms(earliestError.offset_ms)} → inspect span</button>}
          </div>
        </div>
      )}
      {t.status === "COMPLETED" && t.error_span_count > 0 && earliestError && (
        <div className="mb-5 flex items-start gap-3 rounded-xl border border-warn/30 bg-warn/5 px-4 py-3 text-sm">
          <XCircle className="mt-0.5 h-4 w-4 text-warn" />
          <div>The run completed, but {t.failed_tool_execution_count ? <><b>{t.failed_tool_execution_count}</b> tool execution{t.failed_tool_execution_count === 1 ? "" : "s"} failed ({t.error_span_count} error span{t.error_span_count === 1 ? "" : "s"})</> : <><b>{t.error_span_count}</b> span(s) recorded problems</>}: <span className="text-warn">{label(earliestError.error_category)}</span> in <button className="font-mono text-accent hover:underline" onClick={() => setSelected(earliestError.span_id)}>{earliestError.name}</button>. {earliestError.error_message}</div>
        </div>
      )}

      {guard?.present && <div className="mb-5"><GuardrailPanel g={guard} judgments={evalRuns} onSpan={setSelected} /></div>}

      <div className="grid gap-5 xl:grid-cols-[1fr_400px]">
        <Card className="min-w-0">
          <CardHeader title="Execution timeline" subtitle="Hierarchical spans (LangGraph nodes → LLM / tool calls → retrieval stages) with a waterfall of when each ran. Click a row to inspect it." />
          <SpanTree spans={data.spans} totalMs={totalMs} selected={selected} onSelect={setSelected} running={running} />
        </Card>
        <Card className="min-w-0 xl:sticky xl:top-4 xl:self-start">
          <CardHeader title="Span details" />
          <SpanInspector span={span} />
        </Card>
      </div>

      <div className="mt-5 grid gap-5 lg:grid-cols-[1fr_360px]">
        <div className="space-y-5 min-w-0">
          <FindingsPanel traceId={t.trace_id} onSpan={setSelected} />
          {!scoped && <LineagePanel traceId={t.trace_id} onSpan={setSelected} />}
          {!scoped && t.environment && t.environment !== "legacy_unknown" && <ReplayLab traceId={t.trace_id} agentId={t.agent_id} config={(data.config ?? {}) as Record<string, unknown>} />}
          <CausalEvents traceId={t.trace_id} onSpan={setSelected} telemetryStatus={t.telemetry_status} />
          {data.execution?.output && "answer" in data.execution.output && <AnswerPanel output={data.execution.output} />}
          {data.execution?.output?.ranked_passage_ids && (
            <Card><CardHeader title="Ranked passages" subtitle="Retrieval probe output (no LLM)" />
              <ol className="divide-y divide-line">{data.execution.output.ranked_passage_ids.map((p, i) => <li key={p} className="flex gap-3 px-5 py-2 text-sm"><span className="w-6 text-right tabular-nums text-faint">{i + 1}</span><span className="font-mono text-xs">{p}</span></li>)}</ol>
            </Card>)}
        </div>
        <div className="space-y-5">
          <EvidencePanel detail={data} runs={evalRuns} />
          <Card>
            <CardHeader title="Where the time went" subtitle="Total time inside each span kind (nested kinds overlap)" />
            <ul className="space-y-2.5 px-5 py-4">
              {breakdown.map(([k, v]) => (
                <li key={k}>
                  <div className="flex justify-between text-xs"><span className="text-muted">{kindLabel[k] ?? k} · {v.count}×</span><span className="tabular-nums">{ms(v.total_ms)}</span></div>
                  <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-panel-2"><div className="h-full rounded-full" style={{ width: `${Math.min(100, (v.total_ms / totalMs) * 100)}%`, background: KIND_COLORS[k] }} /></div>
                </li>
              ))}
            </ul>
          </Card>
          {data.execution && !running && <EvaluatePanel executionId={data.execution.execution_id} evaluation={t.evaluation} />}
          {t.agent_id === "research_agent" && !running && <ReplayPanel traceId={t.trace_id} failed={t.status !== "COMPLETED" || t.error_span_count > 0 || t.evaluation?.passed === false} />}
          {data.diagnoses.length > 0 && (
            <Card>
              <CardHeader title="Diagnoses of this run" />
              <ul className="divide-y divide-line">{data.diagnoses.map((d) => (
                <li key={d.diagnosis_id}><Link href={`/diagnoses/${d.diagnosis_id}`} className="flex items-center justify-between px-5 py-2.5 text-sm hover:bg-panel-2/60">
                  <span className="flex items-center gap-2"><Stethoscope className="h-3.5 w-3.5 text-faint" />{d.method === "hybrid" ? "Rules + model" : d.method ? label(d.method) : "diagnosis"}</span><StatusBadge status={d.status} /></Link></li>))}
              </ul>
            </Card>)}
          {t.eval_run_id && <ButtonLink href={`/evaluations/${t.eval_run_id}`}><Beaker className="h-4 w-4" />Open evaluation run</ButtonLink>}
        </div>
      </div>
      <div className="mt-5"><RawTrace detail={data} /></div>
    </div>
  );
}
