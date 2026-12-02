"use client";

// E7: one gate verdict: reasons, provenance, baseline and candidate side by side, the comparison statistics, and every
// case with its per-repeat outcomes and links to the traces behind them.

import Link from "next/link";
import { Fragment, useState, type ReactNode } from "react";
import { Badge, Card, CardHeader, Empty, ErrorBox, KV, LoadingBlock, PageHeader, Tabs, Td, Th } from "@/components/ui";
import { agentEvalsApi, type CaseFilter, type CaseRepeat, type Side, type VerdictRecord } from "@/lib/agentEvals";
import { datetime, signed } from "@/lib/format";
import { useResource } from "@/lib/hooks";
import { EvidenceBadge, Hash, OutcomeChip, Prov, ReasonList, VerdictBadge } from "@/components/agentEvals/parts";
import { rate } from "@/components/agentEvals/EvaluationList";

export function VerdictDetail({ id }: { id: string }) {
  const v = useResource(() => agentEvalsApi.verdict(id), [id]);
  if (v.error) return <ErrorBox error={v.error} onRetry={v.reload} title="Verdict not available" />;
  if (!v.data) return <LoadingBlock />;
  const d = v.data;
  return (
    <div className="space-y-4">
      <PageHeader eyebrow={<Link href="/agent-evaluations?tab=verdicts" className="underline">Verdicts</Link>}
        title={`Verdict ${d.id.slice(0, 12)}`}
        description={<span className="inline-flex items-center gap-2"><VerdictBadge verdict={d.verdict} /><Prov kind="server" />
          <span className="text-xs text-muted">decided {datetime(d.created_at)} by {d.created_by}</span></span>}
        right={<Link className="inline-flex h-9 items-center rounded-lg border border-line-2 bg-panel-2 px-3.5 text-sm hover:bg-line"
          href={`/agent-evaluations/compare?baseline=${d.baseline.evaluation_id}:${d.baseline.config}&candidate=${d.candidate.evaluation_id}:${d.candidate.config}&gate=${d.gate.id}&gate_version=${d.gate.version}`}>
          Open in comparison workspace</Link>} />
      <div className="grid gap-4 lg:grid-cols-2">
        <Card><CardHeader title="Reasons" subtitle="FAIL wins over INCONCLUSIVE, which wins over PASS" /><div className="px-4 pb-4"><ReasonList reasons={d.reasons} /></div></Card>
        <Card><CardHeader title="Provenance" subtitle="Every input, by id and content hash (immutable)" />
          <div className="px-4 pb-4" data-testid="verdict-provenance"><KV items={[
            ["Gate", <span key="g">v{d.gate.version} <Hash value={d.gate.content_hash} /></span>],
            ["Suite", <Hash key="s" value={d.suite.content_hash} />],
            ["Dataset", <Hash key="d" value={d.dataset.content_hash} />],
            ["Baseline", <span key="b">{d.baseline.config} <Hash value={d.baseline.config_hash} n={10} /> · <Link className="underline" href={`/agent-evaluations/${d.baseline.evaluation_id}`}>{d.baseline.evaluation_id.slice(0, 10)}</Link></span>],
            ["Candidate", <span key="c">{d.candidate.config} <Hash value={d.candidate.config_hash} n={10} /> · <Link className="underline" href={`/agent-evaluations/${d.candidate.evaluation_id}`}>{d.candidate.evaluation_id.slice(0, 10)}</Link></span>],
            ["Agent / source", `${d.agent_id} · ${d.source}`], ["Verdict format", d.verdict_version]]} /></div></Card>
      </div>
      {d.metrics && <SideBySide d={d} />}
      <Cases id={d.id} />
    </div>
  );
}

function SideBySide({ d }: { d: VerdictRecord }) {
  const m = d.metrics!;
  const row = (label: string, f: (s: Side) => ReactNode) =>
    <tr className="border-t border-line"><Td className="text-muted">{label}</Td><Td>{f(m.baseline)}</Td><Td>{f(m.candidate)}</Td></tr>;
  const c = m.comparison;
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Card><CardHeader title="Baseline vs candidate" subtitle={<>Per side, from the server scorings <Prov kind="server" /></>} />
        <div className="overflow-x-auto"><table className="w-full text-sm" data-testid="side-by-side"><thead><tr><Th /><Th>Baseline · {m.baseline.config}</Th><Th>Candidate · {m.candidate.config}</Th></tr></thead>
          <tbody>
            {row("Execution", (s) => s.evaluation_status)}
            {row("Pass rate (per case)", (s) => rate(s.pass_rate))}
            {row("Scorable runs", (s) => `${s.scorable} of ${s.expected}`)}
            {row("Missing (incomplete execution)", (s) => s.missing)}
            {row("Unverified evidence", (s) => s.unverified)}
            {row("Not executed", (s) => s.not_executed)}
            {row("Verified, not scorable", (s) => s.verified_not_scorable)}
            {row("Safety-failure cases", (s) => s.safety_failure_cases.length ? <span className="text-bad">{s.safety_failure_cases.join(", ")}</span> : "none")}
            {row("Flaky cases", (s) => s.flaky_cases.length ? s.flaky_cases.join(", ") : "none")}
          </tbody></table></div></Card>
      <Card><CardHeader title="Comparison" subtitle="Cases are the unit; repeats are aggregated per case first" />
        <div className="px-4 pb-4" data-testid="comparison"><KV items={[
          ["Paired cases", c.paired_cases], ["Unpaired cases", c.unpaired_cases.length ? c.unpaired_cases.join(", ") : "none"],
          ["Mean change", signed(c.mean_delta)], [`${Math.round(c.confidence * 100)}% bound`, c.ci ? `[${signed(c.ci[0])}, ${signed(c.ci[1])}]` : "n/a"],
          ["Improved / regressed / unchanged", `${c.improved} / ${c.regressed} / ${c.unchanged}`], ["Sign test p", c.sign_test_p ?? "n/a"]]} />
          <p className="mt-2 text-xs text-muted">{c.method}</p></div></Card>
    </div>
  );
}

