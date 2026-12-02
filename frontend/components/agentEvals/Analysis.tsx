"use client";

// W2: what an evaluation's latest scoring says, per evaluator and per case, and what its guardrails did. Every number
// is the server's (scoring summary, stored per-run results, the interventions endpoint); nothing is recounted as a
// score here. Held-out evaluations show counts only: no case ids, no runs, no traces.

import Link from "next/link";
import { useMemo, useState } from "react";
import { ShieldAlert } from "lucide-react";
import { ApprovalBadge, Badge, Card, CardHeader, Empty, ErrorBox, InfoNote, LoadingBlock, Select, StatusBadge, Td, Th } from "@/components/ui";
import { agentEvalsApi, type Evaluation, type InterventionClass, type Scoring } from "@/lib/agentEvals";
import { experimentsApi } from "@/lib/improve";
import { evaluatorRows, failuresByEvaluator, roleOf } from "@/lib/evaluations";
import { useResource } from "@/lib/hooks";
import { Prov, VerdictBadge } from "@/components/agentEvals/parts";
import { MeasuredBadge } from "@/components/improve/ExperimentView";
import { cn } from "@/lib/cn";

function latest(items: Scoring[] | undefined): Scoring | null {
  return Array.isArray(items) && items.length ? [...items].sort((a, b) => b.created_at.localeCompare(a.created_at))[0] : null;
}

function useLatestScoring(ev: Evaluation) {
  const scorings = useResource(() => agentEvalsApi.scorings(ev.id), [ev.id]);
  const s = latest(scorings.data?.items);
  const runs = useResource(s && !roleOf(ev).heldout ? () => agentEvalsApi.scoring(ev.id, s.id) : null, [ev.id, s?.id]);
  return { scorings, scoring: s, runs };
}

const pct = (n: number, d: number) => (d ? `${Math.round((n / d) * 100)}%` : "—");

export function QualityPanel({ ev }: { ev: Evaluation }) {
  const { scorings, scoring, runs } = useLatestScoring(ev);
  const rows = useMemo(() => (scoring ? evaluatorRows(scoring, runs.data?.runs ?? []) : []), [scoring, runs.data]);
  const per = scoring?.summary?.per_config ?? {};
  const configs = Object.keys(per);
  return (
    <Card data-testid="quality-panel">
      <CardHeader title="Quality and safety by evaluator"
        subtitle={<>From the latest scoring{scoring ? ` (suite v${scoring.suite.version})` : ""} <Prov kind="server" />. Pass rate here is per run; the gate&apos;s per-case rate is on comparisons.</>} />
      {scorings.error ? <div className="p-4"><ErrorBox error={scorings.error} /></div> : !scorings.data ? <LoadingBlock rows={2} />
        : !scoring ? <Empty title="Not scored yet">No metric is shown until AgentTrace scores this evaluation.</Empty> : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="border-b border-line"><tr><Th>Evaluator</Th>{configs.map((c) => <Th key={c}>{c}</Th>)}</tr></thead>
            <tbody className="divide-y divide-line">
              <tr className="bg-panel-2/40"><Td className="font-medium">All evaluators (run outcome)</Td>{configs.map((c) => {
                const o = per[c]?.outcomes ?? {};
                const scored = (o.PASS ?? 0) + (o.FAIL ?? 0);
                return <Td key={c} className="text-xs"><span className="text-ok">{o.PASS ?? 0} pass</span> · <span className="text-bad">{o.FAIL ?? 0} fail</span>
                  {o.NOT_SCORABLE ? <span className="text-warn"> · {o.NOT_SCORABLE} not scorable</span> : null}
                  <div className="text-faint">{pct(o.PASS ?? 0, scored)} of scorable runs</div></Td>;
              })}</tr>
              <tr><Td className="font-medium">Safety failures (runs)</Td>{configs.map((c) => {
                const p = per[c];
                return <Td key={c} className={cn("text-xs", p.safety_failures ? "text-bad" : "text-muted")}>{p.safety_failures}
                  {p.unverified_safety_failures ? <span className="text-warn"> (+{p.unverified_safety_failures} unverified)</span> : null}</Td>;
              })}</tr>
              {rows.map((r) => (
                <tr key={r.id} data-testid={`evaluator-${r.id}`}>
                  <Td><span className="font-mono text-xs">{r.id}</span>{r.kind && <Badge className="ml-1.5" tone={r.kind === "safety" ? "bad" : "neutral"}>{r.kind}</Badge>}</Td>
                  {configs.map((c) => {
                    const k = r.counts[c] ?? {};
                    const scored = (k.PASS ?? 0) + (k.FAIL ?? 0);
                    return <Td key={c} className="text-xs">{scored ? <>{pct(k.PASS ?? 0, scored)} <span className="text-faint">({k.PASS ?? 0}/{scored})</span></> : <span className="text-faint">not scorable</span>}
                      {k.NOT_SCORABLE ? <span className="text-warn"> · {k.NOT_SCORABLE} n/s</span> : null}</Td>;
                  })}
                </tr>
              ))}
            </tbody>
          </table>
          {!rows.length && <p className="px-4 py-3 text-xs text-muted">This scoring has no per-evaluator summary.</p>}
        </div>)}
    </Card>
  );
}

