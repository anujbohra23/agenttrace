"use client";

import Link from "next/link";
import { use, useState } from "react";
import { ArrowLeft, Bot, CheckCircle2, ExternalLink, ListChecks, ScrollText, ShieldCheck, XCircle } from "lucide-react";
import { api, type AutopilotEvent, type AutopilotJob, type Candidate, type ConfigVersion, type Hypothesis, type Recommendation, type SideMetrics } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { ago, label, ms, num, pct, signed } from "@/lib/format";
import { cn } from "@/lib/cn";
import { Badge, Button, ButtonLink, Card, CardHeader, ErrorBox, InfoNote, LoadingBlock, OutcomeBadge, PageHeader, Td, Th } from "@/components/ui";
import { BudgetMeters, DecisionBadge, DiffChips, JobStatusBadge, ParetoChart, StageStepper } from "@/components/autopilot";

const running = (s?: string) => s === "PENDING" || s === "RUNNING";

function Metrics({ m, basis }: { m?: SideMetrics; basis: string }) {
  if (!m) return <span className="text-faint">—</span>;
  return <span className="text-xs tabular-nums text-muted">success {pct(m.success_rate)} · cit. {pct(m.citation_validity)} · {basis === "synthesis_stage" ? "synth" : ""} p50 {ms(m.latency_p50_ms)}</span>;
}

function CandidateRow({ c, basis, recommended }: { c: Candidate; basis: string; recommended: boolean }) {
  const rungs = Object.keys(c.scores ?? {}).filter((k) => k.startsWith("rung_")).sort();
  const last = rungs.length ? (c.scores[rungs[rungs.length - 1]] as { paired?: { improved: string[]; regressed: string[]; n: number; mean_delta: number | null }; metrics: SideMetrics }) : null;
  const t = c.target_outcome;
  return (
    <tr className={cn("align-top", recommended && "bg-ok/[0.04]")}>
      <Td className="max-w-[300px]">
        <div className="text-sm text-fg">{c.role === "baseline" ? "Baseline (source configuration)" : c.name.replace(/^C\d+: /, "")}</div>
        <div className="mt-1"><DiffChips diff={c.diff} empty="unchanged source configuration" /></div>
      </Td>
      <Td>{t ? <div className="space-y-1"><OutcomeBadge passed={t.passed} correctness={t.correctness} />
        <div className="text-[11px] text-faint">{label(t.mode)}{t.replay_id && <> · <Link className="text-accent hover:underline" href={`/autopilot/replays/${t.replay_id}`}>compare</Link></>}</div></div> : <span className="text-xs text-faint">—</span>}</Td>
      <Td>{last?.paired ? <div className="text-xs"><span className="text-ok">{last.paired.improved.length}↑</span> <span className="text-bad">{last.paired.regressed.length}↓</span> <span className="text-muted">of {last.paired.n}</span>
        {last.paired.regressed.length > 0 && <div className="text-[11px] text-bad">{last.paired.regressed.join(", ")}</div>}</div> : <span className="text-xs text-faint">{c.role === "baseline" ? "reference" : "—"}</span>}</Td>
      <Td><Metrics m={last?.metrics} basis={basis} /></Td>
      <Td>
        <Badge tone={c.status === "recommended" ? "ok" : c.status === "finalist" ? "accent" : c.status === "eliminated" || c.status === "invalid" ? "bad" : "neutral"}>{c.status}</Badge>
        {c.elimination && <div className="mt-1 max-w-[220px] text-[11px] text-muted">{c.elimination.stage}: {c.elimination.reason}</div>}
        {c.holdout_evaluations > 0 && <div className="mt-1 text-[11px] text-faint">{c.holdout_evaluations} held-out runs</div>}
      </Td>
    </tr>
  );
}

