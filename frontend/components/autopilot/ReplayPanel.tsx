"use client";

import Link from "next/link";
import { useState } from "react";
import { useRouter } from "next/navigation";
import { History, Wand2 } from "lucide-react";
import { api, newKey, type ReplayRecord } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { Button, ButtonLink, Card, CardHeader, ErrorBox, Select } from "@/components/ui";

const PRESETS: { value: string; label: string; overrides: Record<string, unknown>; synthesisOnly: boolean }[] = [
  { value: "reproduce", label: "Re-run unchanged (reproduce)", overrides: {}, synthesisOnly: false },
  { value: "enumerate", label: "Add instruction: name specific listed items", overrides: { synthesis_instructions: ["enumerate_specifics"] }, synthesisOnly: true },
  { value: "complete", label: "Add instruction: answer every part", overrides: { synthesis_instructions: ["complete_all_parts"] }, synthesisOnly: true },
  { value: "citefmt", label: "Add instruction: citation id format", overrides: { synthesis_instructions: ["citation_format"] }, synthesisOnly: true },
  { value: "abstain", label: "Add instruction: strict abstention", overrides: { synthesis_instructions: ["strict_abstention"] }, synthesisOnly: true },
  { value: "rerank", label: "Retrieval: hybrid + rerank", overrides: { retrieval_strategy: "hybrid_rerank" }, synthesisOnly: false },
  { value: "bm25", label: "Retrieval: BM25", overrides: { retrieval_strategy: "bm25" }, synthesisOnly: false },
];

interface Recon { replay_support: { full: boolean; stage_synthesis: boolean }; missing: string[]; config: { synthesis_instructions?: string[] } }

export default function ReplayPanel({ traceId, failed }: { traceId: string; failed: boolean }) {
  const router = useRouter();
  const recon = useResource(() => api.get<Recon>(`/traces/${traceId}/reconstruction`), [traceId]);
  const [preset, setPreset] = useState("enumerate");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  if (recon.error) return null; // agent without a replay contract
  const p = PRESETS.find((x) => x.value === preset)!;
  const stage = p.synthesisOnly && !!recon.data?.replay_support.stage_synthesis;
  async function go(mode: string) {
    setBusy(true); setErr(null);
    try {
      const base = recon.data?.config.synthesis_instructions ?? [];
      const ov = { ...p.overrides };
      if (Array.isArray(ov.synthesis_instructions)) ov.synthesis_instructions = [...new Set([...base, ...(ov.synthesis_instructions as string[])])];
      const r = await api.post<ReplayRecord>("/replays", { trace_id: traceId, mode, config_overrides: mode === "reconstruction" ? {} : ov }, newKey("rp"));
      router.push(`/autopilot/replays/${r.replay_id}`);
    } catch (e) { setErr((e as Error).message); setBusy(false); }
  }
  return (
    <Card>
      <CardHeader title="Replay & improve" subtitle="Reconstruct this run, or execute a counterfactual with one change" />
      <div className="space-y-3 px-5 py-4 text-sm">
        {failed && <ButtonLink href={`/autopilot?trace=${traceId}`} variant="primary"><Wand2 className="h-4 w-4" />Investigate &amp; Improve</ButtonLink>}
        <Button scope="operate" variant="secondary" size="sm" onClick={() => go("reconstruction")} disabled={busy}><History className="h-3.5 w-3.5" />Reconstruct (no model calls)</Button>
        <Select label="Counterfactual change" value={preset} onChange={setPreset} options={PRESETS.map((x) => ({ value: x.value, label: x.label }))} />
        <p className="text-xs text-muted">{stage ? "Stage-scoped replay: reuses this run's checkpointed evidence and re-runs only synthesis + verification." : p.synthesisOnly ? "Full replay: this run has no pre-synthesis checkpoint (recorded before v1.2.0)." : "Full replay of the whole agent."}</p>
        <Button scope="operate" size="sm" onClick={() => go(stage ? "stage_synthesis" : "full")} disabled={busy || !recon.data}>Run counterfactual</Button>
        <ErrorBox error={err ? { message: err } : null} title="Replay refused" />
        <p className="text-[11px] text-faint">One replay is a single comparison, not proof of improvement. <Link href="/autopilot" className="text-accent hover:underline">Autopilot</Link> tests changes across many cases.</p>
      </div>
    </Card>
  );
}