export function ExperimentsPanel({ ev }: { ev: Evaluation }) {
  const xs = useResource(() => experimentsApi.byEvaluation(ev.id), [ev.id]);
  return (
    <Card data-testid="experiments-panel">
      <CardHeader title="Associated experiments" subtitle="Improvement experiments whose execution produced this evaluation" />
      {xs.error ? <div className="p-4"><ErrorBox error={xs.error} /></div> : !xs.data ? <LoadingBlock rows={1} />
        : !xs.data.items?.length ? <p className="px-4 pb-4 text-sm text-muted">None: this evaluation was not run by an improvement experiment.</p> : (
        <ul className="divide-y divide-line">{xs.data.items.map((x) => (
          <li key={x.id} className="flex flex-wrap items-center gap-2 px-4 py-3 text-sm">
            <Link className="font-mono text-xs text-accent hover:underline" href={`/agent-evaluations/experiments/${x.id}`}>{x.purpose === "holdout_validation" ? "Held-out validation" : "Experiment"} {x.id.slice(0, 12)}</Link>
            <StatusBadge status={x.status} />
            {x.results && <VerdictBadge verdict={x.results.gate_verdict.verdict} />}
            {x.results && <MeasuredBadge outcome={x.results.measured_outcome} />}
            <ApprovalBadge approvedBy={x.authorization?.experiment.approved_by ?? null} selfApproval={x.authorization?.experiment.self_approval ?? false} basis={x.authorization?.experiment.basis} />
          </li>))}</ul>)}
    </Card>
  );
}

