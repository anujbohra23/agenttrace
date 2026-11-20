"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useRef, useState } from "react";
import { Ban, Check, ShieldAlert, ShieldCheck, ShieldQuestion, Wand2, X } from "lucide-react";
import { api, newKey, type AgentReg, type ApiError, type OptEvents, type OptJob, type OptJobDetail, type Page, type ReleaseDecisionT, type TraceSummary, type V3Gate } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { ago } from "@/lib/format";
import { Badge, Button, Card, CardHeader, Empty, ErrorBox, InfoNote, LoadingBlock, PageHeader, Progress, Select, Td, Th } from "@/components/ui";

const GT: Record<V3Gate["status"], "ok" | "bad" | "warn"> = { pass: "ok", fail: "bad", warn: "warn", insufficient_evidence: "warn" };
const ACTIVE = new Set(["PENDING", "RUNNING"]);
const DECISION_TONE: Record<string, "ok" | "bad" | "warn" | "neutral"> = {
  RECOMMEND: "ok", REJECT: "neutral", BLOCKED_UNSAFE: "bad", NEEDS_MORE_EVIDENCE: "warn",
};

export default function OptimizePage() {
  return <Suspense fallback={<LoadingBlock />}><Optimize /></Suspense>;
}

function Optimize() {
  const params = useSearchParams();
  const agents = useResource(() => api.get<{ items: AgentReg[] }>("/v3/agents"), []);
  const jobs = useResource(() => api.get<{ items: OptJob[] }>("/v3/optimizations"), [], { pollMs: 5000 });
  const optimizable = (agents.data?.items ?? []).filter((a) => a.effective_level === "OPTIMIZE" && a.agent_id !== "research_agent");
  const [agent, setAgent] = useState("refund_agent");
  const [open, setOpen] = useState<string | null>(params.get("job"));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<ApiError | null>(null);
  const recent = useResource(() => api.get<Page<TraceSummary>>(`/traces?agent_id=${agent}&limit=1`), [agent]);

  async function start() {
    const src = recent.data?.items[0]?.trace_id;
    if (!src) { setErr({ message: "Run the agent at least once first (Policies or Incidents page): optimization starts from a recorded run." } as ApiError); return; }
    setBusy(true); setErr(null);
    try {
      const r = await api.post<{ job_id: string }>(`/v3/agents/${agent}/optimize`, { source_trace_id: src }, newKey("opt"));
      setOpen(r.job_id); jobs.reload();
    } catch (e) {
      const ae = e as ApiError;
      const existing = (ae.details as { job_id?: string } | undefined)?.job_id;
      if (ae.code === "job_already_active" && existing) setOpen(existing);
      setErr(ae);
    } finally { setBusy(false); }
  }
  return (
    <div className="mx-auto max-w-7xl">
      <PageHeader eyebrow="Optimize" title="Reliability optimization"
        description="Jobs run on the durable background queue: progress is persisted, interrupted jobs resume from saved results, and you can cancel at any time. Quality, safety and deployment eligibility are judged separately; a candidate that violates a critical safety invariant is blocked from promotion even if it scores better." />
      <ErrorBox error={err ?? jobs.error} onRetry={jobs.reload} />
      <Card className="mb-5 p-4"><div className="flex flex-wrap items-end gap-3">
        <Select label="Agent" value={agent} onChange={setAgent} options={optimizable.map((a) => ({ value: a.agent_id, label: a.display_name }))} />
        <Button scope="operate" onClick={start} disabled={busy || !optimizable.length}><Wand2 className="h-4 w-4" />{busy ? "Queuing…" : "Queue optimization"}</Button>
        <span className="text-xs text-muted">One job per agent at a time; jobs share the batch lane with evaluations, so they never compete with a model run.</span>
      </div></Card>
      {!jobs.data ? <LoadingBlock /> : jobs.data.items.length === 0 ? <Empty title="No optimization jobs yet" /> : (
        <Card><div className="overflow-x-auto"><table className="w-full min-w-[760px]">
          <thead className="border-b border-line"><tr><Th>Job</Th><Th>Agent</Th><Th>Decision</Th><Th>Release</Th><Th>Optimization</Th><Th>Holdout</Th><Th>Status</Th></tr></thead>
          <tbody className="divide-y divide-line">{jobs.data.items.map((j) => (
            <tr key={j.job_id} className="cursor-pointer align-top hover:bg-panel-2/60" onClick={() => setOpen(open === j.job_id ? null : j.job_id)}>
              <Td className="font-mono text-xs">{j.job_id.slice(0, 8)}<div className="text-faint">{ago(j.created_at)}</div></Td>
              <Td className="text-xs">{j.agent_id}</Td>
              <Td><Badge tone={DECISION_TONE[j.decision ?? ""] ?? "neutral"}>{j.decision ?? "—"}</Badge></Td>
              <Td className="text-xs">{j.recommendation?.release ? <ReleaseChip d={j.recommendation.release} /> : <span className="text-faint">{ACTIVE.has(j.status) ? "pending" : "none"}</span>}</Td>
              <Td className="text-xs tabular-nums">{j.recommendation?.optimization ? `${j.recommendation.optimization.baseline} → ${j.recommendation.optimization.finalist} / ${j.recommendation.optimization.n}` : "—"}</Td>
              <Td className="text-xs">{j.recommendation?.holdout ? `+${j.recommendation.holdout.improved.length} / −${j.recommendation.holdout.regressed.length} of ${j.recommendation.holdout.n}` : "not run"}</Td>
              <Td><Badge tone={j.status === "AWAITING_REVIEW" ? "warn" : ACTIVE.has(j.status) ? "info" : j.status === "FAILED" ? "bad" : "neutral"}>{j.status}</Badge>
                {ACTIVE.has(j.status) && j.progress?.max_case_runs ? <div className="mt-1 w-24"><Progress value={j.progress.case_runs ?? 0} total={j.progress.max_case_runs} /></div> : null}
                {j.review && <div className="text-[11px] text-faint">{j.review.action} by {j.review.actor}</div>}
                {j.status === "AWAITING_REVIEW" && j.promotability?.stale && <div className="text-[11px] text-warn" title={j.promotability.message ?? ""}>stale · not promotable</div>}</Td>
            </tr>))}</tbody></table></div></Card>)}
      {open && <JobDetail key={open} id={open} onChange={jobs.reload} />}
    </div>
  );
}

