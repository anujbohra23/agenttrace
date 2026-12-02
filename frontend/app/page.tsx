"use client";

import Link from "next/link";
import { Activity, AlertTriangle, ArrowRight, CheckCircle2, Clock, FlaskConical, Play, Wrench } from "lucide-react";
import { api, type Overview } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { ago, int, label, ms, pct } from "@/lib/format";
import { Badge, ButtonLink, Card, CardHeader, Empty, ErrorBox, LoadingBlock, PageHeader, Stat, StatusBadge } from "@/components/ui";
import { CategoryBars, DailyRuns } from "@/components/charts";
import TraceTable from "@/components/TraceTable";
import { WorkspaceSummary } from "@/components/home/WorkspaceSummary";
import { isScoped, modelFeatures, useAuth } from "@/lib/auth";

const STEPS = [
  { n: 1, title: "Run an agent", body: "Ask the research agent a question in the playground.", href: "/playground" },
  { n: 2, title: "Inspect its trace", body: "Every LLM call, tool call and retrieval stage is a span.", href: "/runs" },
  { n: 3, title: "Evaluate", body: "Score runs against a frozen, versioned dataset.", href: "/evaluations" },
  { n: 4, title: "Diagnose failures", body: "Evidence-linked root cause analysis of a failed run.", href: "/diagnoses" },
  { n: 5, title: "Compare experiments", body: "Paired A/B comparison of configurations.", href: "/experiments" },
];

export default function OverviewPage() {
  const { me } = useAuth();
  return isScoped(me) ? <ScopedHome sources={me?.sources ?? []} modelsOn={modelFeatures(me)} /> : <WorkspaceOverview />;
}

const SCOPED_STEPS = [
  { title: "Create a key", body: "An SDK key bound to one of your sources.", href: "/settings/keys" },
  { title: "Connect your agent", body: "Instrument it with the SDK and send a first trace.", href: "/onboarding" },
  { title: "Inspect its traces", body: "Every recorded run, its spans, tool calls and findings.", href: "/runs" },
  { title: "Evaluate", body: "A versioned dataset, a scoring suite and a gate verdict.", href: "/agent-evaluations" },
  { title: "Release readiness", body: "Held-out validations and reviewed release proposals.", href: "/release" },
];

/** P4-C: the home page of a member limited to their own sources (the workspace overview spans every source). */
function ScopedHome({ sources, modelsOn }: { sources: string[]; modelsOn: boolean }) {
  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader title="Your workspace" description="You see and work with the records of your own sources only." />
      <Card className="mb-4"><CardHeader title="Your sources" subtitle="Assigned by an administrator. Keys you create can only send and read these sources." />
        <div className="flex flex-wrap gap-2 px-4 pb-4" data-testid="my-sources">
          {sources.map((s) => <Badge key={s} tone="info" className="font-mono">{s}</Badge>)}</div></Card>
      {!modelsOn && <Card className="mb-4"><CardHeader title="Model-backed features are off in this deployment"
        subtitle="Agent diagnoses, AI-generated proposals and improvement loops need a configured model; they are refused, never simulated. Evaluations, gates, human-authored proposals and release readiness work without one." /></Card>}
      <ol className="grid gap-3 sm:grid-cols-2">
        {SCOPED_STEPS.map((st, i) => (
          <li key={st.href}><Link href={st.href} className="block rounded-xl border border-line bg-panel p-4 hover:border-accent/50">
            <div className="text-xs text-faint">Step {i + 1}</div>
            <div className="mt-0.5 flex items-center gap-1.5 font-medium">{st.title}<ArrowRight className="h-3.5 w-3.5" /></div>
            <p className="mt-1 text-sm text-muted">{st.body}</p></Link></li>))}
      </ol>
    </div>
  );
}

