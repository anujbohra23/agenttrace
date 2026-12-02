"use client";

// I1: one diagnosis. Server-computed facts, the model's validated hypotheses and what failed validation are shown
// in separate sections, each labelled with where it comes from. A hypothesis is never presented as a finding.

import Link from "next/link";
import { useEffect, useState } from "react";
import { Badge, Button, Card, CardHeader, ErrorBox, InfoNote, LoadingBlock, PageHeader, Select, Td, Th } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { Hash, Prov } from "@/components/agentEvals/parts";
import { confidenceLabel, improveApi, proposalsApi, type Diagnosis, type DiagnosisRun, type Hypothesis } from "@/lib/improve";
import { ago } from "@/lib/format";
import { useResource } from "@/lib/hooks";
import { MODEL_OFF_REASON, modelFeatures, useAuth } from "@/lib/auth";

function RunLink({ r }: { r: DiagnosisRun }) {
  const label = `${r.case_id} r${r.repeat}`;
  return r.trace_id
    ? <Link className="font-mono text-xs underline" href={`/runs/${r.trace_id}`} title={`run ${r.run_id} (${r.outcome})`}>{label}</Link>
    : <span className="font-mono text-xs text-muted" title="no trace recorded">{label}</span>;
}

export function DiagnosisView({ id }: { id: string }) {
  const d = useResource(() => improveApi.diagnosis(id), [id]);
  const pending = d.data && (d.data.status === "PENDING" || d.data.status === "RUNNING");
  useEffect(() => {
    if (!pending) return;
    const t = setInterval(d.reload, 3000);
    return () => clearInterval(t);
  }, [pending, d.reload]);
  if (d.error) return <ErrorBox error={d.error} onRetry={d.reload} title="Diagnosis not available" />;
  if (!d.data) return <LoadingBlock />;
  const x = d.data;
  const tone = x.status === "COMPLETED" ? "ok" : x.status === "FAILED" ? "bad" : "info";
  return (
    <div className="space-y-4" data-testid="diagnosis">
      <PageHeader eyebrow={<Link href={`/agent-evaluations/${x.evaluation_id}`} className="underline">Evaluation {x.evaluation_id.slice(0, 12)}</Link>}
        title={`Diagnosis of “${x.config_name}”`}
        description={<span className="inline-flex flex-wrap items-center gap-2"><Badge tone={tone}>{x.status}</Badge>
          <span className="text-xs text-muted">model {x.model} ({x.provider}) · prompt {x.prompt_version} · {x.created_at ? ago(x.created_at) : ""}</span></span>} />
      {x.error && <ErrorBox error={new Error(x.error)} title="The diagnosis failed (facts below are still server-computed)" />}

      <Card>
        <CardHeader title="Observed facts" subtitle={<>Computed by AgentTrace from the scoring and verification records <Prov kind="server" /></>} />
        <div className="px-4 pb-4">
          {!x.facts ? <LoadingBlock rows={1} /> : x.facts.length === 0 ? <p className="text-sm text-muted">No evaluator failed.</p> : (
            <table className="w-full text-sm" data-testid="facts">
              <thead><tr><Th>Fact</Th><Th>Evaluator</Th><Th>Kind</Th><Th>Failed runs</Th><Th>Cases</Th></tr></thead>
              <tbody>{x.facts.map((f) => (
                <tr key={f.fact_id} className="border-t border-line">
                  <Td className="font-mono text-xs">{f.fact_id}</Td>
                  <Td className="font-mono text-xs">{f.evaluator ?? f.type}</Td>
                  <Td>{f.kind === "safety" ? <Badge tone="bad">safety</Badge> : f.kind === "evidence" ? <Badge tone="warn">missing evidence</Badge> : <Badge>{f.kind}</Badge>}</Td>
                  <Td>{f.kind === "evidence" ? `${f.unverified ?? 0} unverified, ${f.not_executed ?? 0} not executed, ${f.not_scorable ?? 0} not scorable` : `${f.failed_runs} / ${f.scored_runs}`}</Td>
                  <Td className="font-mono text-xs">{(f.cases ?? []).join(", ")}</Td></tr>))}</tbody>
            </table>)}
        </div>
      </Card>

      <Card>
        <CardHeader title="AI hypotheses" subtitle={<>Written by the diagnosis model and checked only for consistent references <Prov kind="model" /> — not verified causes</>} />
        <div className="space-y-3 px-4 pb-4">
          {pending && <p className="text-sm text-muted">The model is analyzing the evidence…</p>}
          {x.summary && <p className="text-sm"><span className="text-xs text-muted">Summary <Prov kind="model" /> </span>{x.summary}</p>}
          {(x.hypotheses ?? []).map((h, i) => <HypothesisCard key={i} h={h} />)}
          {x.status === "COMPLETED" && (x.hypotheses ?? []).length === 0 && <p className="text-sm text-muted">No hypothesis passed validation.</p>}
          <InfoNote>A hypothesis is the model&apos;s interpretation of the facts above. Confidence is the model&apos;s own estimate, capped at 0.8. Only a real experiment (I3) can confirm or refute it.</InfoNote>
        </div>
      </Card>

      {(x.rejected ?? []).length > 0 && (
        <Card>
          <CardHeader title="Rejected model output" subtitle="Failed deterministic validation and is not shown as a hypothesis" />
          <ul className="list-disc space-y-1 px-8 pb-4 text-sm" data-testid="rejected">{(x.rejected ?? []).map((r, i) => (
            <li key={i}><b>{r.title}</b>: {r.reason}{r.unknown ? ` (${r.unknown.join(", ")})` : ""}</li>))}</ul>
        </Card>)}

      {x.status === "COMPLETED" && <Candidates d={x} />}

      <Card>
        <CardHeader title="Provenance" subtitle="Inputs and the diagnosis model's own recorded call" />
        <div className="grid gap-1 px-4 pb-4 text-xs text-muted">
          <div>Scoring {x.scoring_id.slice(0, 12)} · suite <Hash value={x.suite_hash} n={10} /> · dataset <Hash value={x.dataset_hash} n={10} /> · evidence <Hash value={x.evidence_hash} n={10} /></div>
          <div>Tokens {x.input_tokens ?? "unknown"} in / {x.output_tokens ?? "unknown"} out · {x.latency_ms ? `${Math.round(x.latency_ms / 1000)} s` : "—"} · cost: not applicable (local model)</div>
          {x.diagnoser_trace_id && <div>Model call trace: <Link className="underline" href={`/runs/${x.diagnoser_trace_id}`}>{x.diagnoser_trace_id.slice(0, 12)}</Link></div>}
          <div>Requested by {x.requested_by}</div>
        </div>
      </Card>
    </div>
  );
}

