"use client";

// I5: held-out validation, release proposal and production signals. Kept separate and never merged: the
// improvement-set result (selection-biased; the entry ticket), the held-out decision (rule i5-validate/1), the human
// release review, and production signals (recommendations only). AgentTrace never deploys anything.

import Link from "next/link";
import { useEffect, useState } from "react";
import { Badge, Button, Card, CardHeader, ErrorBox, InfoNote, KV, LoadingBlock, PageHeader, Td, Th } from "@/components/ui";
import { Hash, Prov, VerdictBadge } from "@/components/agentEvals/parts";
import { ApiError } from "@/lib/api";
import { datasetsApi, type Dataset } from "@/lib/datasets";
import { ago } from "@/lib/format";
import { useResource } from "@/lib/hooks";
import {
  decisionTone, releasesApi, RECOMMENDATION_TEXT,
  type ReleaseProposal, type Signals, type SignalSide, type Validation,
} from "@/lib/releases";

const show = (v: unknown) => (v === undefined || v === null ? "(unset)" : typeof v === "string" ? v : JSON.stringify(v));
const pct = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `${(v * 100).toFixed(1)}%`);

function useAct(reload: () => void) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true); setError(null);
    try { await fn(); reload(); } catch (err) { setError(err as ApiError); } finally { setBusy(false); }
  };
  return { busy, error, act };
}

export function DecisionBadge({ v }: { v: Validation }) {
  if (!v.decision) return <Badge tone={v.status === "CANCELLED" ? "neutral" : "info"}>{v.status === "CANCELLED" ? "cancelled (held-out set not used)" : "not decided yet"}</Badge>;
  return <Badge tone={decisionTone(v.decision)} title={v.labels.decision}>held-out {v.decision}</Badge>;
}

// ---- validation ---------------------------------------------------------------------------------------------------

export function ValidationView({ id }: { id: string }) {
  const r = useResource(() => releasesApi.validation(id), [id]);
  const live = r.data && (r.data.status === "PENDING" || r.data.status === "RUNNING");
  useEffect(() => {
    if (!live) return;
    const t = setInterval(r.reload, 5000);
    return () => clearInterval(t);
  }, [live, r.reload]);
  if (r.error) return <ErrorBox error={r.error} onRetry={r.reload} title="Validation not available" />;
  if (!r.data) return <LoadingBlock />;
  return <ValidationBody v={r.data} reload={r.reload} />;
}

