"use client";

import { CheckCircle2, Circle, CircleDot, Loader2, MinusCircle, XCircle } from "lucide-react";
import { CartesianGrid, Legend, ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis, ZAxis } from "recharts";
import type { AutopilotEvent, AutopilotJob, Pareto } from "@/lib/api";
import { SERIES } from "@/lib/colors";
import { label, ms, num, pct } from "@/lib/format";
import { cn } from "@/lib/cn";
import { Badge } from "@/components/ui";

export function DecisionBadge({ decision, className }: { decision: string | null | undefined; className?: string }) {
  if (!decision) return <Badge className={className}>Pending</Badge>;
  const tone = decision === "RECOMMEND" ? "ok" : decision === "REJECT" ? "bad" : "warn";
  return <Badge tone={tone} className={className}>{label(decision)}</Badge>;
}

export function JobStatusBadge({ status }: { status: string }) {
  const tone = status === "AWAITING_REVIEW" ? "accent" : status === "COMPLETED" ? "ok" : status === "FAILED" ? "bad"
    : status === "RUNNING" ? "info" : "neutral";
  return <Badge tone={tone}>{status === "RUNNING" && <Loader2 className="h-3 w-3 animate-spin" />}{label(status) === status ? status[0] + status.slice(1).toLowerCase().replace("_", " ") : label(status)}</Badge>;
}

function fmtVal(v: unknown): string {
  if (Array.isArray(v)) return v.length ? v.join(" + ") : "none";
  if (v === null || v === undefined) return "—";
  return String(v);
}

export function DiffChips({ diff, empty = "no change" }: { diff: Record<string, { from: unknown; to: unknown }>; empty?: string }) {
  const keys = Object.keys(diff ?? {});
  if (!keys.length) return <span className="text-xs text-faint">{empty}</span>;
  return (
    <div className="flex flex-wrap gap-1.5">
      {keys.map((k) => (
        <span key={k} className="inline-flex flex-wrap items-center gap-1 rounded-md border border-line-2 bg-bg/60 px-2 py-0.5 text-[11px]">
          <span className="font-mono text-muted">{k}</span>
          <span className="text-faint line-through">{fmtVal(diff[k].from)}</span>
          <span className="text-faint">→</span>
          <span className="font-mono text-fg">{fmtVal(diff[k].to)}</span>
        </span>
      ))}
    </div>
  );
}

export const STEPS: { key: string; title: string; nodes: string[]; hint: string }[] = [
  { key: "evidence", title: "Evidence reconstruction", nodes: ["load_target", "reconstruct_evidence"], hint: "Rebuild the failed run from stored records (no model calls)" },
  { key: "analysis", title: "Failure analysis", nodes: ["diagnose_failure", "select_dimensions"], hint: "Deterministic rules + reproduction on current code" },
  { key: "hypotheses", title: "Hypothesis generation", nodes: ["generate_hypotheses"], hint: "Evidence-grounded, testable change proposals" },
  { key: "candidates", title: "Candidate generation", nodes: ["generate_candidates", "validate_candidates"], hint: "Schema-validated configs within the search space" },
  { key: "counterfactual", title: "Counterfactual testing", nodes: ["run_target_replays", "rank_initial_candidates"], hint: "Replay the failed case with each candidate" },
  { key: "regression", title: "Regression evaluation", nodes: ["run_regression_search"], hint: "Successive halving on optimization cases" },
  { key: "holdout", title: "Held-out validation", nodes: ["validate_finalists"], hint: "Finalist vs baseline on unseen cases" },
  { key: "recommendation", title: "Recommendation", nodes: ["apply_promotion_policy", "compose_recommendation", "await_human_review"], hint: "Policy gates + human review" },
];

export function StageStepper({ job, events }: { job: AutopilotJob; events: AutopilotEvent[] }) {
  const started = new Set(events.filter((e) => e.kind === "stage_started").map((e) => e.stage));
  const completed = new Set(events.filter((e) => e.kind === "stage_completed").map((e) => e.stage));
  const done = ["AWAITING_REVIEW", "COMPLETED", "FAILED"].includes(job.status);
  return (
    <ol className="space-y-1" aria-label="Optimization stages">
      {STEPS.map((s) => {
        const any = s.nodes.some((n) => started.has(n));
        const current = !done && s.nodes.includes(job.stage ?? "");
        const complete = s.nodes.filter((n) => started.has(n)).every((n) => completed.has(n)) && any && !current;
        const skipped = done && !any;
        const failed = job.status === "FAILED" && current;
        const Icon = failed ? XCircle : current ? Loader2 : complete ? CheckCircle2 : skipped ? MinusCircle : any ? CircleDot : Circle;
        return (
          <li key={s.key} className={cn("flex items-start gap-3 rounded-lg px-2 py-1.5", current && "bg-info/5")}>
            <Icon className={cn("mt-0.5 h-4 w-4 shrink-0", current ? "animate-spin text-info" : complete ? "text-ok" : failed ? "text-bad" : "text-faint")} />
            <div className="min-w-0">
              <div className={cn("text-sm", any || current ? "text-fg" : "text-faint")}>{s.title}{skipped && <span className="ml-2 text-xs text-faint">skipped (stopped earlier)</span>}</div>
              <div className="text-[11px] text-faint">{s.hint}</div>
            </div>
          </li>
        );
      })}
    </ol>
  );
}

