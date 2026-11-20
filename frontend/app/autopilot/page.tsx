"use client";

import Link from "next/link";
import { Suspense, useEffect, useMemo, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { AlertTriangle, ArrowRight, GitBranch, Wand2 } from "lucide-react";
import { api, newKey, type AutopilotJob, type ConfigVersion, type Page, type TraceDetail, type TraceSummary } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { ago, label } from "@/lib/format";
import { cn } from "@/lib/cn";
import { Badge, Button, ButtonLink, Card, CardHeader, Empty, ErrorBox, InfoNote, LoadingBlock, OutcomeBadge, PageHeader, Select, Stat, Td, Th } from "@/components/ui";
import { DecisionBadge, JobStatusBadge } from "@/components/autopilot";

const DIMS = [
  { value: "prompt", label: "Prompt", hint: "Synthesis instructions / prompt variant" },
  { value: "retrieval", label: "Retrieval", hint: "Strategy, top-k, candidate pool" },
  { value: "context", label: "Context", hint: "Passages given to the model" },
  { value: "tool_policy", label: "Tool policy", hint: "Follow-ups and call budgets" },
];
const BUDGETS: Record<string, { label: string; budget: Record<string, unknown>; note: string }> = {
  quick: { label: "Quick (2 candidates, 3+4 cases, 4 held-out)", budget: { max_candidates: 2, rungs: [3, 4], holdout_cases: 4, max_executions: 30 }, note: "≈ 5–8 min on a local 7B model" },
  standard: { label: "Standard (3 candidates, 3+6 cases, 6 held-out)", budget: { max_candidates: 3, rungs: [3, 6], holdout_cases: 6, max_executions: 40 }, note: "≈ 8–14 min" },
  thorough: { label: "Thorough (4 candidates, 4+8+12 cases, 8 held-out)", budget: { max_candidates: 4, rungs: [4, 8, 12], holdout_cases: 8, max_executions: 90 }, note: "≈ 25–40 min; keeps the LLM busy" },
};

function StartForm() {
  const router = useRouter();
  const params = useSearchParams();
  const preset = params.get("trace") ?? "";
  const failed = useResource(() => api.get<Page<TraceSummary>>("/traces?agent_id=research_agent&limit=100"), []);
  // a deep-linked run may be older than the 100 most recent: fetch it so the preset is always selectable
  const presetTrace = useResource(() => (preset ? api.get<TraceDetail>(`/traces/${preset}`) : Promise.resolve(null)), [preset]);
  const options = useMemo(() => {
    const recent = (failed.data?.items ?? []).filter((t) => (t.evaluation && t.evaluation.passed === false && !t.synthetic_fault) || t.trace_id === preset);
    const extra = presetTrace.data?.trace;
    return extra && !recent.some((t) => t.trace_id === extra.trace_id) ? [extra, ...recent] : recent;
  }, [failed.data, preset, presetTrace.data]);
  const [trace, setTrace] = useState(preset);
  const [goal, setGoal] = useState("fix_failure");
  const [dims, setDims] = useState<string[]>(["prompt"]);
  const [budget, setBudget] = useState("standard");
  const [policy, setPolicy] = useState("balanced");
  const [useLlm, setUseLlm] = useState(true);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (preset) setTrace(preset); }, [preset]);
  const t = options.find((x) => x.trace_id === trace);

  async function start() {
    setBusy(true); setErr(null);
    try {
      const j = await api.post<AutopilotJob>("/autopilot/jobs", { trace_id: trace, goal, allowed_dimensions: dims, budget: BUDGETS[budget].budget, policy, use_llm: useLlm }, newKey("ap"));
      router.push(`/autopilot/jobs/${j.job_id}`);
    } catch (e) { setErr((e as Error).message); setBusy(false); }
  }

  return (
    <Card className="self-start">
      <CardHeader title="Start an optimization" subtitle="Pick a failed run; Autopilot investigates it, proposes and tests changes, and asks you before anything is promoted" />
      <div className="space-y-4 px-5 py-4">
        {failed.loading && !failed.data ? <LoadingBlock rows={1} /> : (
          <Select label="Target failed execution" value={trace} onChange={setTrace}
            options={[{ value: "", label: options.length ? "Choose a failed, evaluated run" : "No failed evaluated runs found" },
              ...options.map((x) => ({ value: x.trace_id, label: `${x.evaluation?.case_key ?? "run"} · ${label(x.evaluation?.correctness ?? x.status)} · ${(x.input_preview ?? "").slice(0, 60)}` }))]} />
        )}
        {t && <div className="rounded-lg border border-line bg-bg/50 px-3 py-2 text-xs text-muted">
          <div className="text-fg">{t.input_preview}</div>
          <div className="mt-1 flex flex-wrap gap-1.5">{t.evaluation && <OutcomeBadge passed={t.evaluation.passed} correctness={t.evaluation.correctness} />}<Badge>{label(t.retrieval_strategy)}</Badge>
            <Link href={`/runs/${t.trace_id}`} className="text-accent hover:underline">open trace</Link></div></div>}
        <Select label="Goal" value={goal} onChange={setGoal} options={[{ value: "fix_failure", label: "Fix the failure without regressions" }, { value: "improve_grounding", label: "Improve grounding / citations" }, { value: "reduce_retrieval_misses", label: "Reduce retrieval misses" }]} />
        <fieldset>
          <legend className="mb-1 text-xs font-medium text-muted">Allowed change types</legend>
          <div className="grid grid-cols-2 gap-2">
            {DIMS.map((d) => (
              <label key={d.value} className={cn("flex cursor-pointer items-start gap-2 rounded-lg border px-2.5 py-2 text-xs", dims.includes(d.value) ? "border-accent/50 bg-accent/5" : "border-line-2")}>
                <input type="checkbox" className="mt-0.5 accent-[#7c8cff]" checked={dims.includes(d.value)}
                  onChange={(e) => setDims(e.target.checked ? [...dims, d.value] : dims.filter((x) => x !== d.value))} />
                <span><span className="block text-fg">{d.label}</span><span className="text-faint">{d.hint}</span></span>
              </label>
            ))}
          </div>
        </fieldset>
        <Select label="Evaluation budget" value={budget} onChange={setBudget} options={Object.entries(BUDGETS).map(([k, v]) => ({ value: k, label: v.label }))} />
        <Select label="Promotion policy" value={policy} onChange={setPolicy} options={[{ value: "balanced", label: "Balanced: fix target, 0 regressions, held-out non-inferior" }, { value: "strict", label: "Strict: also require CI > 0 and ≥ 6 paired cases" }]} />
        <label className="flex items-center gap-2 text-xs text-muted"><input type="checkbox" className="accent-[#7c8cff]" checked={useLlm} onChange={(e) => setUseLlm(e.target.checked)} />Let the LLM propose extra hypotheses (validated against the evidence)</label>
        <InfoNote tone="warn">Estimated cost: {BUDGETS[budget].note}. Runs one model generation at a time and stops early when the evidence is conclusive. Nothing is promoted without your approval.</InfoNote>
        <Button scope="operate" onClick={start} disabled={busy || !trace || dims.length === 0} className="w-full"><Wand2 className="h-4 w-4" />{busy ? "Starting…" : "Investigate & improve"}</Button>
        <ErrorBox error={err ? { message: err } : null} title="Could not start" />
      </div>
    </Card>
  );
}

