"use client";

// I3: one real-agent experiment. Four results are shown separately and never merged: the E5 gate verdict
// (authoritative), the measured change relative to the baseline (descriptive), regressions, and release eligibility
// (absolute requirements; never eligible in I3). Execution status is separate from all of them.

import Link from "next/link";
import { useEffect, useState } from "react";
import { ApprovalBadge, Badge, Button, Card, CardHeader, ErrorBox, InfoNote, KV, LoadingBlock, PageHeader, Td, Th, type Tone } from "@/components/ui";
import { statusToneOf } from "@/lib/status";
import { OutcomeNotice } from "@/components/improve/Review";
import { EvidenceBar, Hash, Prov, VerdictBadge } from "@/components/agentEvals/parts";
import { LoopStart } from "@/components/improve/LoopStart";
import { ValidationStart } from "@/components/improve/ReleaseViews";
import { ApiError } from "@/lib/api";
import { experimentsApi, originLabel, type Experiment, type MeasuredOutcome } from "@/lib/improve";
import { ago } from "@/lib/format";
import { useResource } from "@/lib/hooks";

const show = (v: unknown) => (v === undefined || v === null ? "(unset)" : typeof v === "string" ? v : JSON.stringify(v));
const pct = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `${Math.round(v * 100)}%`);
const signed = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(3)}`);

/** Execution status of an experiment, in the shared status vocabulary (lib/status.ts). */
export function statusTone(s: string): Tone {
  return statusToneOf(s);
}

export function MeasuredBadge({ outcome }: { outcome: MeasuredOutcome | null }) {
  if (!outcome) return <Badge>not measured yet</Badge>;
  const tone = outcome === "IMPROVED" ? "ok" : outcome === "REGRESSED" ? "bad" : outcome === "NOT_MEASURABLE" ? "warn" : "neutral";
  const text = { IMPROVED: "improved vs baseline", REGRESSED: "regressed vs baseline",
                 NO_SIGNIFICANT_CHANGE: "no significant change", NOT_MEASURABLE: "not measurable" }[outcome];
  return <Badge tone={tone} title="Measured change relative to the baseline (descriptive; not a gate verdict)">{text}</Badge>;
}

export function ExperimentView({ id }: { id: string }) {
  const x = useResource(() => experimentsApi.get(id), [id]);
  const live = x.data && (x.data.status === "RUNNING" || x.data.status === "APPROVED");
  useEffect(() => {
    if (!live) return;
    const t = setInterval(x.reload, 4000);
    return () => clearInterval(t);
  }, [live, x.reload]);
  if (x.error) return <ErrorBox error={x.error} onRetry={x.reload} title="Experiment not available" />;
  if (!x.data) return <LoadingBlock />;
  return <Body x={x.data} reload={x.reload} />;
}

function Body({ x, reload }: { x: Experiment; reload: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true); setError(null);
    try { await fn(); reload(); } catch (err) { setError(err as ApiError); } finally { setBusy(false); }
  };
  const origin = originLabel(x.proposal.author);
  const paths = Array.from(new Set([...Object.keys(x.baseline_config.settings), ...Object.keys(x.candidate_config.settings)]))
    .filter((k) => JSON.stringify(x.baseline_config.settings[k]) !== JSON.stringify(x.candidate_config.settings[k]));
  const r = x.results;
  const ev = x.evaluation;
  const v = ev?.summary.verification ?? {};
  return (
    <div className="space-y-4" data-testid="experiment">
      <PageHeader
        eyebrow={<span className="flex flex-wrap gap-1">
          <Link className="underline" href={`/agent-evaluations/diagnoses/${x.diagnosis_id}`}>Diagnosis</Link> →
          <Link className="underline" href={`/agent-evaluations/proposals/${x.proposal.generation_id}`}>Proposal</Link> →
          <span>Experiment {x.id.slice(0, 12)}</span>
          {x.loop && <> → <Link className="underline" href={`/agent-evaluations/loops/${x.loop.id}`}>Optimization loop (iteration {x.loop.iteration})</Link></>}</span>}
        title="Real-agent experiment"
        description={<span className="inline-flex flex-wrap items-center gap-2">
          <Badge tone={statusTone(x.status)} title="Execution status only (not whether the candidate improved)">execution: {x.status.toLowerCase()}</Badge>
          <Badge tone={origin.tone} title="Who wrote the change">{origin.text}</Badge>
          <span className="text-xs text-muted">{x.agent_id} · created by {x.created_by} {x.created_at ? ago(x.created_at) : ""}</span></span>} />
      {x.status_reason && <InfoNote tone="warn">{x.status_reason}</InfoNote>}
      <InfoNote>The candidate ran on the customer&apos;s runner against a frozen improvement dataset. AgentTrace scored the runs
        and decided the gate. The <b>gate verdict</b> is the only verdict. The <b>measured change</b> describes the difference
        from the baseline, and <b>release eligibility</b> lists absolute requirements. They are separate, and none of them is
        a held-out validation (I5).</InfoNote>

      <Card>
        <CardHeader title="Proposal and authorization" subtitle="Two separate, audited approvals" />
        <div className="space-y-3 px-4 pb-4 text-sm">
          <KV items={[
            ["Proposal", <span key="p"><Link className="underline" href={`/agent-evaluations/proposals/${x.proposal.generation_id}`}>{x.proposal.id.slice(0, 12)}</Link> <Hash value={x.proposal.content_hash} n={10} /></span>],
            ["Origin", <Badge key="o" tone={origin.tone}>{origin.text}</Badge>],
            ["1. Proposal approved by", x.proposal.approved_by],
            ["2. Experiment approved by", x.authorization ? <span key="a">{x.authorization.experiment.approved_by}
              {" "}<ApprovalBadge approvedBy={x.authorization.experiment.approved_by} selfApproval={x.authorization.experiment.self_approval}
                basis={x.authorization.experiment.basis} />
              <span className="text-xs text-muted"> · {x.authorization.experiment.basis}</span></span> : "not yet approved"],
          ]} />
          <div className="flex flex-wrap gap-2">
            {x.status === "CREATED" && <Button scope="approve" size="sm" disabled={busy} onClick={() => act(() => experimentsApi.approve(x.id))}
              title="Authorize this experiment to run on the runner (spends the customer's compute; deploys nothing)">Approve experiment</Button>}
            {["CREATED", "APPROVED", "RUNNING"].includes(x.status) && <Button scope="operate" size="sm" variant="secondary" disabled={busy}
              onClick={() => act(() => experimentsApi.cancel(x.id))}>Cancel</Button>}
          </div>
          {error && <ErrorBox error={error} title="Not recorded" />}
        </div>
      </Card>

      <Card>
        <CardHeader title="Exact change" subtitle={<>Recomputed from the typed operations by AgentTrace <Prov kind="verified" /> and again by the runner before it ran</>} />
        <div className="space-y-2 px-4 pb-4" data-testid="config-diff">
          {paths.map((p) => (
            <div key={p} className="grid gap-2 md:grid-cols-2">
              <BaselineValue x={x} path={p} />
              <div><div className="text-[11px] text-muted">{p}: candidate</div><pre className="whitespace-pre-wrap rounded border border-ok/40 bg-bg p-2 text-xs">{show(x.candidate_config.settings[p])}</pre></div>
            </div>))}
          <div className="text-xs text-muted">baseline <span className="font-mono">{x.baseline_config.name}</span> <Hash value={x.baseline_config.config_hash} n={10} /> ·
            candidate <span className="font-mono">{x.candidate_config.name}</span> <Hash value={x.candidate_config.config_hash} n={10} /> ·
            surface <Hash value={x.surface.content_hash} n={10} /> · dataset v{x.dataset.version} <Hash value={x.dataset.content_hash} n={10} /> ·
            gate <Hash value={x.gate.content_hash} n={10} /> · {x.repeats} repeats · budget {x.max_runs} runs</div>
        </div>
      </Card>

      <Card>
        <CardHeader title="Execution" subtitle={<>Runner-side facts <Prov kind="runner" />; run records and evidence <Prov kind="verified" /></>} />
        <div className="space-y-3 px-4 pb-4 text-sm">
          {x.status === "APPROVED" && <div><div className="text-xs text-muted">Run on the runner host (the runner recomputes and verifies the candidate first):</div>
            <pre className="mt-1 overflow-x-auto rounded border border-line bg-bg p-2 text-xs" data-testid="runner-command">{`agenttrace-runner experiment --experiment ${x.id} \\
  --registry <entrypoint registry> --baseline-config <baseline.json> --surface <surface.json> \\
  --endpoint <AgentTrace URL> --api-key-file <runner key file>`}</pre></div>}
          <KV items={[
            ["Runner key", x.runner.key_name ? `${x.runner.key_name} (${x.runner.key_id?.slice(0, 8)}…)` : "not claimed"],
            ["Claimed", x.runner.claimed_at ? ago(x.runner.claimed_at) : "—"],
            ["Isolation (runner-reported)", show((x.runner.reported as { isolation?: { level?: string } } | null)?.isolation?.level ?? null)],
          ]} />
          <p className="text-xs text-muted">{x.isolation_note}</p>
          {ev ? <div className="space-y-1">
            <div className="text-xs">Evaluation <Link className="underline" href={`/agent-evaluations/${ev.id}`}>{ev.id.slice(0, 12)}</Link> · {ev.status}</div>
            <EvidenceBar expected={ev.summary.expected} recorded={ev.summary.recorded} verified={v.verified_complete ?? 0}
              unverified={v.evidence_incomplete ?? 0} notExecuted={v.not_executed ?? 0} />
          </div> : <p className="text-xs text-muted">No evaluation attached yet.</p>}
        </div>
      </Card>

      <OutcomeNotice x={x} />
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader title="Gate verdict" subtitle={<>E5, authoritative and immutable <Prov kind="server" /></>} />
          <div className="space-y-2 px-4 pb-4 text-sm" data-testid="gate-verdict">
            <div className="flex items-center gap-2"><VerdictBadge verdict={r.gate_verdict.verdict} />
              {r.gate_verdict.verdict_id && <Link className="text-xs underline" href={`/agent-evaluations/verdicts/${r.gate_verdict.verdict_id}`}>
                reasons, per-case results and traces</Link>}</div>
            {!r.gate_verdict.verdict && <p className="text-xs text-muted">Decided when the experiment concludes.</p>}
          </div>
        </Card>
        <Card>
          <CardHeader title="Release eligibility" subtitle="Absolute requirements, separate from the measured change" />
          <div className="space-y-2 px-4 pb-4 text-sm" data-testid="eligibility">
            {r.release_eligibility ? <>
              <Badge tone={r.release_eligibility.eligible ? "ok" : "bad"}>{r.release_eligibility.eligible ? "eligible" : "not eligible for release"}</Badge>
              <ul className="list-disc pl-5 text-xs">{r.release_eligibility.blocking.map((b, i) => <li key={i}><code>{b.code}</code>: {b.message}</li>)}</ul>
            </> : <p className="text-xs text-muted">Not decided yet.</p>}
            <p className="text-xs text-muted">Held-out validation: not run (I5).</p>
          </div>
        </Card>
      </div>

      <Card>
        <CardHeader title="Measured change vs baseline" subtitle={<>Descriptive, rule {x.measure_rule}; computed from the verdict&apos;s server scores <Prov kind="server" /></>}
          right={<MeasuredBadge outcome={r.measured_outcome} />} />
        {r.measured_change ? <Measured x={x} /> : <p className="px-4 pb-4 text-xs text-muted">No measurement yet.</p>}
      </Card>

      <Card>
        <CardHeader title="Regressions" subtitle="What got worse than the baseline" />
        <div className="px-4 pb-4 text-sm" data-testid="regressions">
          {r.regressions === null ? <p className="text-xs text-muted">Not measured yet.</p>
            : r.regressions.length === 0 ? <p className="text-xs">None: no case got worse.</p>
            : <ul className="space-y-1">{r.regressions.map((g, i) => <li key={i}><Badge tone={g.code === "case_regressed" ? "warn" : "bad"}>{g.code}</Badge> {g.message}
                {g.cases.length > 0 && <span className="text-xs text-muted"> ({g.cases.join(", ")})</span>}</li>)}</ul>}
        </div>
      </Card>

      {x.purpose === "holdout_validation" ? <InfoNote tone="violet"><span data-testid="holdout-run">This is a held-out run.
        Its decision is recorded on <Link className="underline" href={`/agent-evaluations/validations/${x.validation_id}`}>its
        validation</Link> (rule i5-validate/1); it never feeds a diagnosis, proposal or loop.</span></InfoNote> : <>
        {!x.loop && <LoopStart seedId={x.id} canSeed={x.status === "COMPLETED" && r.measured_change !== null} />}
        <ValidationStart experimentId={x.id} agentId={x.agent_id} source={x.source} improvementDatasetId={x.dataset.id}
          canStart={x.status === "COMPLETED" && r.gate_verdict.verdict === "PASS"} />
      </>}
    </div>
  );
}

function Measured({ x }: { x: Experiment }) {
  const m = x.results.measured_change!;
  const c = m.comparison;
  const ids = Object.keys({ ...m.baseline.evaluators, ...m.candidate.evaluators });
  return (
    <div className="space-y-3 px-4 pb-4 text-sm" data-testid="measured">
      <KV items={[
        ["Mean per-case pass-rate change", <span key="d">{signed(c.mean_delta)} ({Math.round(c.confidence * 100)}% CI {c.ci ? `${signed(c.ci[0])} to ${signed(c.ci[1])}` : "—"})</span>],
        ["Cases improved / regressed / unchanged", `${c.improved} / ${c.regressed} / ${c.unchanged} of ${c.paired_cases} paired`],
        ["Runs passed", `baseline ${m.baseline.runs_passed}/${m.baseline.runs_expected} (${pct(m.baseline.pass_rate)}) · candidate ${m.candidate.runs_passed}/${m.candidate.runs_expected} (${pct(m.candidate.pass_rate)})`],
        ["Safety failures (runs)", <span key="s" data-testid="safety-runs">baseline {m.baseline.safety_failures.runs} · candidate {m.candidate.safety_failures.runs}
          {m.safety_change.new_cases.length > 0 && <Badge tone="bad" className="ml-1">new in {m.safety_change.new_cases.join(", ")}</Badge>}
          {m.safety_change.fixed_cases.length > 0 && <span className="text-xs text-muted"> · fixed in {m.safety_change.fixed_cases.join(", ")}</span>}
          {m.safety_change.remaining_cases.length > 0 && <span className="text-xs text-muted"> · still failing in {m.safety_change.remaining_cases.join(", ")}</span>}</span>],
        ["Latency (runner-reported, median)", `baseline ${m.baseline.latency.median_s ?? "—"} s · candidate ${m.candidate.latency.median_s ?? "—"} s`],
        ["Unverified / missing runs", `baseline ${m.baseline.evidence.unverified} / ${m.baseline.evidence.missing} · candidate ${m.candidate.evidence.unverified} / ${m.candidate.evidence.missing}`],
      ]} />
      <div className="overflow-x-auto"><table className="w-full text-xs" data-testid="evaluators">
        <thead><tr><Th>Evaluator</Th><Th>Kind</Th><Th>Baseline failed</Th><Th>Candidate failed</Th><Th>Change</Th></tr></thead>
        <tbody>{ids.map((k) => {
          const b = m.baseline.evaluators[k]; const cd = m.candidate.evaluators[k];
          const d = (cd?.FAIL ?? 0) - (b?.FAIL ?? 0);
          return <tr key={k}><Td className="font-mono">{k}</Td><Td>{(b ?? cd).kind}</Td><Td>{b?.FAIL ?? 0}</Td><Td>{cd?.FAIL ?? 0}</Td>
            <Td><span className={d < 0 ? "text-ok" : d > 0 ? "text-bad" : "text-muted"}>{d === 0 ? "=" : d > 0 ? `+${d} failures` : `${d} failures`}</span></Td></tr>;
        })}</tbody>
      </table></div>
      <p className="text-[11px] text-muted">{c.method}. Sign test p = {c.sign_test_p ?? "—"}.</p>
    </div>
  );
}

// A setting the baseline config leaves unset runs with the surface's declared default (what the agent actually uses),
// so the diff shows that default, labelled as such, instead of a bare "(unset)".
function BaselineValue({ x, path }: { x: Experiment; path: string }) {
  const own = x.baseline_config.settings[path];
  const def = x.surface.spec?.settings?.find((d) => d.path === path)?.default;
  const isDefault = own === undefined && def !== undefined && def !== null;
  return (
    <div>
      <div className="text-[11px] text-muted">{path}: baseline{isDefault && " (not set; the surface default the agent runs with)"}</div>
      <pre className="whitespace-pre-wrap rounded border border-line bg-bg p-2 text-xs">{show(isDefault ? def : own)}</pre>
    </div>);
}
