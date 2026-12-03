"use client";

// E7: one evaluation. Execution accounting, server verification, server scores and verdicts are shown separately,
// each with its provenance; runner- and agent-reported values are labelled as such.

import Link from "next/link";
import { useMemo, useState } from "react";
import { Badge, Button, Card, CardHeader, Empty, ErrorBox, InfoNote, LoadingBlock, PageHeader, Select, Td, Th } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { agentEvalsApi, type Evaluation } from "@/lib/agentEvals";
import { improveApi } from "@/lib/improve";
import { ago } from "@/lib/format";
import { useResource } from "@/lib/hooks";
import { MODEL_OFF_REASON, modelFeatures, useAuth } from "@/lib/auth";
import { EvalStatusBadge, EvidenceBadge, EvidenceBar, Hash, Prov, ProvenanceCard, VerdictBadge } from "@/components/agentEvals/parts";
import { ExperimentsPanel, FailureExplorer, InterventionsPanel, QualityPanel } from "@/components/agentEvals/Analysis";
import { roleOf } from "@/lib/evaluations";

export function EvaluationDetail({ id }: { id: string }) {
  const ev = useResource(() => agentEvalsApi.get(id), [id]);
  if (ev.error) return <ErrorBox error={ev.error} onRetry={ev.reload} title="Evaluation not available" />;
  if (!ev.data) return <LoadingBlock />;
  const e = ev.data;
  return (
    <div className="space-y-4">
      <PageHeader eyebrow={<Link href="/agent-evaluations" className="underline">Agent evaluations</Link>}
        title={`Evaluation ${e.id.slice(0, 12)}`}
        description={<span className="inline-flex flex-wrap items-center gap-2"><EvalStatusBadge status={e.status} />
          {e.status_reason && <span className="text-sm text-muted">{e.status_reason}</span>}
          {e.runner_reported_status && <span className="text-xs text-muted">runner said: {e.runner_reported_status} <Prov kind="runner" /></span>}
          <Badge tone={roleOf(e).heldout ? "violet" : "neutral"} title="The dataset's role in the improvement engine">{roleOf(e).label} dataset · v{e.dataset.version}</Badge>
          <span className="text-xs text-muted">{e.agent_id} · {e.source}</span></span>}
        right={e.configs.length >= 2 ? <Link data-testid="compare-link" className="inline-flex h-9 items-center rounded-lg border border-line-2 bg-panel-2 px-3.5 text-sm hover:bg-line"
          href={`/agent-evaluations/compare?baseline=${e.id}:${e.configs[0].name}&candidate=${e.id}:${e.configs[1].name}`}>Compare configurations</Link> : undefined} />
      <div className="grid gap-4 lg:grid-cols-2">
        <Card><CardHeader title="Provenance" subtitle="What was run, by whom, from where" /><div className="px-4 pb-4"><ProvenanceCard ev={e} /></div></Card>
        <Execution ev={e} />
      </div>
      <Scorings ev={e} />
      <QualityPanel ev={e} />
      <InterventionsPanel ev={e} />
      <FailureExplorer ev={e} />
      <Verdicts ev={e} />
      <ExperimentsPanel ev={e} />
      <Diagnoses ev={e} />
      <Runs ev={e} />
    </div>
  );
}

function Execution({ ev }: { ev: Evaluation }) {
  const ver = ev.summary.verification;
  return (
    <Card>
      <CardHeader title="Execution and evidence" subtitle={<>Execution: does every expected run have a record? Evidence: did AgentTrace verify its trace? <Prov kind="verified" /></>} />
      <div className="space-y-4 px-4 pb-4">
        <EvidenceBar expected={ev.expected_runs} recorded={ev.summary.recorded} verified={ver.verified_complete ?? 0}
          unverified={ver.evidence_incomplete ?? 0} notExecuted={ver.not_executed ?? 0} />
        <div className="overflow-x-auto"><table className="w-full text-sm" data-testid="per-config">
          <thead><tr><Th>Config</Th><Th>Recorded</Th><Th>Verified</Th><Th>Unverified</Th><Th>Not executed</Th><Th>Missing</Th></tr></thead>
          <tbody>{Object.entries(ev.summary.per_config).map(([name, p]) => (
            <tr key={name} className="border-t border-line"><Td className="font-mono text-xs">{name}</Td>
              <Td>{p.recorded}/{p.expected}</Td><Td>{p.verification.verified_complete ?? 0}</Td>
              <Td>{p.verification.evidence_incomplete ?? 0}</Td><Td>{p.verification.not_executed ?? 0}</Td><Td>{p.missing}</Td></tr>))}</tbody>
        </table></div>
        {ev.summary.evidence && <p className="text-xs text-muted">Scorable (verified) runs: <b>{ev.summary.evidence.scorable_runs}</b> of {ev.expected_runs}. Only these can PASS or FAIL in a scoring.</p>}
      </div>
    </Card>
  );
}

