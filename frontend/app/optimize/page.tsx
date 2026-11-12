"use client";

import Link from "next/link";
import { useState } from "react";
import { Check, Wand2, X } from "lucide-react";
import { api, type AgentReg, type ApiError, type V3Gate, type OptJob, type OptJobDetail, type Page, type TraceSummary } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { ago } from "@/lib/format";
import { Badge, Button, Card, CardHeader, Empty, ErrorBox, InfoNote, LoadingBlock, PageHeader, Select, Td, Th } from "@/components/ui";

const GT = { pass: "ok", fail: "bad", warn: "warn" } as const;

export default function OptimizePage() {
  const agents = useResource(() => api.get<{ items: AgentReg[] }>("/v3/agents"), []);
  const jobs = useResource(() => api.get<{ items: OptJob[] }>("/v3/optimizations"), [], { pollMs: 10000 });
  const optimizable = (agents.data?.items ?? []).filter((a) => a.effective_level === "OPTIMIZE" && a.agent_id !== "research_agent");
  const [agent, setAgent] = useState("refund_agent");
  const [open, setOpen] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<ApiError | null>(null);
  const recent = useResource(() => api.get<Page<TraceSummary>>(`/traces?agent_id=${agent}&limit=1`), [agent]);

  async function start() {
    const src = recent.data?.items[0]?.trace_id;
    if (!src) { setErr({ message: "Run the agent at least once first (Policies or Incidents page): optimization starts from a recorded run." } as ApiError); return; }
    setBusy(true); setErr(null);
    try { const r = await api.post<{ job_id: string }>(`/v3/agents/${agent}/optimize`, { source_trace_id: src }); setOpen(r.job_id); jobs.reload(); }
    catch (e) { setErr(e as ApiError); } finally { setBusy(false); }
  }
  return (
    <div className="mx-auto max-w-7xl">
      <PageHeader eyebrow="Optimize" title="Reliability optimization"
        description="One optimizer core for any agent with a trusted optimizer adapter. It searches allow-listed knobs on the optimization partition, then compares only the finalist with the baseline on the frozen holdout, paired by case. Nothing is promoted without human approval." />
      <ErrorBox error={err ?? jobs.error} onRetry={jobs.reload} />
      <Card className="mb-5 p-4"><div className="flex flex-wrap items-end gap-3">
        <Select label="Agent" value={agent} onChange={setAgent} options={optimizable.map((a) => ({ value: a.agent_id, label: a.display_name }))} />
        <Button onClick={start} disabled={busy || !optimizable.length}><Wand2 className="h-4 w-4" />{busy ? "Optimizing (sandbox runs)…" : "Start optimization"}</Button>
        <span className="text-xs text-muted">Deterministic simulator-backed agents: a job runs ~100–200 sandbox cases in seconds.</span>
      </div></Card>
      {!jobs.data ? <LoadingBlock /> : jobs.data.items.length === 0 ? <Empty title="No optimization jobs yet" /> : (
        <Card><div className="overflow-x-auto"><table className="w-full min-w-[760px]">
          <thead className="border-b border-line"><tr><Th>Job</Th><Th>Agent</Th><Th>Decision</Th><Th>Change</Th><Th>Optimization</Th><Th>Holdout</Th><Th>Status</Th></tr></thead>
          <tbody className="divide-y divide-line">{jobs.data.items.map((j) => (
            <tr key={j.job_id} className="cursor-pointer align-top hover:bg-panel-2/60" onClick={() => setOpen(open === j.job_id ? null : j.job_id)}>
              <Td className="font-mono text-xs">{j.job_id.slice(0, 8)}<div className="text-faint">{ago(j.created_at)}</div></Td>
              <Td className="text-xs">{j.agent_id}</Td>
              <Td><Badge tone={j.decision === "RECOMMEND" ? "ok" : j.decision === "REJECT" ? "bad" : "neutral"}>{j.decision ?? j.status}</Badge></Td>
              <Td className="font-mono text-[11px]">{Object.entries(j.recommendation?.diff ?? {}).map(([k, v]) => <div key={k}>{k}: {String(v.from)} → {String(v.to)}</div>)}</Td>
              <Td className="text-xs tabular-nums">{j.recommendation ? `${j.recommendation.optimization.baseline} → ${j.recommendation.optimization.finalist} / ${j.recommendation.optimization.n}` : "—"}</Td>
              <Td className="text-xs">{j.recommendation?.holdout ? `+${j.recommendation.holdout.improved.length} / −${j.recommendation.holdout.regressed.length} of ${j.recommendation.holdout.n}` : "not run"}</Td>
              <Td><Badge tone={j.status === "AWAITING_REVIEW" ? "warn" : "neutral"}>{j.status}</Badge>{j.review && <div className="text-[11px] text-faint">{j.review.action} by {j.review.actor}</div>}</Td>
            </tr>))}</tbody></table></div></Card>)}
      {open && <JobDetail id={open} onChange={jobs.reload} />}
    </div>
  );
}

function JobDetail({ id, onChange }: { id: string; onChange: () => void }) {
  const { data, error, reload } = useResource(() => api.get<OptJobDetail>(`/v3/optimizations/${id}`), [id]);
  const [err, setErr] = useState<ApiError | null>(null);
  if (error) return <ErrorBox error={error} />;
  if (!data) return <LoadingBlock />;
  const rec = data.recommendation;
  const byCand = (cid: string, part: string) => data.case_results.filter((r) => r.candidate_id === cid && r.partition === part);
  const base = data.candidates.find((c) => c.role === "baseline");
  const fin = data.candidates.find((c) => c.status === "recommended" || c.status === "finalist");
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
  return (
    <div className="mt-5 grid gap-5 lg:grid-cols-[1fr_380px]">
      <Card className="min-w-0">
        <CardHeader title={`Job ${id.slice(0, 8)} · ${data.agent_id}`} subtitle={`${rec?.candidates_evaluated ?? 0} candidates · ${data.budget_used?.case_runs ?? 0} sandbox case runs`}
          right={data.status === "AWAITING_REVIEW" ? <div className="flex gap-2"><Button size="sm" onClick={approve}><Check className="h-3.5 w-3.5" />Approve &amp; promote</Button><Button size="sm" variant="secondary" onClick={reject}><X className="h-3.5 w-3.5" />Reject</Button></div> : undefined} />
        <div className="space-y-4 px-5 py-4 text-sm">
          <ErrorBox error={err} />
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
      <div className="space-y-5">
        <Card><CardHeader title="Decision gates" />
          <ul className="space-y-1.5 px-5 py-4 text-xs">{(rec?.gates ?? []).map((g: V3Gate) => <li key={g.name}><Badge tone={GT[g.status]}>{g.status}</Badge> <span className="font-mono">{g.name}</span> <span className="text-muted">{g.detail}</span></li>)}
            {!rec?.gates.length && <li className="text-muted">{rec?.reasons.join("; ")}</li>}</ul></Card>
        <Card><CardHeader title="Timeline" /><ul className="space-y-1 px-5 py-4 text-xs text-muted">{data.events.map((e, i) => <li key={i}><span className="font-mono text-faint">{e.stage}</span> {e.message}</li>)}</ul></Card>
        <InfoNote>Approval promotes a new registry version with optimistic concurrency; rollback is on the agent&apos;s configuration history. Warnings (e.g. no holdout improvement, residual over-refunds) do not block a recommendation but must be read before approving.</InfoNote>
      </div>
    </div>
  );
}