export function BudgetMeters({ job }: { job: AutopilotJob }) {
  const u = job.budget_used as Record<string, number | undefined>;
  const b = job.budget as Record<string, number>;
  const est = (job.budget_used as { estimate?: { executions: number; llm_calls: number; seconds: number } }).estimate;
  const rows: [string, number | undefined, number, (v: number) => string][] = [
    ["Agent executions", u.executions, b.max_executions, (v) => String(v)],
    ["LLM calls", u.llm_calls, b.max_llm_calls, (v) => String(v)],
    ["Tokens (provider-reported)", u.tokens, b.max_tokens, (v) => v.toLocaleString()],
    ["Wall clock", u.wall_clock_s, b.max_wall_clock_s, (v) => ms(v * 1000)],
  ];
  return (
    <div className="space-y-2.5">
      {rows.map(([name, used, max, f]) => (
        <div key={name}>
          <div className="flex justify-between text-xs"><span className="text-muted">{name}</span><span className="tabular-nums">{used === undefined ? "—" : f(used)} / {f(max)}</span></div>
          <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-panel-2"><div className="h-full rounded-full bg-accent" style={{ width: `${Math.min(100, ((used ?? 0) / max) * 100)}%` }} /></div>
        </div>
      ))}
      {est && <p className="text-[11px] text-faint">Pre-run estimate: ~{est.executions} executions, ~{est.llm_calls} LLM calls, ~{Math.round(est.seconds / 60)} min.</p>}
      {!!u.tokens_unknown && <p className="text-[11px] text-warn">{u.tokens_unknown} LLM call(s) without provider token counts (not counted as zero).</p>}
      <p className="text-[11px] text-faint">Local inference has no API bill, but the compute is real: one generation at a time.</p>
    </div>
  );
}

export function ParetoChart({ pareto, recommendedId }: { pareto: Pareto; recommendedId?: string | null }) {
  const basis = pareto.latency_basis === "synthesis_stage" ? "synthesis-stage p95 latency (s)" : pareto.latency_basis === "retrieval" ? "p95 latency (s)" : "end-to-end p95 latency (s)";
  const pts = Object.entries(pareto.points).map(([id, m]) => ({ id, name: pareto.labels[id]?.name ?? id, role: pareto.labels[id]?.role,
    x: m.latency_p95_ms === null ? null : m.latency_p95_ms / 1000, y: m.success_rate, nd: pareto.nondominated.includes(id) }));
  const plot = pts.filter((p) => p.x !== null && p.y !== null);
  if (plot.length < 2) return <p className="px-2 text-sm text-muted">Not enough candidates with both success rate and latency to draw a trade-off chart.</p>;
  const base = plot.filter((p) => p.role === "baseline");
  const cands = plot.filter((p) => p.role !== "baseline");
  return (
    <div>
      <ResponsiveContainer width="100%" height={260}>
        <ScatterChart margin={{ left: 0, right: 16, top: 12, bottom: 16 }}>
          <CartesianGrid stroke="var(--color-line)" />
          <XAxis type="number" dataKey="x" name="latency" unit="s" stroke="var(--color-faint)" fontSize={11} tickLine={false}
            label={{ value: basis, position: "insideBottom", offset: -8, fill: "var(--color-muted)", fontSize: 11 }} />
          <YAxis type="number" dataKey="y" name="success" domain={[0, 1]} stroke="var(--color-faint)" fontSize={11} tickLine={false}
            tickFormatter={(v) => `${Math.round(v * 100)}%`} />
          <ZAxis range={[90, 90]} />
          <Tooltip cursor={{ strokeDasharray: "3 3" }} contentStyle={{ background: "var(--color-panel-2)", border: "1px solid var(--color-line-2)", borderRadius: 8, fontSize: 12 }}
            formatter={(v: number, n: string) => (n === "success" ? pct(v, 0) : `${num(v, 1)} s`)}
            labelFormatter={() => ""} content={({ payload }) => {
              const p = payload?.[0]?.payload as (typeof pts)[number] | undefined;
              if (!p) return null;
              return <div className="rounded-lg border border-line-2 bg-panel-2 px-3 py-2 text-xs"><div className="font-medium">{p.name}</div>
                <div className="text-muted">success {pct(p.y)} · p95 {num(p.x, 1)} s</div>
                <div className={p.nd ? "text-ok" : "text-faint"}>{p.nd ? "non-dominated" : "dominated"}{p.id === recommendedId ? " · recommended" : ""}</div></div>;
            }} />
          <Legend wrapperStyle={{ fontSize: 11 }} verticalAlign="top" />
          <Scatter name="Baseline" data={base} fill="var(--color-muted)" isAnimationActive={false} />
          <Scatter name="Candidates" data={cands} fill={SERIES.baseline} isAnimationActive={false} />
        </ScatterChart>
      </ResponsiveContainer>
      <p className="mt-1 text-[11px] text-faint">Objectives: success ↑, citation validity ↑, p95 latency ↓, tokens ↓. A point is non-dominated if no other point is at least as good on every shared objective and better on one. Missing metrics are never treated as zero.</p>
    </div>
  );
}