function ValidationBody({ v, reload }: { v: Validation; reload: () => void }) {
  const { busy, error, act } = useAct(reload);
  const proposals = useResource(() => releasesApi.proposals(v.id), [v.id, v.status]);
  const [opened, setOpened] = useState<string | null>(null);
  const x = v.experiment;
  const src = v.source_experiment;
  const existing = proposals.data?.items ?? [];
  return (
    <div className="space-y-4" data-testid="validation">
      <PageHeader
        eyebrow={<span className="flex flex-wrap gap-1">
          {src && <><Link className="underline" href={`/agent-evaluations/experiments/${src.id}`}>Improvement experiment</Link> →</>}
          {v.loop_id && <><Link className="underline" href={`/agent-evaluations/loops/${v.loop_id}`}>Loop</Link> →</>}
          <span>Held-out validation {v.id.slice(0, 12)}</span></span>}
        title="Held-out validation"
        description={<span className="inline-flex flex-wrap items-center gap-2"><DecisionBadge v={v} />
          <Badge>status: {v.status.toLowerCase()}</Badge>
          <span className="text-xs text-muted">{v.agent_id} · created by {v.created_by} {v.created_at ? ago(v.created_at) : ""}</span></span>} />
      <InfoNote>The candidate passed the E5 gate on the <b>improvement set</b>. That result is selection-biased and is only the
        entry ticket. This validation runs the same candidate and baseline once on a separate <b>held-out</b> dataset that no
        diagnosis, proposal or loop has seen. A person other than its creator must authorize that run.</InfoNote>
      {error && <ErrorBox error={error} title="Not recorded" />}

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader title="Improvement-set result" subtitle={src?.label} />
          <div className="px-4 pb-4 text-sm">
            {src && <KV items={[
              ["E5 verdict (improvement set)", <span key="g"><VerdictBadge verdict={src.gate_verdict as "PASS" | null} />{src.verdict_id &&
                <Link className="ml-1 text-xs underline" href={`/agent-evaluations/verdicts/${src.verdict_id}`}>details</Link>}</span>],
              ["Measured change", src.measured_outcome ?? "—"],
            ]} />}
          </div>
        </Card>
        <Card>
          <CardHeader title="Held-out dataset" subtitle={v.holdout.rule} />
          <div className="px-4 pb-4 text-sm" data-testid="holdout">
            <KV items={[
              ["Version", <span key="v">v{v.holdout.version} · {v.holdout.cases} cases <Hash value={v.holdout.content_hash} n={10} /></span>],
              ["Consumed", v.holdout.consumed_at ? `yes, ${ago(v.holdout.consumed_at)}: never usable again` : "no (no runner has read it)"],
            ]} />
          </div>
        </Card>
      </div>

      <Card>
        <CardHeader title="Held-out run" subtitle="An I3 experiment: the customer's runner executes baseline and candidate on matched cases and repeats" />
        <div className="space-y-2 px-4 pb-4 text-sm">
          {x && <KV items={[
            ["Experiment", <span key="x"><Link className="underline" href={`/agent-evaluations/experiments/${x.id}`}>{x.id.slice(0, 12)}</Link> · {x.status.toLowerCase()}</span>],
            ["Authorized by", x.approved_by ?? <span key="a" data-testid="awaiting-authorization">awaiting a person other than {x.created_by}</span>],
            ["E5 verdict (held-out)", <VerdictBadge key="hv" verdict={x.gate_verdict as "PASS" | null} />],
          ]} />}
          {(v.status === "PENDING" || v.status === "RUNNING") && <Button scope="operate" size="sm" variant="secondary" disabled={busy}
            onClick={() => act(() => releasesApi.cancelValidation(v.id))}
            title={v.holdout.consumed_at ? "The held-out cases were read: cancelling records an INCONCLUSIVE decision" : "Nothing was read yet: the held-out version stays unused"}>Cancel validation</Button>}
        </div>
      </Card>

      <Card>
        <CardHeader title="Decision" subtitle={<>{v.rule} <Prov kind="server" /></>} right={<DecisionBadge v={v} />} />
        <div className="space-y-2 px-4 pb-4 text-sm" data-testid="decision">
          {!v.decision ? <p className="text-xs text-muted">Decided once, when the held-out run concludes.</p> : <>
            {v.decision_detail && <KV items={[
              ["Mean per-case change (held-out)", `${show(v.decision_detail.mean_delta)} (95% CI ${v.decision_detail.ci ? v.decision_detail.ci.join(" to ") : "—"})`],
              ["Paired cases", show(v.decision_detail.paired_cases)],
              ["Candidate safety-failure cases", show(v.decision_detail.candidate_safety_cases)],
              ["Missing / unverified runs", show(v.decision_detail.evidence_gaps)],
            ]} />}
            {v.decision_reasons && v.decision_reasons.length > 0 ? <ul className="list-disc pl-5 text-xs">{v.decision_reasons.map((r) =>
              <li key={r.code}><Badge tone={r.kind === "fail" ? "bad" : "warn"}>{r.code}</Badge> {r.message}</li>)}</ul>
              : <p className="text-xs">Every requirement held: E5 PASS, zero safety failures, complete evidence, CI lower bound above 0.</p>}
            {v.decision !== "PASS" && <p className="text-xs text-muted">This result is kept permanently. Validating another candidate needs a new held-out version.</p>}
          </>}
        </div>
      </Card>

      {v.decision === "PASS" && <Card data-testid="release-card">
        <CardHeader title="Release proposal" subtitle="A reviewable change; a different person approves it; AgentTrace deploys nothing" />
        <div className="space-y-2 px-4 pb-4 text-sm">
          {existing.map((p) => <div key={p.id}><Link className="underline" href={`/agent-evaluations/releases/${p.id}`}>Release proposal {p.id.slice(0, 12)}</Link> · {p.status.toLowerCase()}</div>)}
          {existing.length === 0 && <Button scope="operate" size="sm" disabled={busy}
            onClick={() => act(async () => { const p = await releasesApi.propose(v.id, `ui-rel-${v.id}`); setOpened(p.id); })}>Open release proposal</Button>}
          {opened && <p className="text-xs">Opened: <Link className="underline" href={`/agent-evaluations/releases/${opened}`}>review it</Link></p>}
        </div>
      </Card>}
    </div>
  );
}

