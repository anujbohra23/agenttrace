"use client";

// E7: evaluations of external agents (E3), with their server-computed verdicts (E5) and evaluator definitions (E4).

import Link from "next/link";
import { useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Badge, Button, Card, CardHeader, Empty, ErrorBox, IdChip, InfoNote, LoadingBlock, Preview, Select, Tabs, Td, Th } from "@/components/ui";
import { roleOf } from "@/lib/evaluations";
import { agentEvalsApi, type Definition } from "@/lib/agentEvals";
import { ago } from "@/lib/format";
import { useResource } from "@/lib/hooks";
import { EvalStatusBadge, EvidenceBadge, Hash, Prov, VerdictBadge } from "@/components/agentEvals/parts";

type Tab = "evaluations" | "verdicts" | "definitions";
const PAGE = 25;
const input = "h-9 rounded-lg border border-line-2 bg-panel-2 px-2.5 text-sm";

export function EvaluationList() {
  const params = useSearchParams();
  const router = useRouter();
  const tab = (params.get("tab") as Tab | null) ?? "evaluations";
  const page = Math.max(0, Number(params.get("page")) || 0);
  const filters = { dataset_id: params.get("dataset") ?? undefined, status: params.get("status") ?? undefined,
                    git_sha: params.get("sha") ?? undefined, pull_request: params.get("pr") ?? undefined,
                    limit: String(PAGE), offset: page ? String(page * PAGE) : undefined };
  const set = (k: string, v: string) => {
    const p = new URLSearchParams(params.toString());
    if (v) p.set(k, v); else p.delete(k);
    if (k !== "page") p.delete("page"); // a new filter starts at the first page
    router.push(`/agent-evaluations?${p.toString()}`);
  };
  return (
    <div className="space-y-4">
      <Tabs value={tab} onChange={(v) => set("tab", v === "evaluations" ? "" : v)} tabs={[
        { value: "evaluations", label: "Evaluations" }, { value: "verdicts", label: "Verdicts" },
        { value: "definitions", label: "Suites & gates" }]} />
      {tab === "evaluations" && <Evaluations filters={filters} set={set} />}
      {tab === "verdicts" && <Verdicts />}
      {tab === "definitions" && <Definitions />}
    </div>
  );
}

function Evaluations({ filters, set }: { filters: Record<string, string | undefined>; set: (k: string, v: string) => void }) {
  const list = useResource(() => agentEvalsApi.list(filters), [JSON.stringify(filters)]);
  const [sha, setSha] = useState(filters.git_sha ?? "");
  const [pr, setPr] = useState(filters.pull_request ?? "");
  return (
    <Card>
      <CardHeader title="Evaluations" subtitle="Each one is a runner's execution of one dataset version. Its status is execution accounting only; evidence and verdicts are separate."
        right={<div className="flex flex-wrap items-end gap-2">
          <Select label="Status" value={filters.status ?? ""} onChange={(v) => set("status", v)} className="w-36" options={[
            { value: "", label: "Any" }, { value: "running", label: "running" }, { value: "completed", label: "completed" },
            { value: "incomplete", label: "incomplete" }, { value: "abandoned", label: "abandoned" }]} />
          <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); set("sha", sha.trim()); set("pr", pr.trim()); }}>
            <label className="text-xs text-muted">Commit<input aria-label="Filter by commit" value={sha} onChange={(e) => setSha(e.target.value)} className={`${input} mt-1 block w-32`} placeholder="sha prefix" /></label>
            <label className="text-xs text-muted">PR<input aria-label="Filter by pull request" value={pr} onChange={(e) => setPr(e.target.value)} className={`${input} mt-1 block w-20`} inputMode="numeric" /></label>
            <button type="submit" className="h-9 rounded-lg border border-line-2 px-3 text-sm">Filter</button>
          </form>
        </div>} />
      {filters.dataset_id && <div className="px-4 pb-2 text-xs text-muted">Dataset <IdChip id={filters.dataset_id} /> ·{" "}
        <button className="underline" onClick={() => set("dataset", "")}>all datasets</button></div>}
      {list.error ? <div className="p-4"><ErrorBox error={list.error} onRetry={list.reload} /></div>
        : !list.data ? <LoadingBlock /> : list.data.items.length === 0 ? <Empty title="No evaluations match">Runners create evaluations with <code>--dataset</code>. New here?{" "}
          <a className="underline" href="/onboarding">Get started</a> connects an agent and runs a first evaluation.</Empty> : (
        <div className="overflow-x-auto"><table className="w-full" data-testid="evaluations-table">
          <thead><tr><Th>Evaluation</Th><Th>Agent · source</Th><Th>Dataset</Th><Th>Execution</Th><Th>Evidence</Th><Th>Git</Th><Th>Runner</Th><Th>Created</Th></tr></thead>
          <tbody>{list.data.items.map((ev) => (
            <tr key={ev.id} className="border-t border-line" data-testid={`evaluation-${ev.id}`}>
              <Td><Link className="font-mono text-xs underline" href={`/agent-evaluations/${ev.id}`}>{ev.id.slice(0, 12)}</Link></Td>
              <Td className="text-xs">{ev.agent_id}<div className="text-faint">{ev.source}</div></Td>
              <Td className="text-xs">v{ev.dataset.version} <Hash value={ev.dataset.content_hash} n={8} />
                <Badge className="ml-1" tone={roleOf(ev).heldout ? "violet" : "neutral"}>{roleOf(ev).label}</Badge></Td>
              <Td><EvalStatusBadge status={ev.status} /> <span className="text-xs text-muted">{ev.summary.recorded}/{ev.expected_runs}</span></Td>
              <Td>{ev.summary.evidence ? <EvidenceBadge cls={ev.summary.evidence.status === "all_verified" ? "verified" : ev.summary.evidence.status === "none_verified" ? "missing" : "unverified"}
                title={`${ev.summary.evidence.scorable_runs} verified, ${ev.summary.evidence.unverified_runs} unverified, ${ev.summary.evidence.missing_runs} missing`} /> : "—"}</Td>
              <Td className="text-xs">{ev.git.sha ? <Hash value={ev.git.sha} n={8} /> : "—"}{ev.git.pull_request ? ` · #${ev.git.pull_request}` : ""}</Td>
              <Td className="text-xs">{ev.runner.key_name}</Td>
              <Td className="text-xs text-muted">{ago(ev.created_at)}</Td>
            </tr>))}</tbody>
        </table></div>)}
      {list.data && (list.data.total ?? 0) > 0 && (() => {
        const total = list.data.total ?? 0;
        const page = Math.floor(Number(filters.offset ?? 0) / PAGE);
        return (
          <nav aria-label="Evaluation pages" className="flex flex-wrap items-center justify-between gap-2 border-t border-line px-4 py-2.5 text-xs text-muted">
            <span>{page * PAGE + 1}–{Math.min((page + 1) * PAGE, total)} of {total}</span>
            <div className="flex gap-2">
              <Button size="sm" variant="secondary" disabled={page === 0} onClick={() => set("page", page > 1 ? String(page - 1) : "")}>Previous</Button>
              <Button size="sm" variant="secondary" disabled={(page + 1) * PAGE >= total} onClick={() => set("page", String(page + 1))}>Next</Button>
            </div>
          </nav>);
      })()}
    </Card>
  );
}