function WorkspaceOverview() {
  const { data, error, loading, reload } = useResource(() => api.get<Overview>("/metrics/overview"), [], { pollMs: 10000 });
  return (
    <div className="mx-auto max-w-7xl">
      <PageHeader title="Overview" description="What needs attention across your agents, then the built-in research agent's health. Every number comes from recorded data." />
      <WorkspaceSummary />
      <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
        <div><h2 className="text-sm font-semibold">Built-in research agent</h2>
          <p className="text-xs text-muted">Computed from the research agent&apos;s execution traces, including evaluation and experiment runs; synthetic failure runs are included and labelled.</p></div>
        <ButtonLink href="/playground" variant="secondary"><Play className="h-4 w-4" />Run the agent</ButtonLink>
      </div>
      <ErrorBox error={error} onRetry={reload} title="Could not load metrics" />
      {loading && !data && <LoadingBlock rows={4} />}
      {data && data.total_executions === 0 && (
        <Card className="mb-6"><Empty title="No executions recorded yet" icon={<Activity className="h-6 w-6" />}
          action={<ButtonLink href="/playground" variant="primary">Open the playground</ButtonLink>}>
          AgentTrace only shows real, recorded runs. Start one in the playground or run <code className="font-mono text-xs">scripts/seed_demo.py</code>.
        </Empty></Card>
      )}
      {data && data.total_executions > 0 && (
        <>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
            <Stat label="Executions" value={int(data.total_executions)} hint={data.running ? `${data.running} running now` : `${data.synthetic_fault_runs} synthetic-fault runs`} icon={<Activity className="h-3.5 w-3.5" />} />
            {/* M1 PR 4: completion is not task correctness; complete telemetry means no known gaps, not full disclosure. */}
            <Stat label="Completed" value={pct(data.success_rate, 1)} tone="ok" hint={`${data.completed} of ${data.total_executions} runs finished without an execution error (not a correctness measure)`} icon={<CheckCircle2 className="h-3.5 w-3.5" />} />
            <Stat label="Completed · complete telemetry" value={int(data.completed_with_complete_telemetry ?? 0)}
              hint={data.telemetry ? `${data.telemetry.incomplete} incomplete · ${data.telemetry.unknown} unknown (built-in runs don't track telemetry)` : "unknown"} icon={<CheckCircle2 className="h-3.5 w-3.5" />} />
            <Stat label="Failure rate" value={pct(data.failure_rate, 1)} tone={data.failed ? "bad" : undefined} hint={`${data.failed} failed · ${data.completed_with_issues} with error spans`} icon={<AlertTriangle className="h-3.5 w-3.5" />} />
            <Stat label="Latency avg" value={ms(data.latency_ms.avg)} hint={`p50 ${ms(data.latency_ms.p50)} · p95 ${ms(data.latency_ms.p95)}`} icon={<Clock className="h-3.5 w-3.5" />} />
            <Stat label="Tool executions" value={int(data.tool_executions?.total ?? data.tool_calls)} hint={data.tool_executions ? `${int(data.tool_executions.failed)} failed · ${int(data.tool_calls)} tool spans · ${int(data.llm_calls)} LLM calls` : `${int(data.llm_calls)} LLM calls`} icon={<Wrench className="h-3.5 w-3.5" />} />
          </div>

          <div className="mt-5 grid gap-5 lg:grid-cols-3">
            <Card className="lg:col-span-2">
              <CardHeader title="Executions per day" subtitle="Completed vs failed (terminal runs only)" />
              <div className="px-3 py-3">{data.daily.length ? <DailyRuns data={data.daily} /> : <Empty title="No data" />}</div>
            </Card>
            <Card>
              <CardHeader title="Failure distribution" subtitle="Error category of failed executions" />
              <div className="px-3 py-3">
                {data.failure_distribution.length ? <CategoryBars data={data.failure_distribution} color="#e66767" height={180} />
                  : <Empty title="No failed executions">Every recorded run completed.</Empty>}
              </div>
            </Card>
          </div>

          <div className="mt-5 grid gap-5 lg:grid-cols-3">
            <Card className="lg:col-span-2">
              <CardHeader title="Recent executions" subtitle="Click a run to open its trace" right={<ButtonLink href="/runs" size="sm" variant="ghost">All runs <ArrowRight className="h-3 w-3" /></ButtonLink>} />
              <TraceTable traces={data.recent} compact />
            </Card>
            <div className="space-y-5">
              <Card>
                <CardHeader title="Evaluation failures" subtitle="Why scored cases failed (all eval runs)" />
                <div className="px-3 py-3">
                  {data.eval_failure_distribution.length ? <CategoryBars data={data.eval_failure_distribution} height={140} />
                    : <Empty title="No failed evaluation cases yet" />}
                </div>
              </Card>
              <Card>
                <CardHeader title="Model usage" subtitle="Traces by model; tokens as reported by the provider" />
                <ul className="divide-y divide-line">
                  {data.model_usage.map((m) => (
                    <li key={m.model} className="flex items-center justify-between px-5 py-2.5 text-sm">
                      <span className="font-mono text-xs text-fg">{m.model}</span>
                      <span className="text-xs text-muted">{m.traces} traces · {m.llm_calls} LLM calls</span>
                    </li>
                  ))}
                  <li className="px-5 py-2.5 text-xs text-faint">Tokens in/out: {int(data.tokens.input)} / {int(data.tokens.output)} · cost not estimated (local model, no pricing metadata)</li>
                </ul>
              </Card>
              <Card>
                <CardHeader title="Recent experiments" right={<ButtonLink href="/experiments" size="sm" variant="ghost">All <ArrowRight className="h-3 w-3" /></ButtonLink>} />
                {data.recent_experiments.length === 0 ? <Empty title="No experiments yet" icon={<FlaskConical className="h-5 w-5" />} /> : (
                  <ul className="divide-y divide-line">
                    {data.recent_experiments.map((e) => (
                      <li key={e.experiment_id}>
                        <Link href={`/experiments/${e.experiment_id}`} className="block px-5 py-2.5 hover:bg-panel-2/60">
                          <div className="flex items-center justify-between gap-2"><span className="truncate text-sm">{e.name}</span><StatusBadge status={e.status} /></div>
                          <div className="mt-0.5 flex items-center gap-2 text-xs text-muted">{e.baseline_label} vs {e.candidate_label}{e.verdict && <Badge tone={e.verdict === "candidate_better" ? "ok" : e.verdict === "baseline_better" ? "bad" : "neutral"}>{label(e.verdict)}</Badge>}<span className="ml-auto">{ago(e.created_at)}</span></div>
                        </Link>
                      </li>
                    ))}
                  </ul>
                )}
              </Card>
            </div>
          </div>
        </>
      )}

      <Card className="mt-6">
        <CardHeader title="How AgentTrace works" subtitle="The complete loop, from a single run to a measured improvement" />
        <ol className="grid gap-px overflow-hidden rounded-b-xl bg-line sm:grid-cols-5">
          {STEPS.map((s) => (
            <li key={s.n} className="bg-panel">
              <Link href={s.href} className="block h-full px-4 py-3.5 hover:bg-panel-2/60">
                <div className="text-xs font-semibold text-accent">Step {s.n}</div>
                <div className="mt-0.5 text-sm font-medium">{s.title}</div>
                <div className="mt-1 text-xs leading-relaxed text-muted">{s.body}</div>
              </Link>
            </li>
          ))}
        </ol>
      </Card>
    </div>
  );
}
