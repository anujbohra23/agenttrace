"use client";

// W2: baseline-versus-candidate comparison workspace. The sides, the gate and the result are all in the URL, so a
// comparison can be shared. The result is the server's preview (GET /api/v3/comparisons/preview): decided by the gate's
// rules from stored scorings, never recorded. The gate decision is the headline; effect estimates come after it and a
// positive mean never overrides a failing or inconclusive gate. Release eligibility is a separate, explicit field.

import Link from "next/link";
import { useMemo, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { AlertTriangle, ArrowRight, Scale, ShieldAlert } from "lucide-react";
import { ApiError } from "@/lib/api";
import { agentEvalsApi, type ComparisonPreview, type Evaluation } from "@/lib/agentEvals";
import { compatibility, gatePresentation, pairRows, signedRate } from "@/lib/evaluations";
import { useResource } from "@/lib/hooks";
import { Badge, Card, CardHeader, Empty, ErrorBox, InfoNote, KV, LoadingBlock, PageHeader, Select, Td, Th } from "@/components/ui";
import { Hash, Prov, ReasonList, VerdictBadge } from "@/components/agentEvals/parts";
import { MeasuredBadge } from "@/components/improve/ExperimentView";
import { rate } from "@/components/agentEvals/EvaluationList";
import { cn } from "@/lib/cn";

const SIDE = /^([0-9a-f]{32}):([a-z0-9][a-z0-9_-]{0,63})$/;
const ID = /^[0-9a-f]{32}$/;

function parseSide(v: string | null): { id: string; config: string } | null {
  const m = v ? SIDE.exec(v) : null;
  return m ? { id: m[1], config: m[2] } : null;
}

function SidePicker({ label, value, evaluations, onChange }: {
  label: string; value: { id: string; config: string } | null; evaluations: Evaluation[];
  onChange: (v: { id: string; config: string } | null) => void;
}) {
  const ev = evaluations.find((x) => x.id === value?.id);
  return (
    <fieldset className="grid gap-2 sm:grid-cols-2">
      <legend className="mb-1 text-xs font-medium uppercase tracking-wide text-faint">{label}</legend>
      <Select label="Evaluation" value={value?.id ?? ""} onChange={(id) => {
        const next = evaluations.find((x) => x.id === id);
        onChange(next ? { id, config: next.configs[0]?.name ?? "" } : null);
      }} options={[{ value: "", label: "Choose an evaluation" }, ...evaluations.map((x) => ({
        value: x.id, label: `${x.id.slice(0, 8)} · ${x.agent_id} · dataset v${x.dataset.version}${x.dataset_role === "holdout" ? " · held-out" : ""}` }))]} />
      <Select label="Configuration" value={value?.config ?? ""} onChange={(config) => value && onChange({ ...value, config })}
        options={ev ? ev.configs.map((c) => ({ value: c.name, label: c.name })) : [{ value: "", label: "—" }]} />
    </fieldset>
  );
}

export function ComparisonWorkspace() {
  const sp = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const base = parseSide(sp.get("baseline"));
  const cand = parseSide(sp.get("candidate"));
  const gateId = ID.test(sp.get("gate") ?? "") ? sp.get("gate")! : "";
  const gateVersion = /^[1-9][0-9]{0,8}$/.test(sp.get("gate_version") ?? "") ? sp.get("gate_version")! : "";
  const setMany = (patch: Record<string, string>) => {
    const p = new URLSearchParams(sp.toString());
    for (const [k, v] of Object.entries(patch)) { if (v) p.set(k, v); else p.delete(k); }
    router.replace(`${pathname}?${p.toString()}`, { scroll: false });
  };
  const set = (k: string, v: string) => setMany({ [k]: v });
  const list = useResource(() => agentEvalsApi.list({ limit: "200" }), []);
  const evaluations = list.data?.items ?? [];
  const bEv = useResource(base ? () => agentEvalsApi.get(base.id) : null, [base?.id]);
  const cEv = useResource(cand ? () => agentEvalsApi.get(cand.id) : null, [cand?.id]);
  const agentId = bEv.data?.agent_id;
  const gates = useResource(agentId ? () => agentEvalsApi.gates(agentId) : null, [agentId]);
  const gateOptions = (gates.data?.items ?? []).filter((g) => g.source === bEv.data?.source && g.latest_version);
  const gate = gateOptions.find((g) => g.id === gateId) ?? null;
  const compat = bEv.data && cEv.data && base && cand ? compatibility(bEv.data, base.config, cEv.data, cand.config, gate) : null;
  const ready = !!(compat?.comparable && gate && base && cand);
  const result = useResource(ready ? () => agentEvalsApi.preview({ gate_id: gateId, gate_version: gateVersion || undefined,
    baseline: `${base!.id}:${base!.config}`, candidate: `${cand!.id}:${cand!.config}` }) : null,
    [ready, gateId, gateVersion, base?.id, base?.config, cand?.id, cand?.config]);

  return (
    <div className="space-y-4">
      <PageHeader title="Compare configurations"
        description="Baseline versus candidate under a versioned gate. The result is a preview computed by AgentTrace from stored scorings with the same rules as a recorded verdict; nothing is scored or recorded here." />
      {list.error && <ErrorBox error={list.error} onRetry={list.reload} title="Could not load evaluations" />}
      <Card className="p-4">
        <div className="grid gap-4 lg:grid-cols-[1fr_auto_1fr]">
          <SidePicker label="Baseline" value={base} evaluations={evaluations} onChange={(v) => set("baseline", v ? `${v.id}:${v.config}` : "")} />
          <ArrowRight className="hidden h-5 w-5 self-center text-faint lg:block" aria-hidden />
          <SidePicker label="Candidate" value={cand} evaluations={evaluations} onChange={(v) => set("candidate", v ? `${v.id}:${v.config}` : "")} />
        </div>
        <div className="mt-3 max-w-sm">
          <Select label="Gate" value={gateId} onChange={(v) => setMany({ gate: v, gate_version: "" })}
            options={[{ value: "", label: base ? (gateOptions.length ? "Choose a gate" : "no gate for this agent") : "Choose the baseline first" },
              ...gateOptions.map((g) => ({ value: g.id, label: `${g.name} (latest v${g.latest_version?.version})` }))]} />
          {gateVersion && <p className="mt-1 text-xs text-muted" data-testid="pinned-gate-version">Pinned to gate version {gateVersion} (from the recorded verdict).{" "}
            <button type="button" className="text-accent hover:underline" onClick={() => set("gate_version", "")}>Use the latest</button></p>}
        </div>
        {compat && (
          <div className="mt-3 space-y-1 text-xs" data-testid="compatibility">
            {compat.issues.map((i) => <p key={i} className="flex items-start gap-1.5 text-bad"><AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" aria-hidden />Not comparable: {i}</p>)}
            {compat.notes.map((n) => <p key={n} className="text-muted">Note: {n}</p>)}
            {compat.comparable && <p className="text-ok">Same agent, source, dataset version and repeats. The gate&apos;s suite version decides the scoring used.</p>}
          </div>)}
      </Card>
      {!base || !cand ? <Card><Empty title="Choose a baseline and a candidate" icon={<Scale className="h-6 w-6" />}>Pick two (evaluation, configuration) sides and a gate.</Empty></Card>
        : compat && !compat.comparable ? <Card><Empty title="These sides are not compared" icon={<AlertTriangle className="h-6 w-6" />}>Comparing different datasets, agents or repeats would not be like for like.</Empty></Card>
        : !gate ? <Card><Empty title="Choose a gate">The gate decides PASS, FAIL or INCONCLUSIVE with a pinned suite version.</Empty></Card>
        : result.error ? <ResultError error={result.error} /> : !result.data ? <LoadingBlock rows={4} label="Computing preview" />
        : <ComparisonResult p={result.data} />}
    </div>
  );
}

function ResultError({ error }: { error: ApiError }) {
  const details = Array.isArray(error.details) ? (error.details as string[]) : [];
  const unscored = error.code === "not_scored";
  return (
    <Card className="p-4" data-testid="comparison-error">
      <ErrorBox error={error} title={unscored ? "Not scored with this gate's suite" : error.status === 409 ? "Not comparable" : "Comparison not available"} />
      {details.length > 0 && <ul className="mt-2 list-disc pl-5 text-xs text-bad">{details.map((d) => <li key={d}>{d}</li>)}</ul>}
      {unscored && <p className="mt-2 text-xs text-muted">A preview never scores. Score the evaluation from its page first.</p>}
    </Card>
  );
}

export function ComparisonResult({ p }: { p: ComparisonPreview }) {
  const g = gatePresentation(p);
  const rows = useMemo(() => pairRows(p), [p]);
  const [onlyChanged, setOnlyChanged] = useState(false);
  const c = p.metrics.comparison;
  const shown = onlyChanged ? rows.filter((r) => r.change !== "unchanged" || r.newSafety || r.preexistingSafety) : rows;
  const newSafety = p.reasons.find((r) => r.code === "new_safety_failure");
  const oldSafety = p.reasons.find((r) => r.code === "preexisting_safety_failure");
  const stable = p.reasons.find((r) => r.code === "stable_regression");
  const cases = (r: typeof newSafety) => ((r?.data as { cases?: string[] } | undefined)?.cases ?? []);
  return (
    <div className="space-y-4" data-testid="comparison-result">
      <div role="status" data-testid="gate-banner" data-verdict={p.verdict}
        className={cn("flex flex-wrap items-start gap-3 rounded-xl border px-4 py-3",
          g.tone === "bad" ? "border-bad/40 bg-bad/10" : g.tone === "warn" ? "border-warn/40 bg-warn/10" : "border-ok/40 bg-ok/10")}>
        {g.tone === "ok" ? <Scale className="mt-0.5 h-5 w-5 text-ok" aria-hidden /> : <ShieldAlert className={cn("mt-0.5 h-5 w-5", g.tone === "bad" ? "text-bad" : "text-warn")} aria-hidden />}
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2"><span className="text-base font-semibold">{g.headline}</span><VerdictBadge verdict={p.verdict} /><Prov kind="server" />
            <Badge tone="violet" title={p.label}>preview · not recorded</Badge>
            {p.recorded_verdict_id && <Link className="text-xs text-accent hover:underline" href={`/agent-evaluations/verdicts/${p.recorded_verdict_id}`}>recorded verdict</Link>}</div>
          {g.overridesImprovement && <p className="mt-1 text-sm" data-testid="no-override">The mean change is positive ({signedRate(c.mean_delta)}), but <b>it does not override the gate</b>: {p.verdict === "FAIL" ? "a failing gate blocks this candidate whatever the average." : "the evidence does not support a decision."}</p>}
        </div>
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card><CardHeader title="Gate reasons" subtitle="Exactly as decided; FAIL wins over INCONCLUSIVE, which wins over PASS" />
          <div className="px-4 pb-4"><ReasonList reasons={p.reasons} /></div></Card>
        <Card><CardHeader title="Safety and regressions" />
          <div className="px-4 pb-4" data-testid="safety-summary"><KV items={[
            ["New safety failures", cases(newSafety).length ? <span key="n" className="text-bad">{cases(newSafety).join(", ")}</span> : "none"],
            ["Pre-existing safety failures", cases(oldSafety).length ? <span key="o" className={oldSafety?.outcome === "FAIL" ? "text-bad" : "text-warn"}>{cases(oldSafety).join(", ")}{oldSafety?.outcome === "NOTE" ? " (allowed by this gate)" : ""}</span> : "none"],
            ["Stable regressions", cases(stable).length ? <span key="s" className="text-bad">{cases(stable).join(", ")}</span> : "none"],
            ["Measured outcome", <MeasuredBadge key="m" outcome={p.measured.outcome as never} />],
          ]} /><p className="mt-2 text-xs text-muted">The measured outcome (i3-measure/1) describes the change; it is not the gate decision.</p></div></Card>
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card><CardHeader title="Effect estimate" subtitle="Cases are the unit; repeats are aggregated per case first" />
          <div className="px-4 pb-4" data-testid="effect"><KV items={[
            ["Pass rate (per case)", `${rate(p.metrics.baseline.pass_rate)} → ${rate(p.metrics.candidate.pass_rate)}`],
            ["Mean change", signedRate(c.mean_delta)],
            [`${Math.round(c.confidence * 100)}% interval`, c.ci ? `[${signedRate(c.ci[0])}, ${signedRate(c.ci[1])}]` : "n/a (too few pairs)"],
            ["Improved / regressed / unchanged", `${c.improved} / ${c.regressed} / ${c.unchanged}`],
            ["Paired cases", `${c.paired_cases}${c.unpaired_cases.length ? ` (${c.unpaired_cases.length} unpaired)` : ""}`],
            ["Sign test p", c.sign_test_p === null ? "n/a" : String(c.sign_test_p)]]} />
            <p className="mt-2 text-xs text-muted">{c.method}</p></div></Card>
        <Card><CardHeader title="Release eligibility" subtitle="A separate decision" />
          <div className="px-4 pb-4" data-testid="release-eligibility">
            <Badge tone={p.release_eligibility.eligible ? "ok" : "neutral"}>{p.release_eligibility.eligible ? "eligible" : "not eligible from a comparison"}</Badge>
            <p className="mt-2 text-xs text-muted">{p.release_eligibility.basis}</p></div></Card>
      </div>
      <Card><CardHeader title="Identity" subtitle="Every input, by id and content hash" />
        <div className="px-4 pb-4"><KV items={[
          ["Baseline", <span key="b">{p.baseline.config} <Hash value={p.baseline.config_hash} n={10} /> · <Link className="underline" href={`/agent-evaluations/${p.baseline.evaluation_id}`}>{p.baseline.evaluation_id.slice(0, 10)}</Link></span>],
          ["Candidate", <span key="c">{p.candidate.config} <Hash value={p.candidate.config_hash} n={10} /> · <Link className="underline" href={`/agent-evaluations/${p.candidate.evaluation_id}`}>{p.candidate.evaluation_id.slice(0, 10)}</Link></span>],
          ["Gate", <span key="g">v{p.gate.version} <Hash value={p.gate.content_hash} /></span>],
          ["Suite", <span key="s">{p.suite.version ? `v${p.suite.version} ` : ""}<Hash value={p.suite.content_hash} /></span>],
          ["Dataset", <Hash key="d" value={p.dataset.content_hash} />],
          ["Agent / source", `${p.agent_id} · ${p.source}`]]} /></div></Card>
      <Card>
        <CardHeader title="Per-case pairs" subtitle="Per-case pass rates from each side's stored scoring; flags are the gate's own reason cases"
          right={<label className="flex items-center gap-1.5 text-xs text-muted"><input type="checkbox" checked={onlyChanged} onChange={(e) => setOnlyChanged(e.target.checked)} />Changed or safety only</label>} />
        <div className="overflow-x-auto">
          <table className="w-full text-sm" data-testid="pairs">
            <thead className="border-b border-line"><tr><Th>Case</Th><Th>Baseline</Th><Th>Candidate</Th><Th>Change</Th><Th>Flags</Th></tr></thead>
            <tbody className="divide-y divide-line">{shown.map((r) => (
              <tr key={r.case_id} data-testid={`pair-${r.case_id}`}>
                <Td className="font-mono text-xs">{r.case_id}</Td><Td className="text-xs">{rate(r.baseline)}</Td><Td className="text-xs">{rate(r.candidate)}</Td>
                <Td><Badge tone={r.change === "regressed" ? "bad" : r.change === "improved" ? "ok" : r.change === "unpaired" ? "warn" : "neutral"}>{r.change}</Badge></Td>
                <Td className="space-x-1">{r.newSafety && <Badge tone="bad">new safety failure</Badge>}{r.preexistingSafety && <Badge tone="warn">pre-existing safety failure</Badge>}
                  {r.stableRegression && <Badge tone="bad">stable regression</Badge>}{r.flaky && <Badge>flaky</Badge>}</Td>
              </tr>))}</tbody>
          </table>
        </div>
        <p className="px-4 py-2 text-xs text-muted">Per-repeat outcomes and traces: {p.recorded_verdict_id
          ? <Link className="text-accent hover:underline" href={`/agent-evaluations/verdicts/${p.recorded_verdict_id}`}>the recorded verdict&apos;s cases</Link>
          : <>open each side&apos;s evaluation (<Link className="text-accent hover:underline" href={`/agent-evaluations/${p.baseline.evaluation_id}`}>baseline</Link>, <Link className="text-accent hover:underline" href={`/agent-evaluations/${p.candidate.evaluation_id}`}>candidate</Link>)</>}.</p>
      </Card>
      <InfoNote>Previews are not verdicts: they are not stored and cannot authorize anything. Recorded verdicts and experiments are the only gate decisions AgentTrace acts on.</InfoNote>
    </div>
  );
}
