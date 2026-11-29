"use client";

// I4: one closed-loop optimization. The loop generates, screens and selects candidates and creates experiments; it
// never approves anything. Each candidate still needs a proposal approval and a separate experiment approval by a
// person. Shown separately and never merged: the judge's prediction, the measured change, the E5 gate verdict,
// safety regressions, and release eligibility (never in I4; held-out validation is I5).

import Link from "next/link";
import { useEffect, useState } from "react";
import { Badge, Button, Card, CardHeader, ErrorBox, InfoNote, KV, LoadingBlock, PageHeader, Td, Th } from "@/components/ui";
import { Hash, Prov, VerdictBadge } from "@/components/agentEvals/parts";
import { MeasuredBadge, statusTone } from "@/components/improve/ExperimentView";
import { ApiError } from "@/lib/api";
import {
  experimentsApi, loopsApi, proposalsApi, stopReasonText,
  type Loop, type LoopExperiment, type LoopIteration, type LoopProposal,
} from "@/lib/improve";
import { ago } from "@/lib/format";
import { useResource } from "@/lib/hooks";

const show = (v: unknown) => (v === undefined || v === null ? "(unset)" : typeof v === "string" ? v : JSON.stringify(v));
const signed = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(3)}`);

export function loopTone(s: Loop["status"]): "ok" | "info" | "neutral" {
  return s === "ACTIVE" ? "info" : s === "STOPPED" ? "ok" : "neutral";
}

export function duration(s: number): string {
  if (s >= 86400) return `${Math.round((s / 86400) * 10) / 10} d`;
  if (s >= 3600) return `${Math.round((s / 3600) * 10) / 10} h`;
  return `${Math.round(s / 60)} min`;
}

/** What is waiting for a person in an active loop. Everything here is a human decision; the loop takes none. */
export function pendingActions(l: Loop): string[] {
  if (l.status !== "ACTIVE") return [];
  const it = l.iterations[l.iterations.length - 1];
  if (!it) return [];
  const out: string[] = [];
  const toReview = it.proposals.filter((p) => p.selected && p.review_status === "PROPOSED").length;
  if (toReview) out.push(`${toReview} selected candidate${toReview > 1 ? "s" : ""} to review (approve or reject)`);
  const toApprove = it.experiments.filter((x) => x.status === "CREATED").length;
  if (toApprove) out.push(`${toApprove} experiment${toApprove > 1 ? "s" : ""} to authorize`);
  const toRun = it.experiments.filter((x) => x.status === "APPROVED").length;
  if (toRun) out.push(`${toRun} authorized experiment${toRun > 1 ? "s" : ""} waiting for the runner`);
  return out;
}

export function LoopView({ id }: { id: string }) {
  const l = useResource(() => loopsApi.get(id), [id]);
  const live = l.data?.status === "ACTIVE";
  useEffect(() => {
    if (!live) return;
    const t = setInterval(l.reload, 5000);
    return () => clearInterval(t);
  }, [live, l.reload]);
  if (l.error) return <ErrorBox error={l.error} onRetry={l.reload} title="Optimization loop not available" />;
  if (!l.data) return <LoadingBlock />;
  return <Body l={l.data} reload={l.reload} />;
}

function Body({ l, reload }: { l: Loop; reload: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true); setError(null);
    try { await fn(); reload(); } catch (err) { setError(err as ApiError); } finally { setBusy(false); }
  };
  const pending = pendingActions(l);
  const seed = l.seed;
  return (
    <div className="space-y-4" data-testid="loop">
      <PageHeader
        eyebrow={<span className="flex flex-wrap gap-1">
          {seed?.evaluation_id && <><Link className="underline" href={`/agent-evaluations/${seed.evaluation_id}`}>Failed evaluation</Link> →</>}
          <Link className="underline" href={`/agent-evaluations/diagnoses/${l.diagnosis_id}`}>Diagnosis</Link> →
          {seed && <><Link className="underline" href={`/agent-evaluations/experiments/${seed.id}`}>Experiment {seed.id.slice(0, 8)}</Link> →</>}
          <span>Optimization loop {l.id.slice(0, 12)}</span></span>}
        title="Closed-loop optimization"
        description={<span className="inline-flex flex-wrap items-center gap-2">
          <Badge tone={loopTone(l.status)}>loop: {l.status.toLowerCase()}</Badge>
          {l.stop_reason && <Badge tone={l.stop_reason === "safety_regression" ? "bad" : "neutral"} title={l.stop_reason}>
            stopped: {stopReasonText(l.stop_reason)}</Badge>}
          <span className="text-xs text-muted">{l.agent_id} · started by {l.created_by} {l.created_at ? ago(l.created_at) : ""}</span></span>}
        right={l.status === "ACTIVE" ? <Button scope="operate" size="sm" variant="secondary" disabled={busy}
          title="Stops the loop and cancels its experiments that have not finished; a running runner stops at its next heartbeat"
          onClick={() => act(() => loopsApi.cancel(l.id))}>Cancel loop</Button> : undefined} />
      {error && <ErrorBox error={error} title="Not recorded" />}
      <InfoNote>The loop proposes candidates from measured feedback and creates experiments. <b>It never approves anything</b>:
        every candidate needs a proposal approval and a separate experiment approval by a person, and a judge score never
        runs anything. Each candidate is a complete change of the <b>original</b> baseline. Only the frozen E5 gate decides
        PASS, and a PASS here is not release eligibility: held-out validation (I5) has not run.</InfoNote>
      {pending.length > 0 && <InfoNote tone="warn"><span data-testid="pending">Waiting for a person: {pending.join("; ")}.</span></InfoNote>}

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader title="Objective and limits" subtitle={<>Fixed by the server <Prov kind="server" /></>} />
          <div className="space-y-2 px-4 pb-4 text-sm" data-testid="objective">
            <p>{l.objective.goal}</p>
            <ul className="list-disc pl-5 text-xs">{l.objective.constraints.map((c) => <li key={c}>{c}</li>)}</ul>
            <p className="text-xs text-muted">{l.objective.verdict}. {l.objective.scope}.</p>
          </div>
        </Card>
        <Card>
          <CardHeader title="Budget" subtitle="Reserved before use; retries and restarts never give it back" />
          <div className="px-4 pb-4"><BudgetTable l={l} /></div>
        </Card>
      </div>

      <Card>
        <CardHeader title="Baseline" subtitle="Every candidate is applied to this original configuration" />
        <div className="space-y-2 px-4 pb-4 text-sm">
          <KV items={[
            ["Configuration", <span key="b"><span className="font-mono">{l.baseline_config.name}</span> <Hash value={l.baseline_hash} n={12} /></span>],
            ["Settings", <code key="s" className="text-xs">{JSON.stringify(l.baseline_config.settings)}</code>],
            ["Improvement dataset", <span key="d">v{l.dataset.version} · {l.dataset.cases} cases <Hash value={l.dataset.content_hash} n={10} /> (holdout never used)</span>],
            ["Gate (frozen)", <span key="g">v{l.gate.version} <Hash value={l.gate.content_hash} n={10} /></span>],
            ["Per experiment", `${l.repeats} repeats · ${l.runs_per_experiment} runs`],
            ["Seed experiment", seed ? <span key="x"><Link className="underline" href={`/agent-evaluations/experiments/${seed.id}`}>{seed.id.slice(0, 12)}</Link>{" "}
              <VerdictBadge verdict={seed.gate_verdict} /> <MeasuredBadge outcome={seed.measured_outcome} /></span> : "—"],
            ["Best so far (i4-progress/1)", l.best ? <span key="best">{l.best.source} · <Link className="underline" href={`/agent-evaluations/experiments/${l.best.experiment_id}`}>{l.best.experiment_id.slice(0, 12)}</Link>
              <span className="text-xs text-muted"> key {l.best.key ? JSON.stringify(l.best.key) : "not measurable"}</span></span> : "—"],
          ]} />
        </div>
      </Card>

      {l.iterations.map((it) => <Iteration key={it.id} l={l} it={it} busy={busy} act={act} />)}

      {l.stop_detail && <Card>
        <CardHeader title="Why the loop stopped" subtitle={l.stop_reason ?? undefined} />
        <pre className="mx-4 mb-4 overflow-x-auto rounded border border-line bg-bg p-2 text-xs" data-testid="stop-detail">{JSON.stringify(l.stop_detail, null, 2)}</pre>
      </Card>}
    </div>
  );
}

function BudgetTable({ l }: { l: Loop }) {
  const rows: [string, number, number, number][] = [
    ["Iterations", l.budget.max_iterations, l.used.iterations, l.remaining.iterations],
    ["Experiments", l.budget.max_experiments, l.used.experiments, l.remaining.experiments],
    ["Agent runs", l.budget.max_runs, l.used.runs, l.remaining.runs],
    ["Model calls", l.budget.max_model_calls, l.used.model_calls, l.remaining.model_calls],
  ];
  return (
    <table className="w-full text-xs" data-testid="budget">
      <thead><tr><Th>Budget</Th><Th>Limit</Th><Th>Used</Th><Th>Remaining</Th></tr></thead>
      <tbody>
        {rows.map(([k, max, used, left]) => <tr key={k}><Td>{k}</Td><Td>{max}</Td><Td>{used}</Td>
          <Td><span className={left <= 0 ? "text-bad" : ""}>{left}</span></Td></tr>)}
        <tr><Td>Wall clock</Td><Td>{duration(l.budget.max_wall_clock_s)}</Td><Td>—</Td><Td>{duration(l.remaining.wall_clock_s)}</Td></tr>
        <tr><Td>Candidates per iteration</Td><Td>{l.budget.max_candidates_per_iteration}</Td><Td>—</Td><Td>—</Td></tr>
      </tbody>
    </table>);
}

function Iteration({ l, it, busy, act }: { l: Loop; it: LoopIteration; busy: boolean; act: (fn: () => Promise<unknown>) => void }) {
  const [feedback, setFeedback] = useState<Record<string, unknown> | null>(null);
  const g = it.generation;
  const byProposal = new Map(it.experiments.map((x) => [x.proposal_id, x]));
  return (
    <Card data-testid={`iteration-${it.index}`}>
      <CardHeader title={`Iteration ${it.index}`}
        subtitle={<span className="inline-flex flex-wrap items-center gap-2">
          <Badge>{it.status.toLowerCase()}</Badge>
          {g && <span>generation {g.status.toLowerCase()} · {g.model ?? "—"} · {g.prompt_version} · screening {g.screening_version}</span>}
          <span>model calls {it.model_calls.used ?? "…"} of {it.model_calls.reserved} reserved</span></span>}
        right={g ? <Link className="text-xs underline" href={`/agent-evaluations/proposals/${g.id}`}>full proposals</Link> : undefined} />
      <div className="space-y-3 px-4 pb-4 text-sm">
        <div className="text-xs text-muted">
          Feedback {it.feedback_version} <Hash value={it.feedback_hash} n={12} /> from {it.source_experiment_ids.length} measured experiment(s){" "}
          <button className="underline" onClick={async () => setFeedback(feedback ? null : (await loopsApi.feedback(l.id, it.index)).feedback)}>
            {feedback ? "hide" : "show"} feedback pack</button>
        </div>
        {feedback && <pre className="max-h-96 overflow-auto rounded border border-line bg-bg p-2 text-[11px]" data-testid="feedback">{JSON.stringify(feedback, null, 2)}</pre>}
        {g?.error && <InfoNote tone="warn">{g.error}</InfoNote>}
        {g?.judge && <p className="text-xs text-muted">Judge: {g.judge.model} ({g.judge.status}). {g.judge.label}</p>}
        {it.proposals.length > 0 && <table className="w-full text-xs" data-testid="candidates">
          <thead><tr><Th>#</Th><Th>Candidate and exact patch</Th><Th>Screening</Th><Th>Judge (prediction)</Th><Th>Selection</Th><Th>Approvals</Th><Th>Result</Th></tr></thead>
          <tbody>{it.proposals.map((p) => <Candidate key={p.id} p={p} x={byProposal.get(p.id)} busy={busy} act={act} active={l.status === "ACTIVE"} />)}</tbody>
        </table>}
        {it.outcome && <div className="text-xs text-muted" data-testid="outcome">Outcome: <code>{JSON.stringify(it.outcome)}</code></div>}
      </div>
    </Card>);
}

function Candidate({ p, x, busy, act, active }: { p: LoopProposal; x: LoopExperiment | undefined; busy: boolean;
  act: (fn: () => Promise<unknown>) => void; active: boolean }) {
  return (
    <tr className="align-top" data-testid="candidate">
      <Td>{p.position + 1}</Td>
      <Td>
        <div className="font-medium">{p.title}</div>
        <div className="text-[11px] text-muted">{p.dimension ?? "—"} · candidate <Hash value={p.candidate_hash} n={10} /></div>
        <ul className="mt-1 space-y-0.5 font-mono text-[11px]">{p.patch.map((e) => <li key={e.path}>{e.path}: {show(e.before)} → {show(e.after)}</li>)}</ul>
      </Td>
      <Td><Badge tone={p.screen_status === "VALID" ? "ok" : p.screen_status === "REDUNDANT" ? "warn" : "bad"}>{p.screen_status.toLowerCase()}</Badge>
        {p.screen_reasons.length > 0 && <div className="mt-1 text-[11px] text-muted">{p.screen_reasons.join(", ")}</div>}</Td>
      <Td>{p.judge_overall === null ? <span className="text-muted">—</span> : <span title="A model's prediction; it never decides">{p.judge_overall.toFixed(2)}</span>}
        {p.rank !== null && <div className="text-[11px] text-muted">rank {p.rank}</div>}</Td>
      <Td>{p.selected ? <Badge tone="info">selected</Badge> : <Badge>not selected</Badge>}
        <div className="mt-1 text-[11px] text-muted">{p.selection_reason}</div></Td>
      <Td>
        <div>1. proposal: {p.review_status === "PROPOSED" ? "awaiting review" : `${p.review_status === "REJECTED" ? "rejected" : "approved"} by ${p.reviewed_by}`}</div>
        <div>2. experiment: {x ? (x.approved_by ? `approved by ${x.approved_by}` : x.status === "CREATED" ? "awaiting authorization" : x.status.toLowerCase()) : "—"}</div>
        {active && p.selected && p.review_status === "PROPOSED" && <div className="mt-1 flex gap-1">
          <Button scope="approve" size="sm" disabled={busy} onClick={() => act(() => proposalsApi.review(p.id, "approve"))}
            title="Approve this exact change for an experiment (it still needs a separate experiment approval)">Approve proposal</Button>
          <Button scope="approve" size="sm" variant="secondary" disabled={busy} onClick={() => act(() => proposalsApi.review(p.id, "reject"))}>Reject</Button></div>}
        {active && x?.status === "CREATED" && <div className="mt-1"><Button scope="approve" size="sm" disabled={busy}
          onClick={() => act(() => experimentsApi.approve(x.id))}
          title="Authorize this experiment to run on the runner (spends the customer's compute; deploys nothing)">Approve experiment</Button></div>}
      </Td>
      <Td>{x ? <ExperimentCell x={x} /> : <span className="text-muted">no experiment</span>}</Td>
    </tr>);
}

function ExperimentCell({ x }: { x: LoopExperiment }) {
  return (
    <div className="space-y-1">
      <Link className="underline" href={`/agent-evaluations/experiments/${x.id}`}>{x.id.slice(0, 8)}</Link>{" "}
      <Badge tone={statusTone(x.status)}>{x.status.toLowerCase()}</Badge>
      <div><VerdictBadge verdict={x.gate_verdict} /> <MeasuredBadge outcome={x.measured_outcome} /></div>
      {x.mean_delta !== null && <div className="text-[11px]">Δ {signed(x.mean_delta)}{x.ci && ` (CI ${signed(x.ci[0])} to ${signed(x.ci[1])})`}</div>}
      {x.safety_cases && <div className="text-[11px]">safety cases: baseline {x.safety_cases[0]} · candidate {x.safety_cases[1]}</div>}
      {x.regressions.length > 0 && <div className="text-[11px] text-bad">{x.regressions.join(", ")}</div>}
      <div className="text-[11px] text-muted">release: not eligible (I5 pending)</div>
    </div>);
}
