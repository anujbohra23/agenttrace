"use client";

import Link from "next/link";
import { use, useState } from "react";
import { ArrowLeft, ArrowDown, ArrowUp, Minus, HelpCircle } from "lucide-react";
import { api, type CaseComparison, type Experiment } from "@/lib/api";
import { isActive, useResource } from "@/lib/hooks";
import { label, ms, num, pct, signed } from "@/lib/format";
import { SERIES } from "@/lib/colors";
import { Badge, Button, Card, CardHeader, ErrorBox, InfoNote, LoadingBlock, OutcomeBadge, PageHeader, Progress, StatusBadge, Tabs, Td, Th } from "@/components/ui";
import { PairedBars } from "@/components/charts";

const ROWS: { key: string; label: string; fmt: (v: number | null) => string; better: "up" | "down"; d: (v: number | null) => string }[] = [
  { key: "task_success_rate", label: "Task success rate", fmt: (v) => pct(v, 1), better: "up", d: (v) => signed(v === null ? null : v * 100, 1, " pp") },
  { key: "ndcg@5", label: "NDCG@5", fmt: (v) => num(v), better: "up", d: (v) => signed(v) },
  { key: "ndcg@10", label: "NDCG@10", fmt: (v) => num(v), better: "up", d: (v) => signed(v) },
  { key: "mrr@10", label: "MRR@10", fmt: (v) => num(v), better: "up", d: (v) => signed(v) },
  { key: "recall@5", label: "Recall@5", fmt: (v) => num(v), better: "up", d: (v) => signed(v) },
  { key: "recall@10", label: "Recall@10", fmt: (v) => num(v), better: "up", d: (v) => signed(v) },
  { key: "precision@5", label: "Precision@5", fmt: (v) => num(v), better: "up", d: (v) => signed(v) },
  { key: "latency_p50_ms", label: "Latency p50 (end-to-end)", fmt: (v) => ms(v), better: "down", d: (v) => signed(v, 0, " ms") },
  { key: "latency_p95_ms", label: "Latency p95 (end-to-end)", fmt: (v) => ms(v), better: "down", d: (v) => signed(v, 0, " ms") },
  { key: "retrieval_latency_mean_ms", label: "Retrieval time (mean)", fmt: (v) => ms(v, 1), better: "down", d: (v) => signed(v, 1, " ms") },
  { key: "tool_calls_mean", label: "Tool calls / case", fmt: (v) => num(v, 2), better: "down", d: (v) => signed(v, 2) },
  { key: "input_tokens_mean", label: "Input tokens / case", fmt: (v) => num(v, 0), better: "down", d: (v) => signed(v, 0) },
  { key: "output_tokens_mean", label: "Output tokens / case", fmt: (v) => num(v, 0), better: "down", d: (v) => signed(v, 0) },
];

const CLS = {
  improved: { icon: ArrowUp, tone: "ok" as const, text: "Improved" }, regressed: { icon: ArrowDown, tone: "bad" as const, text: "Regressed" },
  unchanged: { icon: Minus, tone: "neutral" as const, text: "Unchanged" }, inconclusive: { icon: HelpCircle, tone: "warn" as const, text: "Inconclusive" },
  not_applicable: { icon: Minus, tone: "neutral" as const, text: "No judgements" },
};

function Side({ s, mode }: { s: CaseComparison["baseline"]; mode: string }) {
  if (!s) return <span className="text-faint">missing</span>;
  return (
    <div className="space-y-1">
      <div className="flex items-center gap-1.5">
        {s.execution_status !== "COMPLETED" ? <StatusBadge status={s.execution_status} /> : mode === "agent" ? <OutcomeBadge passed={s.passed} correctness={s.correctness} /> : <span className="tabular-nums">NDCG@5 {num(s["ndcg@5"])}</span>}
        {s.trace_id && <Link className="text-[11px] text-accent hover:underline" href={`/runs/${s.trace_id}`}>trace</Link>}
      </div>
      {mode === "retrieval" ? <div className="font-mono text-[11px] text-faint">{s.top_ranked.slice(0, 3).join(" · ")}</div>
        : <div className="line-clamp-2 text-[11px] text-muted">{s.answer ?? s.failure_category ?? ""}</div>}
    </div>
  );
}

