"use client";

import Link from "next/link";
import { use, useState } from "react";
import { ArrowLeft } from "lucide-react";
import { api, type EvalResult, type EvalRun, type Page } from "@/lib/api";
import { isActive, useResource } from "@/lib/hooks";
import { datetime, label, ms, num, pct } from "@/lib/format";
import { Badge, Button, Card, CardHeader, ErrorBox, IdChip, InfoNote, LoadingBlock, OutcomeBadge, PageHeader, Progress, Stat, StatusBadge, Tabs, Td, Th } from "@/components/ui";
import { CategoryBars } from "@/components/charts";

const IR = ["recall@1", "recall@3", "recall@5", "recall@10", "precision@1", "precision@5", "mrr@5", "mrr@10", "ndcg@3", "ndcg@5", "ndcg@10", "doc_recall@5"];

export default function EvalRunPage({ params }: { params: Promise<{ runId: string }> }) {
  const { runId } = use(params);
  const run = useResource(() => api.get<EvalRun>(`/eval-runs/${runId}`), [runId], { pollMs: 2000, pollWhile: (r) => isActive(r.status) });
  const status = run.data?.status;
  const results = useResource(() => api.get<Page<EvalResult>>(`/eval-runs/${runId}/results?limit=200`), [runId, run.data?.progress_done]);
  const [filter, setFilter] = useState<"all" | "failed" | "passed">("all");
  const [resuming, setResuming] = useState(false);

  if (run.error) return <ErrorBox error={run.error} onRetry={run.reload} />;
  if (!run.data) return <LoadingBlock rows={6} />;
  const r = run.data;
  const a = r.aggregate;
  const items = (results.data?.items ?? []).filter((x) => filter === "all" || (filter === "failed" ? x.passed === false : x.passed === true));

  async function resume() { setResuming(true); try { await api.post(`/eval-runs/${runId}/resume`, {}); run.reload(); } finally { setResuming(false); } }

  return (
    <div className="mx-auto max-w-7xl">
      <Link href="/evaluations" className="mb-3 inline-flex items-center gap-1 text-xs text-muted hover:text-fg"><ArrowLeft className="h-3 w-3" />Evaluations</Link>
      <PageHeader eyebrow={r.mode === "agent" ? "Full-agent evaluation" : "Retrieval evaluation"} title={r.name}
        description={<span className="flex flex-wrap items-center gap-2">config <span className="font-mono text-xs">{r.config_hash}</span>· strategy {label(r.config.retrieval_strategy as string)} · top_k {String(r.config.top_k)} · started {datetime(r.started_at)}<IdChip id={r.run_id} /></span>}
        right={<>{isActive(status) ? <Progress value={r.progress_done} total={r.progress_total} /> : <StatusBadge status={status} />}{r.experiment_id && <Link href={`/experiments/${r.experiment_id}`}><Badge tone="accent">{r.arm} arm of an experiment</Badge></Link>}</>} />
      {r.error_message && <div className="mb-4 flex items-center gap-3"><ErrorBox error={{ message: r.error_message }} title="Run did not complete" />{status === "FAILED" && <Button scope="operate" onClick={resume} disabled={resuming}>Resume</Button>}</div>}
      {isActive(status) && <div className="mb-4"><InfoNote>Cases are executed one at a time; results appear as they are scored. Aggregates are computed when the run finishes.</InfoNote></div>}

      {a && <>
        <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
          <Stat label={r.mode === "agent" ? "Task success" : "Hit@5 (grade-2 passage)"} value={pct(a.task_success_rate, 1)} hint={`${a.passed} / ${a.evaluable} scored cases`} tone="ok" />
          <Stat label="NDCG@5" value={num(a.retrieval["ndcg@5"])} hint={`${a.retrieval.cases_with_judgements} judged cases`} />
          <Stat label="MRR@10" value={num(a.retrieval["mrr@10"])} />
          <Stat label="Recall@5" value={num(a.retrieval["recall@5"])} hint={`Recall@10 ${num(a.retrieval["recall@10"])}`} />
          <Stat label="Latency p50 / p95" value={ms(a.latency_ms.p50)} hint={`p95 ${ms(a.latency_ms.p95)} · retrieval p50 ${ms(a.retrieval_latency_ms.p50, 1)}`} />
          <Stat label="Completion rate" value={pct(a.reliability.completion_rate, 1)} hint={`timeouts ${pct(a.reliability.timeout_rate)} · provider failures ${pct(a.reliability.provider_failure_rate)}`} tone={a.reliability.completion_rate === 1 ? "ok" : "warn"} />
        </div>
        <div className="mt-5 grid gap-5 lg:grid-cols-3">
          <Card>
            <CardHeader title="Retrieval metrics" subtitle="Mean over cases with relevance judgements" />
            <table className="w-full"><tbody className="divide-y divide-line">{IR.map((k) => <tr key={k}><Td className="font-mono text-xs text-muted">{k}</Td><Td className="text-right tabular-nums">{num(a.retrieval[k])}</Td></tr>)}</tbody></table>
          </Card>
          <Card>
            <CardHeader title="By question type" subtitle="Tags from the dataset" />
            <table className="w-full"><thead className="border-b border-line"><tr><Th>Tag</Th><Th className="text-right">Cases</Th><Th className="text-right">Success</Th><Th className="text-right">NDCG@5</Th></tr></thead>
              <tbody className="divide-y divide-line">{Object.entries(a.by_tag).map(([t, v]) => <tr key={t}><Td className="text-muted">{t.replace(/_/g, " ")}</Td><Td className="text-right tabular-nums">{v.cases}</Td><Td className="text-right tabular-nums">{pct(v.success_rate)}</Td><Td className="text-right tabular-nums">{num(v["ndcg@5"])}</Td></tr>)}</tbody></table>
          </Card>
          <div className="space-y-5">
            <Card>
              <CardHeader title="Failure categories" />
              <div className="px-3 py-3">{Object.keys(a.failure_categories).length ? <CategoryBars data={Object.entries(a.failure_categories).map(([category, count]) => ({ category, count }))} height={120} /> : <p className="px-2 text-sm text-muted">No failed cases.</p>}</div>
            </Card>
            <Card>
              <CardHeader title="Tools, grounding & cost" />
              <div className="space-y-1.5 px-5 py-4 text-sm">
                <div className="flex justify-between"><span className="text-muted">Tool calls (failures)</span><span className="tabular-nums">{a.tools.tool_calls} ({a.tools.tool_failures})</span></div>
                <div className="flex justify-between"><span className="text-muted">Repeated calls / budget exhausted</span><span className="tabular-nums">{a.tools.repeated_tool_calls} / {a.tools.budget_exhausted_cases}</span></div>
                {a.grounding && <div className="flex justify-between"><span className="text-muted">Citation validity</span><span className="tabular-nums">{pct(a.grounding.citation_validity, 1)}</span></div>}
                {a.correctness && <div className="flex flex-wrap gap-1 pt-1">{Object.entries(a.correctness).map(([k, v]) => <Badge key={k}>{label(k)}: {v}</Badge>)}</div>}
                <div className="flex justify-between"><span className="text-muted">Tokens in / out</span><span className="tabular-nums">{a.tokens.input_total ?? "—"} / {a.tokens.output_total ?? "—"}</span></div>
                <p className="pt-1 text-xs text-faint">{a.cost_note}</p>
              </div>
            </Card>
          </div>
        </div>
      </>}

      <Card className="mt-5">
        <CardHeader title="Per-case results" subtitle="Every case links to the trace of its execution"
          right={<Tabs value={filter} onChange={setFilter} tabs={[{ value: "all", label: "All" }, { value: "failed", label: "Failed" }, { value: "passed", label: "Passed" }]} />} />
        {!results.data ? <LoadingBlock rows={6} /> : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[900px]">
              <thead className="border-b border-line"><tr><Th>Case</Th><Th>Outcome</Th><Th>Failure</Th><Th className="text-right">NDCG@5</Th><Th className="text-right">Recall@10</Th><Th className="text-right">Latency</Th><Th>{r.mode === "agent" ? "Answer" : "Top ranked"}</Th><Th /></tr></thead>
              <tbody className="divide-y divide-line">
                {items.map((x) => (
                  <tr key={x.result_id} className="align-top hover:bg-panel-2/40">
                    <Td className="max-w-[300px]"><div className="font-mono text-xs text-accent">{x.case_key}</div><div className="mt-0.5 text-xs text-muted">{x.details.question}</div></Td>
                    <Td>{x.execution_status !== "COMPLETED" ? <StatusBadge status={x.execution_status} /> : <OutcomeBadge passed={x.passed} correctness={x.correctness} />}</Td>
                    <Td className="text-xs text-bad">{x.failure_category ? label(x.failure_category) : ""}</Td>
                    <Td className="text-right tabular-nums">{num(x.metrics.retrieval?.["ndcg@5"] as number | null)}</Td>
                    <Td className="text-right tabular-nums">{num(x.metrics.retrieval?.["recall@10"] as number | null)}</Td>
                    <Td className="text-right tabular-nums">{ms(x.latency_ms)}</Td>
                    <Td className="max-w-[340px] text-xs text-muted">{r.mode === "agent" ? <span className="line-clamp-3">{x.details.answer ?? "—"}</span> : <span className="font-mono">{(x.details.top_ranked ?? []).slice(0, 3).join(", ")}</span>}</Td>
                    <Td>{x.trace_id && <Link href={`/runs/${x.trace_id}`} className="text-xs text-accent hover:underline">trace →</Link>}</Td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