function Scorings({ ev }: { ev: Evaluation }) {
  const scorings = useResource(() => agentEvalsApi.scorings(ev.id), [ev.id]);
  const suites = useResource(() => agentEvalsApi.suites(ev.agent_id), [ev.agent_id]);
  const options = (suites.data?.items ?? []).filter((s) => s.source === ev.source && s.latest_version);
  const [suite, setSuite] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const chosen = suite || options[0]?.id || "";
  return (
    <Card>
      <CardHeader title="Server scores" subtitle={<>Computed by AgentTrace with a versioned suite <Prov kind="server" />, from the agent&apos;s output and telemetry <Prov kind="agent" /> and the server&apos;s verification <Prov kind="verified" /></>}
        right={<div className="flex items-end gap-2">
          <Select label="Suite" value={chosen} onChange={setSuite} className="w-48"
            options={options.length ? options.map((s) => ({ value: s.id, label: `${s.name} v${s.latest_version?.version}` })) : [{ value: "", label: "no suite for this agent" }]} />
          <Button scope="operate" disabled={busy || !chosen || ev.status === "running"}
            title={ev.status === "running" ? "Scores are computed once the evaluation is finalized" : undefined}
            onClick={async () => { setBusy(true); setError(null); try { await agentEvalsApi.score(ev.id, chosen); scorings.reload(); } catch (err) { setError(err as ApiError); } finally { setBusy(false); } }}>
            Score</Button></div>} />
      <div className="px-4 pb-4">
        {error && <ErrorBox error={error} title="Not scored" />}
        {scorings.error ? <ErrorBox error={scorings.error} /> : !scorings.data ? <LoadingBlock rows={1} /> : scorings.data.items.length === 0 ? <p className="text-sm text-muted">Not scored yet.</p> : (
          <div className="overflow-x-auto"><table className="w-full text-sm" data-testid="scorings">
            <thead><tr><Th>Suite</Th><Th>Config</Th><Th>Pass</Th><Th>Fail</Th><Th>Not scorable</Th><Th>Safety failures</Th><Th>Runner said “passed”</Th></tr></thead>
            <tbody>{scorings.data.items.flatMap((s) => Object.entries(s.summary.per_config).map(([cfg, p]) => (
              <tr key={s.id + cfg} className="border-t border-line">
                <Td className="text-xs">v{s.suite.version} <Hash value={s.suite.content_hash} n={8} /></Td><Td className="font-mono text-xs">{cfg}</Td>
                <Td className="text-ok">{p.outcomes.PASS}</Td><Td className="text-bad">{p.outcomes.FAIL}</Td><Td className="text-warn">{p.outcomes.NOT_SCORABLE}</Td>
                <Td>{p.safety_failures}{p.unverified_safety_failures ? <span className="text-xs text-warn"> (+{p.unverified_safety_failures} unverified)</span> : null}</Td>
                <Td className="text-xs text-muted">{p.runner_reported_passed} <Prov kind="runner" /></Td></tr>)))}</tbody>
          </table></div>)}
      </div>
    </Card>
  );
}