function HypothesisCard({ h }: { h: Hypothesis }) {
  return (
    <div className="rounded-lg border border-line p-3" data-testid="hypothesis">
      <div className="flex flex-wrap items-center gap-2">
        <b className="text-sm">{h.title}</b><Prov kind="model" />
        <Badge tone="neutral" title="The model's own estimate, capped at 0.8">confidence {h.confidence.toFixed(2)} · {confidenceLabel(h.confidence)}</Badge>
        <span className="text-xs text-muted">explains {h.fact_ids.join(", ")}</span>
      </div>
      <p className="mt-2 text-sm">{h.hypothesis}</p>
      <div className="mt-2 flex flex-wrap items-center gap-2 text-xs"><span className="text-muted">Supporting runs:</span>
        {h.runs.length ? h.runs.map((r) => <RunLink key={r.run_id} r={r} />) : <span className="text-muted">none consistent with the cited facts</span>}</div>
      {h.unsupported_runs.length > 0 && <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-warn"><span>Cited but not supporting (set aside):</span>
        {h.unsupported_runs.map((r) => <RunLink key={r.run_id} r={r} />)}</div>}
      {h.opportunities.length > 0 && <div className="mt-2 text-xs"><span className="text-muted">Improvement opportunities (unverified):</span>
        <ul className="list-disc pl-5">{h.opportunities.map((o, i) => <li key={i}><Badge>{o.dimension}</Badge> {o.description}</li>)}</ul></div>}
      {(h.alternatives.length > 0 || h.missing_evidence.length > 0) && <div className="mt-2 grid gap-1 text-xs text-muted">
        {h.alternatives.length > 0 && <div>Alternatives: {h.alternatives.join(" · ")}</div>}
        {h.missing_evidence.length > 0 && <div>Would confirm or refute it: {h.missing_evidence.join(" · ")}</div>}</div>}
    </div>
  );
}

function Candidates({ d }: { d: Diagnosis }) {
  const gens = useResource(() => proposalsApi.generations(d.id), [d.id]);
  const surfaces = useResource(() => proposalsApi.surfaces(d.agent_id), [d.agent_id]);
  const options = (surfaces.data?.items ?? []).filter((s) => s.source === d.source && s.latest_version);
  const [surface, setSurface] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const chosen = surface || options[0]?.id || "";
  const modelsOn = modelFeatures(useAuth().me);
  return (
    <Card>
      <CardHeader title="Candidate improvements" subtitle={<>Typed changes to declared settings, proposed by a model <Prov kind="model" /> and screened by AgentTrace <Prov kind="server" /></>}
        right={<div className="flex flex-wrap items-end gap-2">
          <Select label="Surface" value={chosen} onChange={setSurface} className="w-48"
            options={options.length ? options.map((s) => ({ value: s.id, label: `${s.name} v${s.latest_version?.version}` })) : [{ value: "", label: "no surface for this agent" }]} />
          <Button scope="operate" disabled={busy || !chosen || !modelsOn}
            title={!modelsOn ? MODEL_OFF_REASON : !chosen ? "Publish the agent's surface (the settings an experiment may change) first" : undefined}
            onClick={async () => { setBusy(true); setError(null); try { await proposalsApi.generate({ diagnosis_id: d.id, surface_id: chosen }); gens.reload(); } catch (err) { setError(err as ApiError); } finally { setBusy(false); } }}>
            Generate candidates</Button></div>} />
      <div className="px-4 pb-4">
        {error && <ErrorBox error={error} title="No candidates requested" />}
        {gens.error ? <ErrorBox error={gens.error} /> : !gens.data ? <LoadingBlock rows={1} /> : gens.data.items.length === 0 ? <p className="text-sm text-muted">No candidates yet.</p> : (
          <ul className="space-y-2" data-testid="generations">{gens.data.items.map((g) => (
            <li key={g.id} className="flex flex-wrap items-center gap-2 text-sm">
              <Badge tone={g.status === "COMPLETED" ? "ok" : g.status === "FAILED" ? "bad" : "info"}>{g.status}</Badge>
              <Link className="underline" href={`/agent-evaluations/proposals/${g.id}`}>{g.requested} candidates · {g.selection?.selected.length ?? 0} shortlisted</Link>
              <span className="text-xs text-muted">{g.author}{g.judge ? ` · judged by ${g.judge.model}` : ""} · {g.created_at ? ago(g.created_at) : ""}</span></li>))}</ul>)}
      </div>
    </Card>
  );
}