function ReleaseChip({ d }: { d: Pick<ReleaseDecisionT, "deployment" | "label"> }) {
  return <Badge tone={d.deployment === "ELIGIBLE" ? "ok" : d.label === "UNSAFE_IMPROVEMENT" ? "bad" : "warn"}>{d.label.replaceAll("_", " ").toLowerCase()}</Badge>;
}

function useLiveEvents(id: string, active: boolean, onFinished: () => void) {
  const [events, setEvents] = useState<OptEvents["events"]>([]);
  const [live, setLive] = useState<OptEvents | null>(null);
  const last = useRef(0);
  useEffect(() => {
    let stop = false;
    async function tick() {
      try {
        const r = await api.get<OptEvents>(`/v3/optimizations/${id}/events?after=${last.current}`);
        if (stop) return;
        if (r.events.length) { last.current = r.events[r.events.length - 1].id; setEvents((e) => [...e, ...r.events]); }
        setLive(r);
        if (!ACTIVE.has(r.status)) { onFinished(); return; }
      } catch { /* transient: keep polling */ }
      if (!stop) setTimeout(tick, 1000);
    }
    tick();
    return () => { stop = true; };
  }, [id, active]); // eslint-disable-line react-hooks/exhaustive-deps
  return { events, live };
}

function JobDetail({ id, onChange }: { id: string; onChange: () => void }) {
  const { data, error, reload } = useResource(() => api.get<OptJobDetail>(`/v3/optimizations/${id}`), [id]);
  const [err, setErr] = useState<ApiError | null>(null);
  const { events, live } = useLiveEvents(id, true, () => { reload(); onChange(); });
  if (error) return <ErrorBox error={error} />;
  if (!data) return <LoadingBlock />;
  const status = live?.status ?? data.status;
  const progress = live?.progress ?? data.progress;
  const rec = data.recommendation;
  const rel = rec?.release;
  const byCand = (cid: string, part: string) => data.case_results.filter((r) => r.candidate_id === cid && r.partition === part);
  const base = data.candidates.find((c) => c.role === "baseline");
  const fin = data.candidates.find((c) => c.status === "recommended" || c.status === "finalist");
  // M1 PR 4: the backend's promotability (the same checks approval enforces), not a client-side guess.
  const prom = data.promotability;
  const canApprove = status === "AWAITING_REVIEW" && prom?.promotable === true;
  async function approve() {
    setErr(null);
    try {
      const act = await api.get<{ revision: number }>(`/agents/${data!.agent_id}/active-configuration`);
      await api.post(`/agents/${data!.agent_id}/promotions`, { autopilot_job_id: id, expected_revision: act.revision, actor: "local-user", reason: "approved in Optimize UI" });
      reload(); onChange();
    } catch (e) { setErr(e as ApiError); }
  }
  async function reject() {
    setErr(null);
    try { await api.post(`/autopilot/jobs/${id}/reject`, { actor: "local-user", reason: "rejected in Optimize UI" }); reload(); onChange(); } catch (e) { setErr(e as ApiError); }
  }
  async function cancel() {
    setErr(null);
    try { await api.post(`/v3/optimizations/${id}/cancel`, {}); reload(); onChange(); } catch (e) { setErr(e as ApiError); }
  }
  return (
    <div className="mt-5 grid gap-5 lg:grid-cols-[1fr_400px]">
      <div className="min-w-0 space-y-5">
        {ACTIVE.has(status) && <Card className="p-4">
          <div className="mb-2 flex items-center justify-between text-sm"><span><b>{status === "PENDING" ? "Queued" : "Running"}</b> · stage {live?.stage ?? data.stage ?? "—"}
            {data.cancel_requested_at && <Badge tone="warn" className="ml-2">cancelling</Badge>}</span>
            <Button scope="operate" size="sm" variant="secondary" onClick={cancel} disabled={!!data.cancel_requested_at}><Ban className="h-3.5 w-3.5" />Cancel</Button></div>
          <Progress value={progress?.case_runs ?? 0} total={progress?.max_case_runs ?? 1} />
          <div className="mt-1 text-xs text-muted">{progress?.case_runs ?? 0} sandbox case runs (budget {progress?.max_case_runs ?? "?"}) · {progress?.candidates ?? 0} candidates
            {progress?.reused_results ? ` · ${progress.reused_results} results reused after resume` : ""}</div>
        </Card>}
        {rel && <ReleasePanel d={rel} />}
        {!rel && rec?.reasons && !ACTIVE.has(status) && <Card className="p-4 text-sm text-muted">{status}: {rec.reasons.join("; ")}</Card>}
        <Card className="min-w-0">
          <CardHeader title={`Job ${id.slice(0, 8)} · ${data.agent_id}`} subtitle={`owner ${data.owner ?? "—"} · ${rec?.candidates_evaluated ?? progress?.candidates ?? 0} candidates · ${data.budget_used?.case_runs ?? progress?.case_runs ?? 0} sandbox case runs`}
            right={status === "AWAITING_REVIEW" ? <div className="flex gap-2">
              <Button scope="approve" size="sm" onClick={approve} disabled={!canApprove} title={canApprove ? "promote the recommended version" : prom?.message ?? "not promotable"}><Check className="h-3.5 w-3.5" />Approve &amp; promote</Button>
              <Button scope="operate" size="sm" variant="secondary" onClick={reject}><X className="h-3.5 w-3.5" />Reject</Button></div> : undefined} />
          <div className="space-y-4 px-5 py-4 text-sm">
            <ErrorBox error={err} title="Not promoted" />
            {status === "AWAITING_REVIEW" && prom && !prom.promotable && <div role="status" className="rounded-lg border border-warn/40 bg-warn/5 px-3 py-2 text-xs">
              <b className="text-warn">Not promotable{prom.stale ? " (stale recommendation)" : ""}:</b> {prom.message} <span className="font-mono text-faint">[{prom.code}]</span>
              <div className="mt-1 text-faint">The recorded decision is kept as history; it no longer passes the checks approval enforces now.</div></div>}
            {rec?.diff && Object.keys(rec.diff).length > 0 && <div className="font-mono text-[11px]">{Object.entries(rec.diff).map(([k, v]) => <div key={k}>{k}: {String(v.from)} → {String(v.to)}</div>)}</div>}
            {base && fin && rec?.holdout && <div>
              <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-faint">Holdout, paired by case (never used for selection)</div>
              <table className="w-full text-xs"><thead><tr><Th>Case</Th><Th>Baseline</Th><Th>Finalist</Th></tr></thead><tbody>
                {byCand(base.id, "holdout").map((b) => { const f = byCand(fin.id, "holdout").find((x) => x.case_key === b.case_key); return (
                  <tr key={b.case_key}><Td className="font-mono">{b.case_key}</Td>
                    <Td>{b.trace_id ? <Link href={`/runs/${b.trace_id}`}><Badge tone={b.passed ? "ok" : "bad"}>{b.passed ? "pass" : "fail"}</Badge></Link> : "—"}</Td>
                    <Td>{f?.trace_id ? <Link href={`/runs/${f.trace_id}`}><Badge tone={f.passed ? "ok" : "bad"}>{f.passed ? "pass" : "fail"}</Badge></Link> : "—"}</Td></tr>); })}
              </tbody></table></div>}
            <div>
              <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-faint">Candidates (optimization partition)</div>
              <ul className="space-y-0.5 text-xs">{data.candidates.map((c) => <li key={c.id} className="flex justify-between gap-2"><span className="font-mono">{c.name}</span>
                <span className="flex items-center gap-1.5 tabular-nums">{c.scores?.optimization ? `${c.scores.optimization.passed}/${c.scores.optimization.n}` : ""}<Badge tone={c.status === "recommended" ? "ok" : c.status === "invalid" ? "bad" : "neutral"}>{c.status}</Badge></span></li>)}</ul></div>
          </div>
        </Card>
      </div>
      <div className="space-y-5">
        <Card><CardHeader title="Timeline" subtitle="persisted events" />
          <ul className="max-h-96 space-y-1 overflow-y-auto px-5 py-4 text-xs text-muted">{(events.length ? events : data.events).map((e, i) => <li key={i}><span className="font-mono text-faint">{e.stage}</span> {e.message}</li>)}</ul></Card>
        <Link href={`/configurations?agent=${data.agent_id}`} className="block text-xs text-accent hover:underline">Configuration history and rollback for {data.agent_id} →</Link>
        <InfoNote>Approval promotes a new registry version with optimistic concurrency, and the server re-checks the release decision (policy version, baseline, verdict) at that moment. Rollback is on the agent&apos;s configuration history.</InfoNote>
      </div>
    </div>
  );
}

