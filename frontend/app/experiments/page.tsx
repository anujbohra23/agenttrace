"use client";

import Link from "next/link";
import { useState } from "react";
import { useRouter } from "next/navigation";
import { FlaskConical } from "lucide-react";
import { api, newKey, type Dataset, type Experiment, type Page } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { ago, label, signed } from "@/lib/format";
import { SMOKE_CASES } from "@/lib/presets";
import { Badge, Button, Card, CardHeader, Empty, ErrorBox, InfoNote, LoadingBlock, PageHeader, Select, StatusBadge, Td, Th } from "@/components/ui";

interface Preset { id: string; name: string; mode: "retrieval" | "agent"; b: Record<string, unknown>; c: Record<string, unknown>; bl: string; cl: string; subset?: string[]; note: string }
const PRESETS: Preset[] = [
  { id: "bm25-vs-hr", name: "BM25 vs hybrid + rerank (retrieval)", mode: "retrieval", b: { retrieval_strategy: "bm25" }, c: { retrieval_strategy: "hybrid_rerank" }, bl: "BM25", cl: "Hybrid + rerank", note: "All cases, no LLM. Seconds." },
  { id: "dense-vs-hybrid", name: "Dense vs hybrid RRF (retrieval)", mode: "retrieval", b: { retrieval_strategy: "dense" }, c: { retrieval_strategy: "hybrid" }, bl: "Dense", cl: "Hybrid", note: "All cases, no LLM. Seconds." },
  { id: "hybrid-vs-rerank", name: "Hybrid vs hybrid + rerank (retrieval)", mode: "retrieval", b: { retrieval_strategy: "hybrid" }, c: { retrieval_strategy: "hybrid_rerank" }, bl: "Hybrid", cl: "Hybrid + rerank", note: "Isolates the cross-encoder's contribution." },
  { id: "agent-bm25-vs-hr", name: "Agent: BM25 vs hybrid + rerank", mode: "agent", b: { retrieval_strategy: "bm25" }, c: { retrieval_strategy: "hybrid_rerank" }, bl: "BM25 agent", cl: "Hybrid+rerank agent", subset: SMOKE_CASES, note: `End-to-end with the LLM on ${SMOKE_CASES.length} cases (~8 min).` },
  { id: "agent-prompt", name: "Agent: prompt v1 vs v2", mode: "agent", b: { prompt_variant: "v1" }, c: { prompt_variant: "v2" }, bl: "Prompt v1", cl: "Prompt v2", subset: SMOKE_CASES, note: `v2 adds conflict-resolution rules. ${SMOKE_CASES.length} cases (~8 min).` },
];