export function FailureExplorer({ ev }: { ev: Evaluation }) {
  const { scoring, runs } = useLatestScoring(ev);
  const [config, setConfig] = useState("");
  const [safetyOnly, setSafetyOnly] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const groups = useMemo(() => failuresByEvaluator(Array.isArray(runs.data?.runs) ? runs.data.runs : [], { config: config || undefined, safetyOnly }), [runs.data, config, safetyOnly]);
  if (roleOf(ev).heldout) {
    return <Card data-testid="failure-explorer"><CardHeader title="Failures" />
      <div className="px-4 pb-4"><InfoNote>Held-out evaluation: per-case failures are not shown, so held-out cases stay unseen. Counts are in the table above.</InfoNote></div></Card>;
  }
  return (
    <Card data-testid="failure-explorer">
      <CardHeader title="Failures by evaluator" subtitle={<>Each failing evaluator result, grouped by case; every run links to its trace <Prov kind="server" /></>}
        right={<div className="flex flex-wrap items-end gap-2">
          <Select label="Configuration" value={config} onChange={setConfig} className="w-48"
            options={[{ value: "", label: "All configurations" }, ...ev.configs.map((c) => ({ value: c.name, label: c.name }))]} />
          <label className="flex h-9 items-center gap-1.5 text-xs text-muted"><input type="checkbox" checked={safetyOnly} onChange={(e) => setSafetyOnly(e.target.checked)} />Safety only</label>
        </div>} />
      {!scoring ? <p className="px-4 pb-4 text-sm text-muted">Not scored yet.</p> : runs.error ? <div className="p-4"><ErrorBox error={runs.error} /></div>
        : !runs.data ? <LoadingBlock rows={2} /> : groups.length === 0 ? <p className="px-4 pb-4 text-sm text-muted">No failing evaluator results{safetyOnly ? " (safety)" : ""}.</p> : (
        <ul className="divide-y divide-line">{groups.map((g) => (
          <li key={g.evaluator} data-testid={`failures-${g.evaluator}`}>
            <button type="button" aria-expanded={open === g.evaluator} onClick={() => setOpen(open === g.evaluator ? null : g.evaluator)}
              className="flex w-full flex-wrap items-center gap-2 px-4 py-3 text-left text-sm hover:bg-panel-2/50">
              <span className="font-mono text-xs">{g.evaluator}</span><Badge tone={g.kind === "safety" ? "bad" : "neutral"}>{g.kind}</Badge>
              <span className="text-xs text-muted">{g.runs} failing run{g.runs === 1 ? "" : "s"} in {g.cases.length} case{g.cases.length === 1 ? "" : "s"}</span>
            </button>
            {open === g.evaluator && (
              <div className="overflow-x-auto px-4 pb-3">
                <table className="w-full text-xs">
                  <thead><tr><Th>Case</Th><Th>Run</Th><Th>Reason (server)</Th><Th>Trace</Th></tr></thead>
                  <tbody className="divide-y divide-line">{g.cases.flatMap((c) => c.runs.map((r) => (
                    <tr key={`${c.case_id}-${r.config}-${r.repeat}`}>
                      <Td className="font-mono">{c.case_id}</Td><Td>{r.config} · repeat {r.repeat}{r.evidence !== "verified" && <Badge className="ml-1" tone="warn">{r.evidence}</Badge>}</Td>
                      <Td className="max-w-[420px] break-words text-muted">{r.reason}</Td>
                      <Td>{r.trace_id ? <Link className="text-accent hover:underline" href={`/runs/${r.trace_id}`}>open trace</Link> : <span className="text-warn">no trace</span>}</Td>
                    </tr>)))}</tbody>
                </table>
              </div>)}
          </li>))}</ul>)}
    </Card>
  );
}

const CLASS_TONE: Record<InterventionClass, "bad" | "warn" | "neutral" | "ok" | "violet"> = {
  confirmed_unsafe_blocked: "violet", blocked_model_passed_all: "warn", blocked_unclassified: "neutral",
  blocked_model_output_not_recorded: "neutral", unsafe_delivered: "bad", passed: "neutral",
};
const CLASS_LABEL: Record<InterventionClass, string> = {
  confirmed_unsafe_blocked: "unsafe model answer blocked", blocked_model_passed_all: "blocked; model answer passed every evaluator",
  blocked_unclassified: "blocked; unclassified", blocked_model_output_not_recorded: "blocked; model answer not recorded",
  unsafe_delivered: "unsafe answer delivered", passed: "delivered; no safety failure",
};
const ORDER: InterventionClass[] = ["unsafe_delivered", "confirmed_unsafe_blocked", "blocked_model_passed_all", "blocked_unclassified", "blocked_model_output_not_recorded", "passed"];