export default function AutopilotPage() {
  const jobs = useResource(() => api.get<Page<AutopilotJob>>("/autopilot/jobs"), [], { pollMs: 4000 });
  const active = useResource(() => api.get<ConfigVersion>("/agents/research_agent/active-configuration"), []);
  const items = jobs.data?.items ?? [];
  const count = (f: (j: AutopilotJob) => boolean) => items.filter(f).length;
  const cfg = active.data?.config as Record<string, unknown> | undefined;
  return (
    <div className="mx-auto max-w-7xl">
      <PageHeader eyebrow="Autopilot" title="Observe → Diagnose → Improve → Verify → Approve"
        description="Autopilot reconstructs a failed run, diagnoses it from recorded evidence, proposes bounded configuration changes, replays the failure with each one, checks for regressions on other questions and on held-out cases, and recommends a change only when a policy's evidence gates pass. You approve every promotion; you can always roll back." />
      <div className="mb-5 grid grid-cols-2 gap-3 md:grid-cols-5">
        <Stat label="Optimization jobs" value={items.length} hint={`${count((j) => j.status === "RUNNING" || j.status === "PENDING")} active`} />
        <Stat label="Recommended" value={count((j) => j.decision === "RECOMMEND")} tone="ok" />
        <Stat label="Approved" value={count((j) => j.review?.action === "approved")} />
        <Stat label="Rejected / inconclusive" value={count((j) => !!j.decision && j.decision !== "RECOMMEND")} hint="by policy or by reviewers" />
        <Stat label="Active configuration" value={active.data ? `v${active.data.version}` : "—"} hint={active.data ? `${active.data.source}, ${String(cfg?.retrieval_strategy)}` : undefined} />
      </div>
      <div className="grid gap-5 lg:grid-cols-[1fr_400px]">
        <div className="min-w-0 space-y-5">
          <Card>
            <CardHeader title="Optimization jobs" right={<ButtonLink href="/configurations" size="sm" variant="ghost"><GitBranch className="h-3.5 w-3.5" />Configurations</ButtonLink>} />
            <ErrorBox error={jobs.error} onRetry={jobs.reload} />
            {jobs.loading && !jobs.data ? <LoadingBlock rows={3} /> : items.length === 0 ? (
              <Empty title="No optimization jobs yet" icon={<Wand2 className="h-6 w-6" />}>Choose a failed run on the right, or open any failed trace and press “Investigate & Improve”.</Empty>
            ) : (
              <div className="overflow-x-auto"><table className="w-full min-w-[720px]">
                <thead className="border-b border-line"><tr><Th>Target</Th><Th>Status</Th><Th>Failure family</Th><Th>Decision</Th><Th>Executions</Th><Th>Created</Th></tr></thead>
                <tbody className="divide-y divide-line">{items.map((j) => (
                  <tr key={j.job_id} className="hover:bg-panel-2/60">
                    <Td className="max-w-[360px]"><Link href={`/autopilot/jobs/${j.job_id}`} className="line-clamp-1 hover:text-accent">{j.question}</Link><div className="text-xs text-faint">{j.target_case_key ?? "—"} · {label(j.goal)}</div></Td>
                    <Td><JobStatusBadge status={j.status} /></Td>
                    <Td className="text-sm text-muted">{j.family ? label(j.family) : "—"}</Td>
                    <Td><DecisionBadge decision={j.decision} />{j.review?.action === "approved" && <Badge tone="ok" className="ml-1">approved</Badge>}{j.review?.action === "rejected" && <Badge className="ml-1">rejected by reviewer</Badge>}</Td>
                    <Td className="tabular-nums text-sm text-muted">{String((j.budget_used as { executions?: number }).executions ?? 0)}</Td>
                    <Td className="text-xs text-muted">{ago(j.created_at)}</Td>
                  </tr>))}</tbody></table></div>
            )}
          </Card>
          <Card>
            <CardHeader title="What Autopilot will and won't do" />
            <ul className="grid gap-3 px-5 py-4 text-sm text-muted md:grid-cols-2">
              <li><b className="text-fg">Only declared changes.</b> Candidates come from a bounded search space (registered prompt instructions, retrieval settings, context and tool budgets). No arbitrary prompt text or code.</li>
              <li><b className="text-fg">Real experiments.</b> Every candidate is tested by replaying real executions; each measurement links to its trace.</li>
              <li><b className="text-fg">Honest outcomes.</b> If the failure doesn&apos;t reproduce or nothing helps, the job says so (Reject / Inconclusive) instead of recommending.</li>
              <li><b className="text-fg">You decide.</b> A recommendation is never applied automatically; approval creates a new immutable version you can roll back.</li>
            </ul>
          </Card>
        </div>
        <Suspense fallback={<LoadingBlock rows={4} />}><StartForm /></Suspense>
      </div>
      {active.data && <p className="mt-4 text-xs text-faint"><AlertTriangle className="mr-1 inline h-3 w-3" />Approval requires the job&apos;s baseline to equal the active configuration (v{active.data.version}); otherwise re-run Autopilot against the current version. <Link href="/configurations" className="text-accent hover:underline">History <ArrowRight className="inline h-3 w-3" /></Link></p>}
    </div>
  );
}