export default function ExperimentsPage() {
  const router = useRouter();
  const exps = useResource(() => api.get<Page<Experiment>>("/experiments"), [], { pollMs: 4000 });
  const datasets = useResource(() => api.get<Page<Dataset>>("/datasets"), []);
  const [preset, setPreset] = useState(PRESETS[0].id);
  const [dsId, setDsId] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const p = PRESETS.find((x) => x.id === preset)!;

  async function start() {
    const ds = datasets.data?.items.find((d) => d.dataset_id === dsId) ?? datasets.data?.items[0];
    if (!ds) return;
    setBusy(true); setErr(null);
    try {
      const e = await api.post<Experiment>("/experiments", { name: p.name, dataset_id: ds.dataset_id, mode: p.mode, baseline_config: p.b,
        candidate_config: p.c, baseline_label: p.bl, candidate_label: p.cl, case_keys: ds.name === "kestrel-qa" ? p.subset ?? null : null }, newKey("exp"));
      router.push(`/experiments/${e.experiment_id}`);
    } catch (e) { setErr((e as Error).message); setBusy(false); }
  }

  return (
    <div className="mx-auto max-w-7xl">
      <PageHeader eyebrow="Experiments" title="Did the change actually help?"
        description="An experiment runs a baseline and a candidate configuration on the same frozen dataset, then compares them case by case. Failed or incomplete pairs are reported as inconclusive, never as ties, and every delta carries a bootstrap confidence interval." />
      <div className="grid gap-5 lg:grid-cols-[1fr_380px]">
        <Card className="min-w-0">
          <CardHeader title="Experiments" />
          <ErrorBox error={exps.error} onRetry={exps.reload} />
          {exps.loading && !exps.data ? <LoadingBlock rows={4} /> : exps.data?.items.length === 0 ? (
            <Empty title="No experiments yet" icon={<FlaskConical className="h-6 w-6" />}>Pick a preset and start one — retrieval experiments finish in seconds.</Empty>
          ) : (
            <div className="overflow-x-auto"><table className="w-full min-w-[700px]">
              <thead className="border-b border-line"><tr><Th>Experiment</Th><Th>Status</Th><Th>Verdict</Th><Th className="text-right">Primary Δ</Th><Th>Improved / regressed</Th><Th>Created</Th></tr></thead>
              <tbody className="divide-y divide-line">{exps.data?.items.map((e) => (
                <tr key={e.experiment_id} className="hover:bg-panel-2/60">
                  <Td><Link href={`/experiments/${e.experiment_id}`} className="font-medium hover:text-accent">{e.name}</Link><div className="text-xs text-muted">{e.baseline_label} → {e.candidate_label} · {e.mode === "agent" ? "full agent" : "retrieval"}</div></Td>
                  <Td><StatusBadge status={e.status} /></Td>
                  <Td>{e.summary?.verdict ? <Badge tone={e.summary.verdict === "candidate_better" ? "ok" : e.summary.verdict === "baseline_better" ? "bad" : "neutral"}>{label(e.summary.verdict)}</Badge> : "—"}</Td>
                  <Td className="text-right tabular-nums">{e.summary ? `${signed(e.summary.primary_delta_mean)} ${e.summary.primary_metric === "ndcg@5" ? "NDCG@5" : "success"}` : "—"}</Td>
                  <Td className="text-xs">{e.summary ? <><span className="text-ok">{e.summary.counts.improved}↑</span> <span className="text-bad">{e.summary.counts.regressed}↓</span> <span className="text-muted">{e.summary.counts.unchanged}=</span> {e.summary.counts.inconclusive > 0 && <span className="text-warn">{e.summary.counts.inconclusive}?</span>}</> : "—"}</Td>
                  <Td className="text-xs text-muted">{ago(e.created_at)}</Td>
                </tr>))}
              </tbody></table></div>
          )}
        </Card>
        <Card className="self-start">
          <CardHeader title="New experiment" />
          <div className="space-y-4 px-5 py-4">
            <Select label="Preset" value={preset} onChange={setPreset} options={PRESETS.map((x) => ({ value: x.id, label: x.name }))} />
            <Select label="Frozen dataset (both arms)" value={dsId || datasets.data?.items[0]?.dataset_id || ""} onChange={setDsId}
              options={(datasets.data?.items ?? []).map((d) => ({ value: d.dataset_id, label: `${d.name} v${d.version} · ${d.case_count} cases` }))} />
            <div className="grid grid-cols-2 gap-2 text-xs">
              <div className="rounded-lg border border-line bg-bg/50 p-2.5"><div className="mb-1 font-medium text-[#3987e5]">Baseline · {p.bl}</div><pre className="font-mono text-[11px] text-muted">{JSON.stringify(p.b, null, 1)}</pre></div>
              <div className="rounded-lg border border-line bg-bg/50 p-2.5"><div className="mb-1 font-medium text-[#d95926]">Candidate · {p.cl}</div><pre className="font-mono text-[11px] text-muted">{JSON.stringify(p.c, null, 1)}</pre></div>
            </div>
            <InfoNote tone={p.mode === "agent" ? "warn" : "info"}>{p.note} Both arms run on the same frozen dataset; all other settings stay at their defaults. Try the paraphrase dataset to see how strategies cope with vocabulary mismatch.</InfoNote>
            <Button scope="operate" onClick={start} disabled={busy || !datasets.data} className="w-full"><FlaskConical className="h-4 w-4" />{busy ? "Starting…" : "Run experiment"}</Button>
            <ErrorBox error={err ? { message: err } : null} />
          </div>
        </Card>
      </div>
    </div>
  );
}