function ReleasePanel({ d }: { d: ReleaseDecisionT }) {
  const eligible = d.deployment === "ELIGIBLE";
  const Icon = eligible ? ShieldCheck : d.safety === "VIOLATION" ? ShieldAlert : ShieldQuestion;
  const groups: [string, string][] = [["quality", "Quality"], ["safety", "Safety invariants"], ["evidence", "Evidence"]];
  return (
    <Card className={eligible ? "border-ok/40" : d.safety === "VIOLATION" ? "border-bad/50" : "border-warn/50"}>
      <div className="flex flex-wrap items-center gap-2 border-b border-line px-5 py-3">
        <Icon className={`h-5 w-5 ${eligible ? "text-ok" : d.safety === "VIOLATION" ? "text-bad" : "text-warn"}`} />
        <b>{eligible ? "Eligible for promotion" : d.label === "UNSAFE_IMPROVEMENT" ? "Unsafe improvement: promotion blocked" : "Not eligible: promotion blocked"}</b>
        <Badge>quality {d.quality.toLowerCase().replaceAll("_", " ")}</Badge>
        <Badge tone={d.safety === "COMPLIANT" ? "ok" : d.safety === "VIOLATION" ? "bad" : "warn"}>safety {d.safety.toLowerCase().replaceAll("_", " ")}</Badge>
        <Badge tone={eligible ? "ok" : "bad"}>{d.deployment.toLowerCase()}</Badge>
      </div>
      <div className="space-y-3 px-5 py-4 text-xs">
        <ul className="list-disc pl-4 text-muted">{d.reasons.map((r) => <li key={r}>{r}</li>)}</ul>
        {groups.map(([g, title]) => { const gs = d.gates.filter((x) => (x.group ?? "quality") === g); return gs.length ? (
          <div key={g}><div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-faint">{title}</div>
            <ul className="space-y-1">{gs.map((x) => <li key={x.name}><Badge tone={GT[x.status]}>{x.status.replaceAll("_", " ")}</Badge> <span className="font-mono">{x.name}</span> <span className="text-muted">{x.detail}</span>
              {!!x.evidence?.offenders?.length && <div className="ml-4 mt-0.5 flex flex-wrap gap-1">{x.evidence.offenders.map((o) => o.trace_id
                ? <Link key={o.trace_id} href={`/runs/${o.trace_id}`} className="rounded border border-bad/30 px-1 font-mono text-[11px] text-bad hover:underline">{o.case_key} ({o.partition}) = {String(o.value)}</Link>
                : <span key={o.case_key} className="font-mono text-[11px]">{o.case_key}</span>)}</div>}</li>)}</ul></div>) : null; })}
        <div className="text-faint">Policy {d.policy_id} v{d.policy_version} · decision {d.id.slice(0, 8)} · {d.disclaimer}</div>
      </div>
    </Card>
  );
}
