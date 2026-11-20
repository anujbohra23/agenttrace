"use client";

import Link from "next/link";
import { useState } from "react";
import { useRouter } from "next/navigation";
import { Beaker, Database } from "lucide-react";
import { api, newKey, type Dataset, type EvalRun, type Page } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { ago, label, ms, num, pct } from "@/lib/format";
import { SMOKE_CASES } from "@/lib/presets";
import { Badge, Button, Card, CardHeader, Empty, ErrorBox, IdChip, InfoNote, LoadingBlock, PageHeader, Progress, Select, StatusBadge, Td, Th } from "@/components/ui";

export default function EvaluationsPage() {
  const router = useRouter();
  const datasets = useResource(() => api.get<Page<Dataset>>("/datasets"), []);
  const runs = useResource(() => api.get<Page<EvalRun>>("/eval-runs?limit=50"), [], { pollMs: 3000 });
  const [mode, setMode] = useState("retrieval");
  const [strategy, setStrategy] = useState("hybrid_rerank");
  const [subset, setSubset] = useState("all");
  const [dsId, setDsId] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const ds = datasets.data?.items.find((d) => d.dataset_id === dsId) ?? datasets.data?.items[0];

  async function start() {
    if (!ds) return;
    setBusy(true); setErr(null);
    try {
      const r = await api.post<EvalRun>("/eval-runs", {
        dataset_id: ds.dataset_id, mode, config: { retrieval_strategy: strategy },
        case_keys: subset === "smoke" && ds.name === "kestrel-qa" ? SMOKE_CASES : null,
        name: `${mode === "agent" ? "Agent" : "Retrieval"} · ${label(strategy)}${subset === "smoke" ? " · smoke subset" : ""}`,
      }, newKey("eval"));
      router.push(`/evaluations/${r.run_id}`);
    } catch (e) { setErr((e as Error).message); setBusy(false); }
  }

  return (
    <div className="mx-auto max-w-7xl">
      <PageHeader eyebrow="Evaluation" title="Score the agent on a frozen dataset"
        description="An evaluation run executes every case of a versioned dataset through the real agent (each case is a traced execution) and scores it deterministically: answer correctness, retrieval quality (Recall/Precision/MRR/NDCG@K), grounding, tool behaviour, reliability and latency." />
      <div className="grid gap-5 lg:grid-cols-[1fr_380px]">
        <div className="min-w-0 space-y-5">
          <Card>
            <CardHeader title="Datasets" subtitle="Content-hashed and frozen: a version can never change underneath an experiment" />
            {datasets.loading && !datasets.data ? <LoadingBlock rows={1} /> : datasets.data?.items.map((d) => (
              <div key={d.dataset_id} className="border-b border-line px-5 py-4 last:border-b-0">
                <div className="flex flex-wrap items-center gap-2"><Database className="h-4 w-4 text-accent" /><span className="font-medium">{d.name}</span><Badge>v{d.version}</Badge><Badge>{d.case_count} cases</Badge><span className="font-mono text-[11px] text-faint">sha256 {d.content_hash.slice(0, 12)}</span></div>
                <p className="mt-1.5 text-sm text-muted">{d.description}</p>
              </div>
            ))}
          </Card>
          <Card>
            <CardHeader title="Evaluation runs" subtitle="Including the runs created by experiments" />
            <ErrorBox error={runs.error} onRetry={runs.reload} />
            {runs.loading && !runs.data ? <LoadingBlock rows={4} /> : runs.data?.items.length === 0 ? (
              <Empty title="No evaluation runs yet" icon={<Beaker className="h-6 w-6" />}>Start one with the form — a retrieval run over all 46 cases takes seconds.</Empty>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[720px]">
                  <thead className="border-b border-line"><tr><Th>Run</Th><Th>Status</Th><Th>Mode</Th><Th className="text-right">Success</Th><Th className="text-right">NDCG@5</Th><Th className="text-right">MRR@10</Th><Th className="text-right">p50 latency</Th><Th>Created</Th></tr></thead>
                  <tbody className="divide-y divide-line">
                    {runs.data?.items.map((r) => (
                      <tr key={r.run_id} className="hover:bg-panel-2/60">
                        <Td><Link href={`/evaluations/${r.run_id}`} className="font-medium hover:text-accent">{r.name}</Link><div className="flex items-center gap-1.5"><IdChip id={r.run_id} />{r.experiment_id && <Badge>{r.arm}</Badge>}</div></Td>
                        <Td>{r.status === "RUNNING" ? <Progress value={r.progress_done} total={r.progress_total} /> : <StatusBadge status={r.status} />}</Td>
                        <Td className="text-muted">{r.mode === "agent" ? "Full agent" : "Retrieval only"}</Td>
                        <Td className="text-right tabular-nums">{pct(r.aggregate?.task_success_rate, 1)}</Td>
                        <Td className="text-right tabular-nums">{num(r.aggregate?.retrieval["ndcg@5"])}</Td>
                        <Td className="text-right tabular-nums">{num(r.aggregate?.retrieval["mrr@10"])}</Td>
                        <Td className="text-right tabular-nums">{ms(r.aggregate?.latency_ms.p50)}</Td>
                        <Td className="text-xs text-muted">{ago(r.created_at)}</Td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        </div>
        <Card className="self-start">
          <CardHeader title="Start an evaluation run" />
          <div className="space-y-4 px-5 py-4">
            <Select label="Dataset" value={ds?.dataset_id ?? ""} onChange={setDsId}
              options={(datasets.data?.items ?? []).map((d) => ({ value: d.dataset_id, label: `${d.name} v${d.version}` }))} />
            <Select label="Mode" value={mode} onChange={setMode} options={[
              { value: "retrieval", label: "Retrieval only — fast, no LLM" }, { value: "agent", label: "Full agent — real LLM, slow" }]} />
            <Select label="Retrieval strategy" value={strategy} onChange={setStrategy} options={[
              { value: "bm25", label: "BM25 (lexical)" }, { value: "dense", label: "Dense (MiniLM)" },
              { value: "hybrid", label: "Hybrid (RRF)" }, { value: "hybrid_rerank", label: "Hybrid + cross-encoder rerank" }]} />
            <Select label="Cases" value={subset} onChange={setSubset} options={[
              { value: "all", label: `All ${ds?.case_count ?? ""} cases` }, ...(ds?.name === "kestrel-qa" ? [{ value: "smoke", label: `Smoke subset (${SMOKE_CASES.length} cases, one per type)` }] : [])]} />
            {mode === "agent" && <InfoNote tone="warn">Full-agent runs make ~3 local LLM calls per case (≈30 s each on a 7B model). The smoke subset takes ≈4 minutes; all cases ≈25 minutes.</InfoNote>}
            <Button scope="operate" onClick={start} disabled={busy || !ds} className="w-full"><Beaker className="h-4 w-4" />{busy ? "Starting…" : "Start run"}</Button>
            <ErrorBox error={err ? { message: err } : null} />
          </div>
        </Card>
      </div>
    </div>
  );
}
