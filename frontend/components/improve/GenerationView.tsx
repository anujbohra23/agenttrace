"use client";

// I2: one candidate generation. For every candidate: the exact change (before -> after), what it addresses,
// deterministic screening, the judge's preliminary opinion, the selection reason, the human review and the
// experiment status. Predictions and opinions are labelled; nothing here is a measured result.

import Link from "next/link";
import { useEffect, useState } from "react";
import { Badge, Button, Card, CardHeader, ErrorBox, InfoNote, LoadingBlock, PageHeader } from "@/components/ui";
import { Hash, Prov, VerdictBadge } from "@/components/agentEvals/parts";
import { ApiError } from "@/lib/api";
import { agentEvalsApi } from "@/lib/agentEvals";
import { experimentsApi, originLabel, proposalsApi, type Generation, type Proposal } from "@/lib/improve";
import { MeasuredBadge, statusTone } from "@/components/improve/ExperimentView";
import { ProvenanceChain, ReviewBadge } from "@/components/improve/Review";
import { ago } from "@/lib/format";
import { useResource } from "@/lib/hooks";

const show = (v: unknown) => (v === undefined || v === null ? "(unset)" : typeof v === "string" ? v : JSON.stringify(v));

export function GenerationView({ id }: { id: string }) {
  const g = useResource(() => proposalsApi.generation(id), [id]);
  const pending = g.data && (g.data.status === "PENDING" || g.data.status === "RUNNING");
  useEffect(() => {
    if (!pending) return;
    const t = setInterval(g.reload, 3000);
    return () => clearInterval(t);
  }, [pending, g.reload]);
  if (g.error) return <ErrorBox error={g.error} onRetry={g.reload} title="Candidates not available" />;
  if (!g.data) return <LoadingBlock />;
  const x = g.data;
  const ps = x.proposals ?? [];
  return (
    <div className="space-y-4" data-testid="generation">
      <PageHeader eyebrow={<Link href={`/agent-evaluations/diagnoses/${x.diagnosis_id}`} className="underline">Diagnosis {x.diagnosis_id.slice(0, 12)}</Link>}
        title="Candidate improvements"
        description={<span className="inline-flex flex-wrap items-center gap-2">
          <Badge tone={x.status === "COMPLETED" ? "ok" : x.status === "FAILED" ? "bad" : "info"}>{x.status}</Badge>
          <span className="text-xs text-muted">by {x.author} · requested by {x.requested_by} · prompt {x.prompt_version ?? "—"} · screening {x.screening_version} · {x.created_at ? ago(x.created_at) : ""}</span>
          {x.feedback_hash && <span className="font-mono text-xs text-faint" title="the previous iteration's feedback given to the generator" data-testid="feedback-hash">feedback #{x.feedback_hash.slice(0, 12)}</span>}</span>} />
      {x.error && <ErrorBox error={new Error(x.error)} title="Generation failed" />}
      <InfoNote>Candidates are <b>proposals</b>. Their expected effects are predictions, and the judge&apos;s scores are a model&apos;s preliminary opinion. Only a real-agent experiment (I3), scored by AgentTrace and gated, shows whether a change helps.</InfoNote>
      <Card>
        <CardHeader title="Screening and selection" subtitle={<>Deterministic checks first <Prov kind="server" />; the optional judge only reorders valid candidates <Prov kind="model" /></>} />
        <div className="grid gap-1 px-4 pb-4 text-xs text-muted">
          <div>Baseline <span className="font-mono">{x.baseline.name}</span> <Hash value={x.baseline.config_hash} n={10} /> · surface <Hash value={x.surface_hash} n={10} /></div>
          <div>Judge: {x.judge ? <>{x.judge.model} ({x.judge.status}{x.judge.same_family ? ", same model family as the proposer" : ", a different model family from the proposer"})</> : "none configured: deterministic ranking"}</div>
          <div>Selection: up to {x.select_k}, ranked by {x.selection?.ranked_by ?? "—"} ({x.selection?.rule ?? "—"}); {x.selection?.selected.length ?? 0} shortlisted for experiments</div>
          <div>Tokens {x.input_tokens ?? "unknown"} in / {x.output_tokens ?? "unknown"} out · {x.latency_ms ? `${Math.round(x.latency_ms / 1000)} s` : "—"} · cost: not applicable (local model)
            {x.generator_trace_id && <> · <Link className="underline" href={`/runs/${x.generator_trace_id}`}>model-call trace</Link></>}</div>
        </div>
      </Card>
      {pending && <p className="text-sm text-muted">The proposal model is working…</p>}
      {ps.map((p) => <ProposalCard key={p.id} p={p} agentId={x.agent_id} onChange={g.reload} generation={x} />)}
    </div>
  );
}

function ProposalCard({ p, agentId, onChange, generation }: { p: Proposal; agentId: string; onChange: () => void; generation: Generation }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const tone = p.screen_status === "VALID" ? "ok" : p.screen_status === "REDUNDANT" ? "warn" : "bad";
  const act = async (d: "approve" | "reject") => {
    setBusy(true); setError(null);
    try { await proposalsApi.review(p.id, d); onChange(); } catch (err) { setError(err as ApiError); } finally { setBusy(false); }
  };
  return (
    <Card>
      <div className="space-y-3 p-4" data-testid="proposal">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-mono text-xs text-muted">C{p.position + 1}</span><b>{p.title}</b>
          <Badge tone={originLabel(p.author).tone} title="Who wrote this change">{originLabel(p.author).text}</Badge>
          <Badge tone={tone} title="Deterministic screening (server)">{p.screen_status}</Badge>
          {p.selected && <Badge tone="info">shortlisted #{p.rank}</Badge>}
          {p.dimension && <Badge>{p.dimension}</Badge>}
          <Badge tone={p.risk === "high" ? "bad" : p.risk === "medium" ? "warn" : "neutral"} title="The highest risk the surface declares for the changed settings">risk {p.risk}</Badge>
          <span className="text-xs text-muted">addresses {p.addresses.facts.length ? p.addresses.facts.join(", ") : "no diagnosed fact"}</span>
        </div>
        {p.screen_reasons.length > 0 && <ul className="list-disc pl-5 text-xs text-bad">{p.screen_reasons.map((r, i) => <li key={i}><b>{r.code}</b>: {r.detail}</li>)}</ul>}
        {p.patch.length > 0 && (
          <div className="space-y-2" data-testid="patch">{p.patch.map((d) => (
            <div key={d.path} className="grid gap-2 md:grid-cols-2">
              <div><div className="text-[11px] text-muted">{d.path}: current</div><pre className="whitespace-pre-wrap rounded border border-line bg-bg p-2 text-xs">{show(d.before)}</pre></div>
              <div><div className="text-[11px] text-muted">{d.path}: proposed</div><pre className="whitespace-pre-wrap rounded border border-ok/40 bg-bg p-2 text-xs">{show(d.after)}</pre></div>
            </div>))}</div>)}
        <div className="grid gap-1 text-sm">
          <div><span className="text-xs text-muted">Rationale {p.author.startsWith("model:") ? <Prov kind="model" /> : <Badge tone="info" title="written by the person who authored this proposal">human-authored</Badge>} </span>{p.rationale}</div>
          <div><span className="text-xs text-muted">Expected effect <Badge tone="warn">prediction, unverified</Badge> </span>{p.expected_effect}</div>
          {p.risks.length > 0 && <div className="text-xs"><span className="text-muted">Risks: </span>{p.risks.join(" · ")}</div>}
        </div>
        {p.judge_scores && (
          <div className="rounded border border-line p-2 text-xs" data-testid="judge">
            <span className="text-muted">Judge <Badge tone="violet">preliminary opinion (model)</Badge> overall {p.judge_scores.overall.toFixed(2)} · relevance {p.judge_scores.relevance} · root cause {p.judge_scores.addresses_root_cause} · regression risk {p.judge_scores.regression_risk} · uncertainty {p.judge_scores.uncertainty}</span>
            <div className="mt-1">{p.judge_scores.rationale}</div>
          </div>)}
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="text-muted">Selection:</span><span>{p.selection_reason}</span>
          {!(p.experiments ?? []).length && <><span className="text-muted">· Experiment:</span><Badge>not run</Badge>
            <span className="text-muted">· Measured result:</span><span>none yet</span></>}
          {p.candidate_config_hash && <><span className="text-muted">· candidate</span><Hash value={p.candidate_config_hash} n={10} /></>}
          <span className="text-muted">· est. {p.estimated_runs} runs</span>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={p.review_status === "APPROVED_FOR_EXPERIMENT" ? "ok" : p.review_status === "REJECTED" ? "bad" : "neutral"}>
            {p.review_status === "APPROVED_FOR_EXPERIMENT" ? "approved for an experiment" : p.review_status.toLowerCase()}</Badge>
          {p.reviewed_by && <span className="text-xs text-muted">by {p.reviewed_by}{p.reviewed_at ? ` · ${ago(p.reviewed_at)}` : ""}</span>}
          <ReviewBadge a={p.review_authorization} />
          {p.review_note && <span className="text-xs text-muted">note: {p.review_note}</span>}
          {p.review_status === "PROPOSED" && <>
            <Button scope="approve" size="sm" disabled={busy || p.screen_status !== "VALID"}
              title={p.screen_status !== "VALID" ? "Only a VALID candidate can be approved" : "Approve this candidate for a real-agent experiment (it does not deploy anything)"}
              onClick={() => act("approve")}>Approve for experiment</Button>
            <Button scope="approve" size="sm" variant="secondary" disabled={busy} onClick={() => act("reject")}>Reject</Button></>}
        </div>
        {error && <ErrorBox error={error} title="Review not recorded" />}
        {(p.experiments ?? []).length > 0 && (
          <div className="space-y-1 text-xs" data-testid="experiments">
            <div className="text-muted">Real-agent experiments</div>
            {p.experiments!.map((xx) => (
              <div key={xx.id} className="flex flex-wrap items-center gap-2">
                <Link className="font-mono underline" href={`/agent-evaluations/experiments/${xx.id}`}>{xx.id.slice(0, 12)}</Link>
                <Badge tone={statusTone(xx.status)}>execution: {xx.status.toLowerCase()}</Badge>
                {xx.gate_verdict && <><span className="text-muted">gate (E5):</span><VerdictBadge verdict={xx.gate_verdict} /></>}
                {xx.measured_outcome && <MeasuredBadge outcome={xx.measured_outcome} />}
              </div>))}
          </div>)}
        <ProvenanceChain generation={generation} proposal={p} />
        {p.review_status === "APPROVED_FOR_EXPERIMENT" && <NewExperiment p={p} agentId={agentId} onChange={onChange} />}
      </div>
    </Card>
  );
}

function NewExperiment({ p, agentId, onChange }: { p: Proposal; agentId: string; onChange: () => void }) {
  const gates = useResource(() => agentEvalsApi.gates(agentId), [agentId]);
  const [gate, setGate] = useState("");
  const [repeats, setRepeats] = useState(3);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const items = gates.data?.items ?? [];
  const chosen = gate || items[0]?.id || "";
  const create = async () => {
    setBusy(true); setError(null);
    try {
      const x = await experimentsApi.create({ proposal_id: p.id, gate_id: chosen, repeats,
        idempotency_key: `ui-${p.id.slice(0, 12)}-${Date.now()}` });
      onChange();
      window.location.assign(`/agent-evaluations/experiments/${x.id}`);
    } catch (err) { setError(err as ApiError); } finally { setBusy(false); }
  };
  return (
    <div className="flex flex-wrap items-end gap-2 border-t border-line pt-3 text-xs" data-testid="new-experiment">
      <label className="grid gap-1"><span className="text-muted">Regression gate</span>
        <select className="h-7 rounded border border-line-2 bg-panel-2 px-2" value={chosen} onChange={(ev) => setGate(ev.target.value)}>
          {items.map((g) => <option key={g.id} value={g.id}>{g.name} v{g.latest_version?.version ?? "?"}</option>)}
        </select></label>
      <label className="grid gap-1"><span className="text-muted">Repeats per case</span>
        <input type="number" min={1} max={10} value={repeats} onChange={(ev) => setRepeats(Number(ev.target.value))}
          className="h-7 w-16 rounded border border-line-2 bg-panel-2 px-2" /></label>
      <Button scope="operate" size="sm" disabled={busy || !chosen} onClick={create}
        title="Create an experiment on the diagnosed improvement dataset; it needs a separate approval before a runner may execute it">
        Create experiment</Button>
      {error && <ErrorBox error={error} title="Experiment not created" />}
    </div>
  );
}