/** On a COMPLETED improvement experiment with an E5 PASS: start a held-out validation, or open the existing ones. */
export function ValidationStart({ experimentId, agentId, source, improvementDatasetId, canStart }: { experimentId: string;
  agentId: string; source: string; improvementDatasetId: string; canStart: boolean }) {
  const list = useResource(() => releasesApi.validations(experimentId), [experimentId]);
  const ds = useResource(() => datasetsApi.list(), []);
  const [dataset, setDataset] = useState("");
  const { busy, error, act } = useAct(list.reload);
  const [roles, setRoles] = useState<Record<string, string | null>>({});
  const mine: Dataset[] = (ds.data?.items ?? []).filter((d) => d.agent_id === agentId && d.source === source && d.id !== improvementDatasetId);
  useEffect(() => {
    let off = false;
    Promise.all(mine.map(async (d) => [d.id, (await releasesApi.datasetRole(d.id)).role] as const))
      .then((pairs) => { if (!off) setRoles(Object.fromEntries(pairs)); }).catch(() => {});
    return () => { off = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ds.data]);
  const holdouts = mine.filter((d) => roles[d.id] === "holdout");
  const items = list.data?.items ?? [];
  return (
    <Card data-testid="validation-start">
      <CardHeader title="Held-out validation" subtitle="Runs this candidate once on a dataset no diagnosis, proposal or loop has seen" />
      <div className="space-y-3 px-4 pb-4 text-sm">
        {items.map((v) => <div key={v.id} className="text-xs"><Link className="underline" href={`/agent-evaluations/validations/${v.id}`}>Validation {v.id.slice(0, 12)}</Link>{" "}
          <DecisionBadge v={v} /> <span className="text-muted">held-out v{v.holdout.version}</span></div>)}
        {canStart ? <>
          <label className="flex flex-wrap items-center gap-2 text-xs">Held-out dataset
            <select aria-label="Held-out dataset" className="rounded border border-line bg-bg px-1 py-0.5" value={dataset}
              onChange={(e) => setDataset(e.target.value)}>
              <option value="">choose…</option>
              {holdouts.map((d) => <option key={d.id} value={d.id}>{d.name} (v{d.latest_version?.version ?? "?"})</option>)}
            </select></label>
          {holdouts.length === 0 && <p className="text-xs text-muted">No dataset of this agent has the holdout role yet.</p>}
          <Button scope="operate" size="sm" disabled={busy || !dataset} onClick={() => act(() => releasesApi.validate({
            source_experiment_id: experimentId, dataset_id: dataset, idempotency_key: `ui-val-${experimentId}-${dataset}` }))}
            title="Creates the held-out run in CREATED state; a different person must authorize it">Create validation</Button>
          <p className="text-xs text-muted">A held-out version is used once. After a FAIL or INCONCLUSIVE result, validating
            again needs a new held-out version.</p>
        </> : <p className="text-xs text-muted">Only a COMPLETED experiment with an E5 PASS on the improvement set can be validated.</p>}
        {error && <ErrorBox error={error} title="Validation not created" />}
      </div>
    </Card>);
}

// ---- release proposal --------------------------------------------------------------------------------------------

export function ReleaseView({ id }: { id: string }) {
  const r = useResource(() => releasesApi.proposal(id), [id]);
  if (r.error) return <ErrorBox error={r.error} onRetry={r.reload} title="Release proposal not available" />;
  if (!r.data) return <LoadingBlock />;
  return <ReleaseBody p={r.data} reload={r.reload} />;
}

function ReleaseBody({ p, reload }: { p: ReleaseProposal; reload: () => void }) {
  const { busy, error, act } = useAct(reload);
  const [deployed, setDeployed] = useState("");
  const pv = p.provenance;
  const tone = p.status === "APPROVED" || p.status === "RELEASED" ? "ok" : p.status === "REJECTED" ? "bad" : p.status === "PROPOSED" ? "warn" : "neutral";
  return (
    <div className="space-y-4" data-testid="release">
      <PageHeader
        eyebrow={<span className="flex flex-wrap gap-1">
          <Link className="underline" href={`/agent-evaluations/diagnoses/${pv.diagnosis_id}`}>Diagnosis</Link> →
          <Link className="underline" href={`/agent-evaluations/proposals/${pv.generation_id}`}>Proposal</Link> →
          <Link className="underline" href={`/agent-evaluations/experiments/${pv.improvement_experiment.id}`}>Experiment</Link> →
          <Link className="underline" href={`/agent-evaluations/validations/${pv.validation.id}`}>Held-out validation</Link> →
          <span>Release {p.id.slice(0, 12)}</span></span>}
        title="Release proposal"
        description={<span className="inline-flex flex-wrap items-center gap-2"><Badge tone={tone}>{p.status.toLowerCase()}</Badge>
          <span className="text-xs text-muted">{p.agent_id} · opened by {p.created_by} {p.created_at ? ago(p.created_at) : ""}</span></span>} />
      <InfoNote tone="warn">AgentTrace never deploys anything. An approved release is applied by you, with your own tooling
        (download the bundle, or <code>agenttrace-runner release-patch</code>), and then recorded here.</InfoNote>
      {error && <ErrorBox error={error} title="Not recorded" />}

      <Card>
        <CardHeader title="Exact change" subtitle={<>baseline <Hash value={p.baseline_hash} n={10} /> → candidate <Hash value={p.candidate_hash} n={10} /></>} />
        <div className="space-y-2 px-4 pb-4" data-testid="release-diff">
          {p.patch.map((e) => <div key={e.path} className="grid gap-2 md:grid-cols-2">
            <div><div className="text-[11px] text-muted">{e.path}: baseline</div><pre className="whitespace-pre-wrap rounded border border-line bg-bg p-2 text-xs">{show(e.before)}</pre></div>
            <div><div className="text-[11px] text-muted">{e.path}: candidate</div><pre className="whitespace-pre-wrap rounded border border-ok/40 bg-bg p-2 text-xs">{show(e.after)}</pre></div>
          </div>)}
          <a className="text-xs underline" href={releasesApi.bundleUrl(p.id)} download data-testid="bundle-link">Download the release bundle</a>
          <span className="ml-2 text-xs text-muted">bundle <Hash value={p.bundle_hash} n={12} /></span>
        </div>
      </Card>

      <Card>
        <CardHeader title="Evidence" subtitle="Each record is immutable" />
        <div className="px-4 pb-4 text-sm">
          <KV items={[
            ["Proposal author", pv.proposal_author],
            ["Improvement set (E5)", <span key="i"><VerdictBadge verdict={pv.improvement_experiment.gate_verdict as "PASS"} /> {pv.improvement_experiment.measured_outcome}</span>],
            ["Held-out decision", <Badge key="h" tone={decisionTone(pv.validation.decision)}>{pv.validation.decision} ({pv.validation.rule})</Badge>],
            ["Held-out verdict", <Link key="hv" className="underline" href={`/agent-evaluations/verdicts/${pv.validation.verdict_id}`}>{pv.validation.verdict_id.slice(0, 12)}</Link>],
          ]} />
        </div>
      </Card>

      <Card>
        <CardHeader title="Review and release" subtitle="Approval by someone other than whoever opened this proposal or created the validation" />
        <div className="space-y-3 px-4 pb-4 text-sm" data-testid="review">
          <KV items={[
            ["Review", p.reviewed_by ? `${p.status === "REJECTED" ? "rejected" : "approved"} by ${p.reviewed_by}` : "awaiting review"],
            ["Released", p.status === "RELEASED" ? `recorded by ${p.closed_by}` : "—"],
          ]} />
          {p.status === "PROPOSED" && <div className="flex gap-2">
            <Button scope="approve" size="sm" disabled={busy} onClick={() => act(() => releasesApi.review(p.id, "approve"))}>Approve release</Button>
            <Button scope="approve" size="sm" variant="secondary" disabled={busy} onClick={() => act(() => releasesApi.review(p.id, "reject"))}>Reject</Button>
          </div>}
          {p.status === "APPROVED" && <div className="space-y-2">
            <label className="block text-xs">After you deployed it, paste the deployed configuration hash to record the release:
              <input aria-label="Deployed configuration hash" className="mt-1 w-full rounded border border-line bg-bg px-2 py-1 font-mono text-xs"
                value={deployed} onChange={(e) => setDeployed(e.target.value.trim())} placeholder="64 hex characters" /></label>
            <div className="flex gap-2">
              <Button scope="operate" size="sm" disabled={busy || !/^[0-9a-f]{64}$/.test(deployed)}
                onClick={() => act(() => releasesApi.released(p.id, deployed))}>Record release</Button>
              <Button scope="operate" size="sm" variant="secondary" disabled={busy} onClick={() => act(() => releasesApi.withdraw(p.id))}>Withdraw</Button>
            </div></div>}
          {p.released_configuration_id && <Link className="text-xs underline" href={`/agent-evaluations/released/${p.released_configuration_id}`}>Production signals</Link>}
        </div>
      </Card>
    </div>
  );
}

// ---- production signals ------------------------------------------------------------------------------------------

export function SignalsView({ id }: { id: string }) {
  const r = useResource(() => releasesApi.signals(id), [id]);
  const { busy, error, act } = useAct(r.reload);
  if (r.error) return <ErrorBox error={r.error} onRetry={r.reload} title="Signals not available" />;
  if (!r.data) return <LoadingBlock />;
  const g: Signals = r.data;
  const rec = g.recommendation;
  return (
    <div className="space-y-4" data-testid="signals">
      <PageHeader title="Production signals" eyebrow={<span>Released configuration {g.released_configuration_id.slice(0, 12)}</span>}
        description={<span className="inline-flex flex-wrap items-center gap-2">
          <Badge tone={rec.action === "consider_rollback" ? "bad" : rec.action === "investigate" ? "warn" : "neutral"} title={rec.message}>{RECOMMENDATION_TEXT[rec.action]}</Badge>
          <span className="text-xs text-muted">{g.rule} · released {ago(g.released_at)}</span></span>} />
      <InfoNote>{g.labels.traces}. {g.labels.recommendation}.</InfoNote>
      {error && <ErrorBox error={error} title="Not recorded" />}
      <Card>
        <CardHeader title="Released vs previous configuration" subtitle={<>released <Hash value={g.config_hash} n={10} /> · previous <Hash value={g.previous_config_hash} n={10} /></>} />
        <table className="mx-4 mb-4 w-[calc(100%-2rem)] text-xs" data-testid="signal-table">
          <thead><tr><Th>Signal</Th><Th>Released</Th><Th>Previous</Th></tr></thead>
          <tbody>{([
            ["Runs (exact / prefix match)", (s: SignalSide) => `${s.runs} (${s.match_basis.exact} / ${s.match_basis.prefix})`],
            ["Error rate", (s: SignalSide) => `${pct(s.error_rate)} (${s.errors})`],
            ["Runs with a high/critical policy FAIL", (s: SignalSide) => `${s.runs_with_high_severity_policy_fail} (${pct(s.safety_rate)})`],
            ["Quality", (s: SignalSide) => s.quality.pass_rate === null ? s.quality.label : `${pct(s.quality.pass_rate)} of ${s.quality.evaluations}`],
            ["Latency median / p90", (s: SignalSide) => `${s.latency_ms.median ?? "—"} / ${s.latency_ms.p90 ?? "—"} ms`],
            ["Incomplete telemetry", (s: SignalSide) => String(s.telemetry_incomplete)],
          ] as [string, (s: SignalSide) => string][]).map(([k, f]) => <tr key={k}><Td>{k}</Td><Td>{f(g.released)}</Td><Td>{f(g.previous)}</Td></tr>)}</tbody>
        </table>
      </Card>
      <Card>
        <CardHeader title="Signals and recommendation" subtitle={rec.message} />
        <div className="space-y-2 px-4 pb-4 text-sm" data-testid="signal-list">
          {g.signals.length === 0 ? <p className="text-xs">No regression signal.</p> : <ul className="space-y-1">{g.signals.map((s) =>
            <li key={s.code}><Badge tone={s.severity === "high" ? "bad" : "warn"}>{s.code}</Badge> {s.message}</li>)}</ul>}
          {g.kind === "release" && <Button scope="approve" size="sm" variant={rec.action === "consider_rollback" ? "primary" : "secondary"} disabled={busy}
            title="Record that you restored the previous configuration (AgentTrace changes nothing)"
            onClick={() => act(() => releasesApi.rollback(g.released_configuration_id))}>Record rollback</Button>}
        </div>
      </Card>
    </div>
  );
}