function Verdicts() {
  const list = useResource(() => agentEvalsApi.verdicts(), []);
  return (
    <Card>
      <CardHeader title="Verdicts" subtitle={<>Decided by AgentTrace under a versioned gate <Prov kind="server" /></>} />
      {list.error ? <div className="p-4"><ErrorBox error={list.error} /></div> : !list.data ? <LoadingBlock /> :
        list.data.items.length === 0 ? <Empty title="No verdicts yet" /> : (
        <div className="overflow-x-auto"><table className="w-full" data-testid="verdicts-table">
          <thead><tr><Th>Verdict</Th><Th>Gate</Th><Th>Baseline</Th><Th>Candidate</Th><Th>Pass rate (base → cand)</Th><Th>Decided</Th></tr></thead>
          <tbody>{list.data.items.map((v) => (
            <tr key={v.id} className="border-t border-line">
              <Td><Link href={`/agent-evaluations/verdicts/${v.id}`} className="inline-flex items-center gap-2"><VerdictBadge verdict={v.verdict} /><span className="font-mono text-xs underline">{v.id.slice(0, 10)}</span></Link></Td>
              <Td className="text-xs">v{v.gate.version} <Hash value={v.gate.content_hash} n={8} /></Td>
              <Td className="text-xs">{v.baseline.config} · <Link className="underline" href={`/agent-evaluations/${v.baseline.evaluation_id}`}>{v.baseline.evaluation_id.slice(0, 8)}</Link></Td>
              <Td className="text-xs">{v.candidate.config} · <Link className="underline" href={`/agent-evaluations/${v.candidate.evaluation_id}`}>{v.candidate.evaluation_id.slice(0, 8)}</Link></Td>
              <Td className="text-xs">{rate(v.summary?.baseline?.pass_rate)} → {rate(v.summary?.candidate?.pass_rate)}</Td>
              <Td className="text-xs text-muted">{ago(v.created_at)}</Td>
            </tr>))}</tbody>
        </table></div>)}
    </Card>
  );
}

export const rate = (r: number | null | undefined) => (r === null || r === undefined ? "n/a" : `${Math.round(r * 100)}%`);

function Definitions() {
  const suites = useResource(() => agentEvalsApi.suites(), []);
  const gates = useResource(() => agentEvalsApi.gates(), []);
  const block = (title: string, r: typeof suites) => (
    <Card>
      <CardHeader title={title} subtitle="Published versions are immutable; operators publish new versions through the API." />
      {r.error ? <div className="p-4"><ErrorBox error={r.error} /></div> : !r.data ? <LoadingBlock /> : r.data.items.length === 0
        ? <Empty title={`No ${title.toLowerCase()}`} /> : <div className="space-y-3 px-4 pb-4">{r.data.items.map((d: Definition) => (
          <div key={d.id} className="rounded-lg border border-line p-3" data-testid={`definition-${d.name}`}>
            <div className="flex flex-wrap items-center gap-2 text-sm"><b>{d.name}</b><Badge>{d.agent_id}</Badge>
              {d.latest_version ? <span className="text-xs text-muted">v{d.latest_version.version} · <Hash value={d.latest_version.content_hash} /> · {d.version_count} version(s)</span> : <span className="text-xs text-muted">no versions</span>}</div>
            {d.latest_version && <div className="mt-2"><Preview text={JSON.stringify(d.latest_version.spec)} maxH="max-h-48" /></div>}
          </div>))}</div>}
    </Card>
  );
  return <div className="grid gap-4 lg:grid-cols-2">{block("Evaluator suites", suites)}{block("Regression gates", gates)}
    <div className="lg:col-span-2"><InfoNote>Suites and gates are versioned and content-hashed. A verdict records the exact gate and suite version (and hash) it was decided under, so a later version never changes it.</InfoNote></div></div>;
}