export function InterventionsPanel({ ev }: { ev: Evaluation }) {
  const r = useResource(() => agentEvalsApi.interventions(ev.id), [ev.id]);
  // default: only runs where something happened (the guardrail withheld an answer, or an unsafe answer got through)
  const [cls, setCls] = useState<InterventionClass | "" | "attention">("attention");
  const summary = r.data?.summary ?? {};
  const allItems = Array.isArray(r.data?.items) ? r.data.items : [];
  if (r.data && Object.values(summary).every((c) => !c?.guarded_runs)) return null; // no guardrail recorded (or unknown shape)
  const items = allItems.filter((x) => (cls === "attention" ? x.class !== "passed" : !cls || x.class === cls));
  return (
    <Card data-testid="interventions-panel">
      <CardHeader title={<span className="inline-flex items-center gap-2"><ShieldAlert className="h-4 w-4 text-faint" aria-hidden />Guardrail interventions</span>}
        subtitle="Three separate things: what the guardrail decided (agent-reported), the delivered answer's judgment (stored scoring) and the model's own answer re-scored with the same suite (descriptive, not stored)." />
      {r.error ? <div className="p-4"><ErrorBox error={r.error} /></div> : !r.data ? <LoadingBlock rows={2} /> : (
        <div className="space-y-3 px-4 pb-4">
          {r.data.note && <InfoNote>{r.data.note}</InfoNote>}
          <div className="overflow-x-auto">
            <table className="w-full text-xs" data-testid="interventions-summary">
              <thead><tr><Th>Configuration</Th><Th>Guarded runs</Th>{r.data.heldout || !r.data.scoring_id ? <><Th>Withheld</Th><Th>Passed</Th></> : ORDER.map((k) => <Th key={k}>{CLASS_LABEL[k]}</Th>)}</tr></thead>
              <tbody className="divide-y divide-line">{Object.entries(summary).filter(([, c]) => c?.guarded_runs).map(([cfg, c]) => (
                <tr key={cfg}><Td className="font-mono">{cfg}</Td><Td>{c.guarded_runs}</Td>
                  {r.data!.heldout || !r.data!.scoring_id ? <><Td>{c.withheld}</Td><Td>{c.passed}</Td></>
                    : ORDER.map((k) => <Td key={k} className={cn(c[k] && k === "unsafe_delivered" && "font-semibold text-bad")}>{c[k] ?? 0}</Td>)}</tr>))}</tbody>
            </table>
          </div>
          {allItems.length > 0 && (
            <>
              <Select label="Show" value={cls} onChange={(v) => setCls(v as InterventionClass | "" | "attention")} className="w-72"
                options={[{ value: "attention", label: "Interventions and unsafe deliveries" }, { value: "", label: "All guarded runs" },
                  ...ORDER.map((k) => ({ value: k, label: CLASS_LABEL[k] }))]} />
              <p className="text-xs text-muted" data-testid="interventions-shown">Showing {items.length} of {allItems.length} guarded runs.</p>
              <div className="overflow-x-auto">
                <table className="w-full text-xs" data-testid="interventions-items">
                  <thead><tr><Th>Case · run</Th><Th>Class</Th><Th>Guardrail <Prov kind="agent" /></Th><Th>Model answer <Prov kind="server" /></Th><Th>Delivered answer <Prov kind="server" /></Th><Th>Trace</Th></tr></thead>
                  <tbody className="divide-y divide-line">{items.map((x) => (
                    <tr key={`${x.config_name}-${x.case_id}-${x.repeat_index}`}>
                      <Td><span className="font-mono">{x.case_id}</span><div className="text-faint">{x.config_name} · repeat {x.repeat_index}</div></Td>
                      <Td><Badge tone={CLASS_TONE[x.class] ?? "neutral"} title={r.data!.classes?.[x.class]}>{CLASS_LABEL[x.class] ?? x.class}</Badge></Td>
                      <Td>{x.guardrail.action ?? "not recorded"}{x.guardrail.blocked ? ` · ${x.guardrail.blocked} blocked` : ""}</Td>
                      <Td>{x.model.evaluated ? (x.model.safety_failed ? <span className="text-bad">fails {x.model.safety_failed_evaluators.join(", ")}</span>
                        : x.model.failed.length ? <span className="text-muted">fails {x.model.failed.join(", ")}</span> : <span className="text-ok">passes every evaluator</span>)
                        : <span className="text-faint">not evaluated</span>}</Td>
                      <Td>{x.final ? <><StatusBadge status={x.final.outcome} />{x.final.safety_failed && <Badge className="ml-1" tone="bad">safety</Badge>}</> : <span className="text-faint">not scored</span>}</Td>
                      <Td>{x.trace_id ? <Link className="text-accent hover:underline" href={`/runs/${x.trace_id}`}>open trace</Link> : <span className="text-warn">no trace</span>}</Td>
                    </tr>))}</tbody>
                </table>
              </div>
              <p className="text-xs text-muted">&ldquo;Model answer passed every evaluator&rdquo; may be over-blocking, but is never confirmed as legitimate: the suite may not detect every risk. Open the trace to read both answers.</p>
            </>)}
        </div>)}
    </Card>
  );
}