function Verdicts({ ev }: { ev: Evaluation }) {
  const verdicts = useResource(() => agentEvalsApi.verdicts({ evaluation_id: ev.id }), [ev.id]);
  const gates = useResource(() => agentEvalsApi.gates(ev.agent_id), [ev.agent_id]);
  const gateOptions = (gates.data?.items ?? []).filter((g) => g.source === ev.source && g.latest_version);
  const names = ev.configs.map((c) => c.name);
  const [gate, setGate] = useState("");
  const [base, setBase] = useState(names[0] ?? "");
  const [cand, setCand] = useState(names[1] ?? names[0] ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const chosen = gate || gateOptions[0]?.id || "";
  return (
    <Card>
      <CardHeader title="Gate verdicts" subtitle={<>PASS, FAIL or INCONCLUSIVE, decided once under a versioned gate <Prov kind="server" /></>}
        right={names.length >= 2 && <div className="flex flex-wrap items-end gap-2">
          <Select label="Gate" value={chosen} onChange={setGate} className="w-44"
            options={gateOptions.length ? gateOptions.map((g) => ({ value: g.id, label: `${g.name} v${g.latest_version?.version}` })) : [{ value: "", label: "no gate for this agent" }]} />
          <Select label="Baseline" value={base} onChange={setBase} className="w-36" options={names.map((n) => ({ value: n, label: n }))} />
          <Select label="Candidate" value={cand} onChange={setCand} className="w-36" options={names.map((n) => ({ value: n, label: n }))} />
          <Button scope="operate" disabled={busy || !chosen || base === cand || ev.status === "running"}
            onClick={async () => { setBusy(true); setError(null); try { await agentEvalsApi.decide({ gate_id: chosen, baseline: { evaluation_id: ev.id, config: base }, candidate: { evaluation_id: ev.id, config: cand } }); verdicts.reload(); } catch (err) { setError(err as ApiError); } finally { setBusy(false); } }}>
            Request verdict</Button></div>} />
      <div className="px-4 pb-4">
        {error && <ErrorBox error={error} title="No verdict recorded" />}
        {Array.isArray(error?.details) && <ul className="mt-1 list-disc pl-5 text-xs text-bad">{(error.details as string[]).map((d, i) => <li key={i}>{d}</li>)}</ul>}
        {verdicts.error ? <ErrorBox error={verdicts.error} /> : !verdicts.data ? <LoadingBlock rows={1} /> : verdicts.data.items.length === 0 ? <p className="text-sm text-muted">No verdict yet.</p> : (
          <ul className="space-y-2" data-testid="evaluation-verdicts">{verdicts.data.items.map((v) => (
            <li key={v.id} className="flex flex-wrap items-center gap-2 text-sm">
              <VerdictBadge verdict={v.verdict} />
              <Link className="underline" href={`/agent-evaluations/verdicts/${v.id}`}>{v.baseline.config} → {v.candidate.config}</Link>
              <span className="text-xs text-muted">gate v{v.gate.version} · {ago(v.created_at)}</span></li>))}</ul>)}
      </div>
    </Card>
  );
}

function Diagnoses({ ev }: { ev: Evaluation }) {
  const list = useResource(() => improveApi.diagnoses(ev.id), [ev.id]);
  const scorings = useResource(() => agentEvalsApi.scorings(ev.id), [ev.id]);
  const names = ev.configs.map((c) => c.name);
  const [cfg, setCfg] = useState(names[0] ?? "");
  const [scoring, setScoring] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const chosen = scoring || scorings.data?.items[0]?.id || "";
  const modelsOn = modelFeatures(useAuth().me);
  return (
    <Card>
      <CardHeader title="AI diagnosis" subtitle={<>Facts from the scoring <Prov kind="server" />, explained by a diagnosis model <Prov kind="model" />. Holdout datasets are never diagnosed.</>}
        right={<div className="flex flex-wrap items-end gap-2">
          <Select label="Scoring" value={chosen} onChange={setScoring} className="w-40"
            options={(scorings.data?.items ?? []).length ? (scorings.data?.items ?? []).map((s) => ({ value: s.id, label: `suite v${s.suite.version} · ${s.id.slice(0, 8)}` })) : [{ value: "", label: "score first" }]} />
          <Select label="Config" value={cfg} onChange={setCfg} className="w-36" options={names.map((n) => ({ value: n, label: n }))} />
          <Button scope="operate" disabled={busy || !chosen || ev.status === "running" || !modelsOn}
            title={!modelsOn ? MODEL_OFF_REASON : !chosen ? "A diagnosis explains a scoring: score the evaluation first" : undefined}
            onClick={async () => { setBusy(true); setError(null); try { await improveApi.diagnose({ evaluation_id: ev.id, scoring_id: chosen, config_name: cfg }); list.reload(); } catch (err) { setError(err as ApiError); } finally { setBusy(false); } }}>
            Diagnose failures</Button></div>} />
      <div className="px-4 pb-4">
        {error && <ErrorBox error={error} title="No diagnosis requested" />}
        {list.error ? <ErrorBox error={list.error} /> : !list.data ? <LoadingBlock rows={1} /> : list.data.items.length === 0 ? <p className="text-sm text-muted">No diagnosis yet.</p> : (
          <ul className="space-y-2" data-testid="evaluation-diagnoses">{list.data.items.map((d) => (
            <li key={d.id} className="flex flex-wrap items-center gap-2 text-sm">
              <Badge tone={d.status === "COMPLETED" ? "ok" : d.status === "FAILED" ? "bad" : "info"}>{d.status}</Badge>
              <Link className="underline" href={`/agent-evaluations/diagnoses/${d.id}`}>{d.config_name}: {d.counts.facts} facts, {d.counts.hypotheses} hypotheses</Link>
              <span className="text-xs text-muted">{d.model} · {d.created_at ? ago(d.created_at) : ""}</span></li>))}</ul>)}
      </div>
    </Card>
  );
}

function Runs({ ev }: { ev: Evaluation }) {
  const runs = useResource(() => agentEvalsApi.runs(ev.id), [ev.id]);
  const [cfg, setCfg] = useState("");
  const rows = useMemo(() => (runs.data?.items ?? []).filter((r) => !cfg || r.config_name === cfg), [runs.data, cfg]);
  return (
    <Card>
      <CardHeader title="Runs" subtitle="One record per configuration, case and repeat"
        right={<Select label="Config" value={cfg} onChange={setCfg} className="w-40" options={[{ value: "", label: "All" }, ...ev.configs.map((c) => ({ value: c.name, label: c.name }))]} />} />
      {runs.error ? <div className="p-4"><ErrorBox error={runs.error} /></div> : !runs.data ? <LoadingBlock /> : rows.length === 0 ? <Empty title="No runs recorded" /> : (
        <div className="overflow-x-auto"><table className="w-full" data-testid="runs-table">
          <thead><tr><Th>Config</Th><Th>Case</Th><Th>Repeat</Th><Th>Runner status</Th><Th>Evidence</Th><Th>Trace <Prov kind="agent" /></Th><Th>Runner said “passed”</Th></tr></thead>
          <tbody>{rows.map((r) => (
            <tr key={`${r.config_name}/${r.case_id}/${r.repeat_index}`} className="border-t border-line">
              <Td className="font-mono text-xs">{r.config_name}</Td><Td className="font-mono text-xs">{r.case_id}</Td><Td>{r.repeat_index}</Td>
              <Td className="text-xs">{r.runner_status} <Prov kind="runner" /></Td>
              <Td><EvidenceBadge cls={r.verification} title={r.verification_reasons.join("; ") || "terminal trace with complete telemetry"} />
                {r.verification_reasons.length > 0 && <div className="text-[11px] text-muted">{r.verification_reasons.join("; ")}</div>}</Td>
              <Td>{r.trace_id ? <Link className="font-mono text-xs underline" href={`/runs/${r.trace_id}`}>{r.trace_id.slice(0, 10)}</Link> : <Badge tone="warn">no trace</Badge>}</Td>
              <Td className="text-xs text-muted">{String(r.reported.passed ?? "—")}</Td></tr>))}</tbody>
        </table></div>)}
      <div className="px-4 pb-4"><InfoNote>“Runner status” and “passed” are what the runner reported. Evidence and trace ownership were verified by AgentTrace; outputs and telemetry content are agent-reported.</InfoNote></div>
    </Card>
  );
}