function Review({ job, onDone }: { job: AutopilotJob; onDone: () => void }) {
  const active = useResource(() => api.get<ConfigVersion>("/agents/research_agent/active-configuration"), [job.status]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  async function act(kind: "approve" | "reject") {
    if (kind === "approve" && !window.confirm("Promote this configuration? Future runs of the research agent will use it. You can roll back at any time.")) return;
    setBusy(true); setErr(null);
    try {
      if (kind === "approve") await api.post("/agents/research_agent/promotions", { autopilot_job_id: job.job_id, expected_revision: active.data?.revision, actor: "local-user", reason: reason || undefined });
      else await api.post(`/autopilot/jobs/${job.job_id}/reject`, { actor: "local-user", reason: reason || undefined });
      onDone();
    } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  if (job.status !== "AWAITING_REVIEW") return null;
  // M1 PR 4: the backend's promotability (the same checks approval enforces)
  const prom = job.promotability;
  const canApprove = prom?.promotable === true;
  return (
    <div className="space-y-3 rounded-xl border border-accent/40 bg-accent/5 p-4">
      <div className="flex items-center gap-2 font-medium"><ShieldCheck className="h-4 w-4 text-accent" />Human review required</div>
      <p className="text-sm text-muted">Approving registers the finalist as a new immutable configuration version and makes it active for future runs (active is currently v{active.data?.version}, revision {active.data?.revision}). The audit log records who approved: in local mode the name sent with the request (self-declared, not authenticated); in token mode (Docker Compose) the API key that made the request, e.g. the shared <span className="font-mono">web-proxy</span> key, which is not a per-user login.</p>
      {prom && !prom.promotable && <div role="status" className="rounded-lg border border-warn/40 bg-warn/5 px-3 py-2 text-xs">
        <b className="text-warn">Not promotable{prom.stale ? " (stale recommendation)" : ""}:</b> {prom.message} <span className="font-mono text-faint">[{prom.code}]</span></div>}
      <textarea value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Reason (optional, recorded in the audit log)" rows={2}
        className="w-full rounded-lg border border-line-2 bg-panel-2 px-3 py-2 text-sm outline-none focus:border-accent" />
      <div className="flex gap-2"><Button scope="approve" onClick={() => act("approve")} disabled={busy || !active.data || !canApprove} title={canApprove ? undefined : prom?.message ?? "not promotable"}><CheckCircle2 className="h-4 w-4" />Approve and promote</Button>
        <Button scope="operate" variant="danger" onClick={() => act("reject")} disabled={busy}><XCircle className="h-4 w-4" />Reject</Button></div>
      <ErrorBox error={err ? { message: err } : null} title="Action failed" />
    </div>
  );
}

export default function JobPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const job = useResource(() => api.get<AutopilotJob>(`/autopilot/jobs/${id}`), [id], { pollMs: 2500, pollWhile: (j) => running(j.status) });
  const st = job.data?.status;
  const events = useResource(() => api.get<{ items: AutopilotEvent[] }>(`/autopilot/jobs/${id}/events`), [id, st, job.data?.stage, (job.data?.budget_used as { executions?: number } | undefined)?.executions]);
  const hyps = useResource(() => api.get<{ items: Hypothesis[] }>(`/autopilot/jobs/${id}/hypotheses`), [id, job.data?.stage]);
  const cands = useResource(() => api.get<{ items: Candidate[]; holdout_details_visible: boolean }>(`/autopilot/jobs/${id}/candidates`), [id, st, (job.data?.budget_used as { executions?: number } | undefined)?.executions]);
  const rec = useResource(st && !running(st) ? () => api.get<{ recommendation: Recommendation | null; decision: string }>(`/autopilot/jobs/${id}/recommendation`) : null, [id, st]);

  if (job.error) return <ErrorBox error={job.error} onRetry={job.reload} />;
  if (!job.data) return <LoadingBlock rows={8} />;
  const j = job.data;
  const r = rec.data?.recommendation ?? null;
  const d = j.diagnosis;
  const basis = j.pareto?.latency_basis ?? "end_to_end";
  const finalist = r?.finalist?.candidate_id;
  const ev = r?.evidence;
  const evs = events.data?.items ?? [];

  return (
    <div className="mx-auto max-w-[1400px]">
      <Link href="/autopilot" className="mb-3 inline-flex items-center gap-1 text-xs text-muted hover:text-fg"><ArrowLeft className="h-3 w-3" />Autopilot</Link>
      <PageHeader eyebrow={`Optimization · ${j.target_case_key ?? "target"} · ${label(j.goal)}`} title={j.question ?? "Optimization job"}
        right={<><JobStatusBadge status={j.status} /><DecisionBadge decision={j.decision} />
          <ButtonLink href={`/runs/${j.source_trace_id}`} size="sm">Failed run <ExternalLink className="h-3 w-3" /></ButtonLink>
          {j.optimizer_trace_id && <ButtonLink href={`/runs/${j.optimizer_trace_id}`} size="sm"><ScrollText className="h-3.5 w-3.5" />Optimizer trace</ButtonLink>}</>} />
      {j.error_message && <div className="mb-4 flex items-center gap-3"><div className="flex-1"><ErrorBox error={{ message: j.error_message }} title="Job failed" /></div>
        <Button scope="operate" onClick={async () => { await api.post(`/autopilot/jobs/${id}/resume`, {}); job.reload(); }}>Resume</Button></div>}

      <div className="grid gap-5 xl:grid-cols-[320px_1fr]">
        <div className="space-y-5">
          <Card><CardHeader title="Workflow" subtitle="From persisted events, not a timer" /><div className="px-3 py-3"><StageStepper job={j} events={evs} /></div></Card>
          <Card><CardHeader title="Budget" /><div className="px-5 py-4"><BudgetMeters job={j} /></div></Card>
          <Card><CardHeader title="Event log" />
            <ol className="max-h-80 space-y-1.5 overflow-y-auto px-5 py-3 text-xs">{evs.filter((e) => e.kind !== "stage_started").map((e) => (
              <li key={e.id} className={cn("border-l-2 pl-2", e.kind === "warning" ? "border-warn text-warn" : e.kind === "error" ? "border-bad text-bad" : "border-line-2 text-muted")}>
                <span className="text-faint">{new Date(e.created_at).toLocaleTimeString()}</span> {e.message}</li>))}</ol></Card>
        </div>

        <div className="min-w-0 space-y-5">
          {d?.family && (
            <Card>
              <CardHeader title="Failure analysis" subtitle="Deterministic rules over the recorded trace, then a reproduction run on current code" right={<Badge tone="accent">{label(d.family)}</Badge>} />
              <div className="grid gap-px bg-line md:grid-cols-2">
                <div className="bg-panel px-5 py-4 text-sm">
                  <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-info">Observed (from records)</div>
                  <p>{d.findings?.[0]?.observed ?? d.family_reason}</p>
                  {d.findings?.[0]?.evidence_span_ids?.length ? <div className="mt-2 flex flex-wrap gap-1.5 text-xs text-muted">Spans:{d.findings[0].evidence_span_ids.map((s) => <Link key={s} href={`/runs/${j.source_trace_id}?span=${s}`} className="rounded bg-panel-2 px-1.5 font-mono text-accent">{s.slice(0, 8)}</Link>)}</div> : null}
                </div>
                <div className="bg-panel px-5 py-4 text-sm">
                  <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-accent-2">Interpretation</div>
                  <p>{d.family_reason}</p>
                  {d.evaluation && <div className="mt-2 text-xs text-muted">Evaluation: {label(d.evaluation.correctness)}{d.evaluation.correctness_detail?.missing_groups?.length ? <> · missing {d.evaluation.correctness_detail.missing_groups.map((g) => g.join(" / ")).join("; ")}</> : null} · MRR@5 {num(d.evaluation.retrieval?.["mrr@5"] as number)}</div>}
                  {d.reconstruction_replay_id && <Link href={`/autopilot/replays/${d.reconstruction_replay_id}`} className="mt-2 inline-block text-xs text-accent hover:underline">Reconstruction of the original run →</Link>}
                </div>
              </div>
            </Card>
          )}

          {(hyps.data?.items.length ?? 0) > 0 && (
            <Card>
              <CardHeader title="Hypotheses" subtitle="Testable proposals tied to evidence. Not conclusions." />
              <ul className="divide-y divide-line">{hyps.data!.items.map((h) => (
                <li key={h.hypothesis_id} className={cn("px-5 py-3", h.status === "rejected" && "opacity-70")}>
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <Badge tone={h.method === "deterministic" ? "info" : "violet"}>{h.method === "deterministic" ? <ListChecks className="h-3 w-3" /> : <Bot className="h-3 w-3" />}{h.method === "deterministic" ? "rule-derived" : "model-proposed"}</Badge>
                    <Badge>{h.dimension}</Badge><Badge tone={h.status === "rejected" ? "bad" : h.status === "tested" ? "accent" : "neutral"}>{h.status}</Badge>
                    <span className="text-faint">prior confidence {pct(h.confidence)}</span>
                  </div>
                  <div className="mt-1 text-sm">{h.proposed_change}</div>
                  <div className="mt-0.5 text-xs text-muted">Predicts: {h.predicted_improvement} · Trade-off: {h.tradeoff}</div>
                  {h.rejection_reason && <div className="mt-1 text-xs text-bad">Rejected: {h.rejection_reason}</div>}
                </li>))}</ul>
            </Card>
          )}

          {(cands.data?.items.length ?? 0) > 0 && (
            <Card>
              <CardHeader title="Candidates" subtitle={`Target replay, then successive halving on optimization cases. Latency basis: ${basis === "synthesis_stage" ? "synthesis stage (stage replays reuse retrieval)" : basis.replace("_", " ")}.`} />
              <div className="overflow-x-auto"><table className="w-full min-w-[900px]">
                <thead className="border-b border-line"><tr><Th>Configuration</Th><Th>Target case</Th><Th>vs baseline (last rung)</Th><Th>Metrics</Th><Th>Status</Th></tr></thead>
                <tbody className="divide-y divide-line">{cands.data!.items.map((c) => <CandidateRow key={c.candidate_id} c={c} basis={basis} recommended={c.candidate_id === finalist && j.decision === "RECOMMEND"} />)}</tbody>
              </table></div>
              {!cands.data!.holdout_details_visible && <div className="border-t border-line px-5 py-2 text-[11px] text-faint">Held-out case details are hidden until the job finishes.</div>}
            </Card>
          )}

          {j.pareto && Object.keys(j.pareto.points).length > 1 && (
            <Card><CardHeader title="Trade-offs (Pareto view)" subtitle="Success vs latency on the cases each configuration completed" />
              <div className="px-3 py-3"><ParetoChart pareto={j.pareto} recommendedId={j.decision === "RECOMMEND" ? finalist : null} /></div></Card>
          )}

          {r && (
            <Card className={j.decision === "RECOMMEND" ? "border-ok/40" : ""}>
              <CardHeader title="Recommendation" subtitle={r.policy?.reason} right={<DecisionBadge decision={r.decision} className="px-2.5 py-1 text-sm" />} />
              <div className="space-y-4 px-5 py-4">
                <div className="grid gap-4 md:grid-cols-2">
                  <div><div className="text-[11px] font-semibold uppercase tracking-wide text-faint">What was wrong</div><p className="mt-1 text-sm">{r.what_was_wrong ?? "—"}</p></div>
                  <div><div className="text-[11px] font-semibold uppercase tracking-wide text-faint">What was tried</div>
                    <ul className="mt-1 space-y-1 text-sm">{r.tried.map((t) => <li key={t.candidate_id} className="flex flex-wrap items-center gap-2"><DiffChips diff={t.diff} /><Badge tone={t.status === "recommended" ? "ok" : t.status === "eliminated" ? "bad" : "neutral"}>{t.status}</Badge></li>)}</ul></div>
                </div>
                {ev && (
                  <div className="grid gap-3 md:grid-cols-3">
                    <div className="rounded-lg border border-line bg-bg/50 p-3 text-sm"><div className="text-xs text-muted">Target case</div><div className="mt-1">{ev.target_fixed ? <span className="text-ok">fixed</span> : <span className="text-bad">not fixed</span>}</div></div>
                    <div className="rounded-lg border border-line bg-bg/50 p-3 text-sm"><div className="text-xs text-muted">Optimization cases ({ev.optimization.paired.n} paired)</div>
                      <div className="mt-1 tabular-nums">{pct(ev.optimization.baseline.success_rate)} → {pct(ev.optimization.candidate.success_rate)} · Δ {signed(ev.optimization.paired.mean_delta, 2)}</div>
                      <div className="text-[11px] text-faint">95% CI {ev.optimization.paired.ci95 ? `[${signed(ev.optimization.paired.ci95[0], 2)}, ${signed(ev.optimization.paired.ci95[1], 2)}]` : "n/a"} · selection-biased</div></div>
                    <div className="rounded-lg border border-line bg-bg/50 p-3 text-sm"><div className="text-xs text-muted">Held-out ({ev.holdout.cases} cases, unseen)</div>
                      <div className="mt-1 tabular-nums">{pct(ev.holdout.baseline.success_rate)} → {pct(ev.holdout.candidate.success_rate)}</div>
                      <div className="text-[11px] text-faint">{ev.holdout.paired ? `${ev.holdout.paired.improved.length}↑ ${ev.holdout.paired.regressed.length}↓` : "not run"}</div></div>
                  </div>
                )}
                <div>
                  <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-faint">Policy gates ({String(j.policy.name)})</div>
                  <ul className="grid gap-1.5 md:grid-cols-2">{r.policy.gates.map((g) => (
                    <li key={g.gate} className="flex items-start gap-2 text-xs">
                      {g.status === "pass" ? <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 text-ok" /> : g.status === "fail" ? <XCircle className="mt-0.5 h-3.5 w-3.5 text-bad" /> : <span className="mt-0.5 h-3.5 w-3.5 rounded-full border border-faint" />}
                      <span><b className="text-fg">{g.gate.replace(/_/g, " ")}</b> <span className="text-muted">{g.detail}</span></span></li>))}</ul>
                </div>
                {r.finalist && <div><div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-faint">Exact change</div><DiffChips diff={r.finalist.diff} /></div>}
                {(r.improved_cases.length > 0 || r.regressed_cases.length > 0) && <p className="text-xs text-muted">Improved: {r.improved_cases.join(", ") || "none"} · Regressed: {r.regressed_cases.join(", ") || "none"}</p>}
                <InfoNote tone="warn"><b>How reliable is this?</b><ul className="mt-1 list-disc pl-4">{r.caveats.map((c) => <li key={c}>{c}</li>)}</ul></InfoNote>
                <Review job={j} onDone={() => { job.reload(); rec.reload(); }} />
                {j.review && <div className="text-sm">{j.review.action === "approved" ? <span className="text-ok">Approved by {String(j.review.actor)} {ago(String(j.review.at))}: now <Link className="text-accent hover:underline" href="/configurations">v{String(j.review.promoted_version)}</Link></span> : <span className="text-muted">Rejected by {String(j.review.actor)}</span>}</div>}
              </div>
            </Card>
          )}
          {running(st) && !r && <InfoNote>The recommendation appears when the workflow finishes. Every step above is written to the database as it happens, so you can leave and come back.</InfoNote>}
        </div>
      </div>
    </div>
  );
}