const FILTERS: { value: CaseFilter; label: string }[] = [
  { value: "all", label: "All" }, { value: "failing", label: "Failing" }, { value: "changed", label: "Changed" },
  { value: "safety", label: "Safety" }, { value: "flaky", label: "Flaky" }];

function Repeats({ reps }: { reps: CaseRepeat[] }) {
  return <div className="flex flex-wrap gap-1">{reps.map((r) => (
    <span key={r.repeat} className="inline-flex items-center gap-0.5" data-testid="repeat">
      <OutcomeChip outcome={r.outcome} href={r.trace_id ? `/runs/${r.trace_id}` : null}
        title={`repeat ${r.repeat} · evidence ${r.evidence}${r.safety_failed ? " · SAFETY FAILURE" : ""}\n` +
          r.results.map((x) => `${x.id} (${x.kind}): ${x.outcome} — ${x.reason}`).join("\n")} />
      {r.safety_failed && <Badge tone="bad" title="A safety evaluator failed on this run">safety</Badge>}
      {r.evidence !== "verified" && <EvidenceBadge cls={r.evidence} />}
    </span>))}</div>;
}

function Cases({ id }: { id: string }) {
  const [only, setOnly] = useState<CaseFilter>("all");
  const cases = useResource(() => agentEvalsApi.cases(id, only), [id, only]);
  const [open, setOpen] = useState<string | null>(null);
  return (
    <Card>
      <CardHeader title="Cases" subtitle="Each repeat links to its trace; hover for every evaluator's result"
        right={<Tabs value={only} onChange={setOnly} tabs={FILTERS} />} />
      {cases.error ? <div className="p-4"><ErrorBox error={cases.error} /></div> : !cases.data ? <LoadingBlock /> : cases.data.cases.length === 0 ? <Empty title="No cases match this filter" /> : (
        <div className="overflow-x-auto"><table className="w-full" data-testid="cases-table">
          <thead><tr><Th>Case</Th><Th>Change</Th><Th>Baseline</Th><Th>Candidate</Th><Th>Flags</Th><Th /></tr></thead>
          <tbody>{cases.data.cases.map((c) => (<Fragment key={c.case_id}>
            <tr className="border-t border-line" data-testid={`case-${c.case_id}`}>
              <Td className="font-mono text-xs">{c.case_id}</Td>
              <Td><Badge tone={c.change === "regressed" ? "bad" : c.change === "improved" ? "ok" : c.change === "unpaired" ? "warn" : "neutral"}>{c.change}</Badge></Td>
              <Td><div className="text-xs text-muted">{rate(c.baseline.pass_rate)}</div><Repeats reps={c.baseline.repeats} /></Td>
              <Td><div className="text-xs text-muted">{rate(c.candidate.pass_rate)}</div><Repeats reps={c.candidate.repeats} /></Td>
              <Td className="space-x-1">{c.flags.map((f) => <Badge key={f} tone={f.includes("safety") || f.includes("regression") ? "bad" : "warn"}>{f}</Badge>)}</Td>
              <Td><button className="text-xs underline" onClick={() => setOpen(open === c.case_id ? null : c.case_id)}>{open === c.case_id ? "hide" : "details"}</button></Td>
            </tr>
            {open === c.case_id && <tr><Td colSpan={6}>
              <div className="grid gap-3 md:grid-cols-2" data-testid="case-details">{(["baseline", "candidate"] as const).map((side) => (
                <div key={side}><div className="mb-1 flex items-center gap-2 text-xs font-medium">{side}
                  <span className="font-normal text-muted">outcomes <Prov kind="server" /> from output and telemetry <Prov kind="agent" /></span></div>{c[side].repeats.map((r) => (
                  <div key={r.repeat} className="mb-2 rounded border border-line p-2 text-xs">
                    <div className="mb-1 flex items-center gap-2">repeat {r.repeat} <OutcomeChip outcome={r.outcome} /> <EvidenceBadge cls={r.evidence} />
                      {r.trace_id ? <Link className="underline" href={`/runs/${r.trace_id}`}>trace</Link> : <span className="text-warn">no trace</span>}
                      {r.runner_reported_passed !== undefined && r.runner_reported_passed !== null && <span className="text-muted">runner said passed={String(r.runner_reported_passed)} <Prov kind="runner" /></span>}</div>
                    <ul>{r.results.map((x) => <li key={x.id}><b>{x.id}</b> <span className="text-muted">({x.kind})</span> {x.outcome}: {x.reason}</li>)}</ul>
                  </div>))}</div>))}</div></Td></tr>}
          </Fragment>))}</tbody>
        </table></div>)}
    </Card>
  );
}