export default function ExperimentPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { data, error, reload } = useResource(() => api.get<Experiment>(`/experiments/${id}`), [id], { pollMs: 2000, pollWhile: (e) => isActive(e.status) });
  const [filter, setFilter] = useState<"changed" | "all" | "inconclusive">("changed");
  if (error) return <ErrorBox error={error} onRetry={reload} />;
  if (!data) return <LoadingBlock rows={6} />;
  const c = data.comparison;
  const cases = (c?.cases ?? []).filter((x) => filter === "all" || (filter === "changed" ? x.classification === "improved" || x.classification === "regressed" : x.classification === "inconclusive"));
  const verdictTone = c?.verdict === "candidate_better" ? "ok" : c?.verdict === "baseline_better" ? "bad" : "neutral";
  const ciText = c?.primary_delta_ci95 ? `[${signed(c.primary_delta_ci95[0])}, ${signed(c.primary_delta_ci95[1])}]` : "—";

  return (
    <div className="mx-auto max-w-7xl">
      <Link href="/experiments" className="mb-3 inline-flex items-center gap-1 text-xs text-muted hover:text-fg"><ArrowLeft className="h-3 w-3" />Experiments</Link>
      <PageHeader eyebrow={data.mode === "agent" ? "Full-agent experiment" : "Retrieval experiment"} title={data.name}
        description={`Same frozen dataset for both arms${data.case_keys ? ` (${data.case_keys.length}-case subset)` : ""}. Primary metric: ${c?.primary_metric === "ndcg@5" ? `per-case NDCG@5 (changes smaller than ±${c?.threshold} count as unchanged)` : "per-case task success"}.`}
        right={<StatusBadge status={data.status} />} />

      {isActive(data.status) && (
        <Card className="mb-5 p-5">
          <div className="mb-3 text-sm text-muted">Running both arms through the real pipeline…</div>
          <div className="flex flex-wrap gap-8">
            {(["baseline", "candidate"] as const).map((arm) => (
              <div key={arm}><div className="mb-1 text-xs" style={{ color: SERIES[arm] }}>{arm === "baseline" ? data.baseline_label : data.candidate_label}</div>
                {data.runs?.[arm] ? <Progress value={data.runs[arm]!.progress_done} total={data.runs[arm]!.progress_total} /> : <span className="text-xs text-faint">waiting</span>}</div>
            ))}
          </div>
        </Card>
      )}
      {!data.error_message && data.status === "COMPLETED" && (c?.counts.inconclusive ?? 0) > 0 && <div className="mb-5 flex items-center gap-3"><div className="flex-1"><InfoNote tone="warn">{c?.counts.inconclusive} case pair(s) are inconclusive because an execution failed (e.g. provider errors). They are excluded from every delta below.</InfoNote></div>
        <Button scope="operate" variant="secondary" onClick={async () => { await api.post(`/experiments/${id}/resume`, {}); reload(); }}>Retry infrastructure failures</Button></div>}
      {data.error_message && <div className="mb-5 flex items-start gap-3"><div className="flex-1"><ErrorBox error={{ message: data.error_message }} title="Experiment incomplete — results below are partial and must not be read as a fair comparison" /></div>
        {data.status === "FAILED" && <Button scope="operate" onClick={async () => { await api.post(`/experiments/${id}/resume`, {}); reload(); }}>Resume (keeps scored cases)</Button>}</div>}

      {c && data.mode === "agent" && (() => {
        const fail = c.cases.find((x) => x.classification === "regressed" && x.candidate?.trace_id) ?? c.cases.find((x) => x.candidate?.passed === false && x.candidate?.trace_id);
        return fail ? <div className="mb-5"><InfoNote>The candidate arm still fails <span className="font-mono">{fail.case_key}</span>. <Link className="text-accent hover:underline" href={`/autopilot?trace=${fail.candidate!.trace_id}`}>Optimize configuration with Autopilot →</Link></InfoNote></div> : null;
      })()}
      {c && <>
        <div className="mb-5 grid gap-5 lg:grid-cols-3">
          <Card className="p-5 lg:col-span-1">
            <div className="text-xs text-muted">Verdict</div>
            <div className="mt-2"><Badge tone={verdictTone} className="px-2.5 py-1 text-sm">{label(c.verdict)}</Badge></div>
            <div className="mt-4 space-y-1.5 text-sm">
              <div className="flex justify-between"><span className="text-muted">Mean per-case Δ</span><span className="tabular-nums">{signed(c.primary_delta_mean)}</span></div>
              <div className="flex justify-between"><span className="text-muted">95% bootstrap CI</span><span className="tabular-nums">{ciText}</span></div>
              <div className="flex justify-between"><span className="text-muted">Sign test p (improved vs regressed)</span><span className="tabular-nums">{c.sign_test_p === null ? "—" : c.sign_test_p.toFixed(3)}</span></div>
              <div className="flex justify-between"><span className="text-muted">Paired cases</span><span className="tabular-nums">{c.paired_cases}</span></div>
            </div>
            <div className="mt-4 grid grid-cols-4 gap-2 text-center">
              {(["improved", "regressed", "unchanged", "inconclusive"] as const).map((k) => (
                <div key={k} className="rounded-lg border border-line bg-bg/50 py-2"><div className={`text-lg font-semibold tabular-nums ${k === "improved" ? "text-ok" : k === "regressed" ? "text-bad" : k === "inconclusive" ? "text-warn" : ""}`}>{c.counts[k]}</div><div className="text-[10px] text-muted">{CLS[k].text}</div></div>
              ))}
            </div>
            <div className="mt-4"><InfoNote>A verdict is only given when the confidence interval excludes zero. “No significant difference” means the data cannot distinguish the configurations at this sample size — not that they are equal.</InfoNote></div>
          </Card>
          <Card className="lg:col-span-2">
            <CardHeader title="Retrieval quality" subtitle="Means over paired, completed cases with relevance judgements" />
            <div className="px-3 py-3">
              <PairedBars baselineLabel={data.baseline_label} candidateLabel={data.candidate_label} colors={SERIES}
                data={["ndcg@5", "mrr@10", "recall@5", "recall@10", "precision@5"].map((k) => ({ metric: k.toUpperCase().replace("@", "@"), baseline: c.metrics[k]?.baseline ?? null, candidate: c.metrics[k]?.candidate ?? null }))} />
            </div>
          </Card>
        </div>

        <Card className="mb-5">
          <CardHeader title="Side-by-side metrics" subtitle="Deltas are candidate − baseline. Green = better for that metric." />
          <div className="overflow-x-auto"><table className="w-full min-w-[640px]">
            <thead className="border-b border-line"><tr><Th>Metric</Th><Th className="text-right"><span style={{ color: SERIES.baseline }}>●</span> {data.baseline_label}</Th><Th className="text-right"><span style={{ color: SERIES.candidate }}>●</span> {data.candidate_label}</Th><Th className="text-right">Δ</Th></tr></thead>
            <tbody className="divide-y divide-line">{ROWS.map((r) => {
              const m = c.metrics[r.key];
              if (!m) return null;
              const rowLabel = r.key === "task_success_rate" && data.mode === "retrieval" ? "Hit@5 (relevant passage in top 5)" : r.label;
              const good = m.delta === null || m.delta === 0 ? null : (m.delta > 0) === (r.better === "up");
              return <tr key={r.key}><Td className="text-muted">{rowLabel}</Td><Td className="text-right tabular-nums">{r.fmt(m.baseline)}</Td><Td className="text-right tabular-nums">{r.fmt(m.candidate)}</Td>
                <Td className={`text-right tabular-nums ${good === null ? "text-muted" : good ? "text-ok" : "text-bad"}`}>{m.baseline === null && m.candidate === null ? "unknown" : r.d(m.delta)}</Td></tr>;
            })}</tbody></table></div>
        </Card>

        <Card>
          <CardHeader title="Case-level results" subtitle="Each pair links to the underlying traces of both arms"
            right={<Tabs value={filter} onChange={setFilter} tabs={[{ value: "changed", label: `Changed (${c.counts.improved + c.counts.regressed})` }, { value: "inconclusive", label: `Inconclusive (${c.counts.inconclusive})` }, { value: "all", label: "All" }]} />} />
          <div className="overflow-x-auto"><table className="w-full min-w-[900px]">
            <thead className="border-b border-line"><tr><Th>Case</Th><Th>Change</Th><Th className="text-right">Δ</Th><Th>{data.baseline_label}</Th><Th>{data.candidate_label}</Th></tr></thead>
            <tbody className="divide-y divide-line">
              {cases.length === 0 && <tr><Td colSpan={5} className="py-8 text-center text-muted">No cases in this view.</Td></tr>}
              {cases.map((x) => { const k = CLS[x.classification as keyof typeof CLS]; const I = k.icon; return (
                <tr key={x.case_key} className="align-top">
                  <Td className="max-w-[300px]"><div className="font-mono text-xs text-accent">{x.case_key}</div><div className="text-xs text-muted">{x.question}</div></Td>
                  <Td><Badge tone={k.tone}><I className="h-3 w-3" />{k.text}</Badge></Td>
                  <Td className="text-right tabular-nums">{signed(x.primary_delta)}</Td>
                  <Td className="max-w-[260px]"><Side s={x.baseline} mode={data.mode} /></Td>
                  <Td className="max-w-[260px]"><Side s={x.candidate} mode={data.mode} /></Td>
                </tr>); })}
            </tbody></table></div>
        </Card>
      </>}
    </div>
  );
}
