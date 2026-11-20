"use client";

import Link from "next/link";
import { useState } from "react";
import { FlaskRound } from "lucide-react";
import { api, type ApiError, type ReplayResultT, type ReplaySpecT } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { Badge, Button, Card, CardHeader, ErrorBox, InfoNote, Select } from "@/components/ui";

const show = (v: unknown) => (typeof v === "object" ? JSON.stringify(v) : String(v));

export default function ReplayLab({ traceId, agentId, config }: { traceId: string; agentId: string; config: Record<string, unknown> }) {
  const spec = useResource(() => api.get<ReplaySpecT>(`/v3/agents/${agentId}/replay-spec`), [agentId]);
  const [stage, setStage] = useState("");
  const [over, setOver] = useState<Record<string, string>>({});
  const [res, setRes] = useState<ReplayResultT | null>(null);
  const [err, setErr] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  if (!spec.data || agentId === "research_agent") return null;
  if (!spec.data.available) return (
    <Card className="p-4 text-xs text-muted"><b className="text-fg">Replay unavailable.</b> {spec.data.reason}. Observation and policy checks still work on recorded evidence.</Card>);
  const knobs = spec.data.knobs ?? {};
  async function go() {
    setBusy(true); setErr(null);
    const overrides = Object.fromEntries(Object.entries(over).filter(([, v]) => v !== "").map(([k, v]) => [k, JSON.parse(v)]));
    try { setRes(await api.post<ReplayResultT>(`/v3/traces/${traceId}/replay`, { overrides, from_stage: stage || null })); }
    catch (e) { setErr(e as ApiError); } finally { setBusy(false); }
  }
  return (
    <Card>
      <CardHeader title={<span className="flex items-center gap-2"><FlaskRound className="h-4 w-4 text-accent" />Replay lab</span>}
        subtitle="Re-execute in a fresh sandbox. Changing a knob invalidates its stage's checkpoint and everything downstream." />
      <div className="space-y-3 px-5 py-4 text-sm">
        <ErrorBox error={err} />
        <div className="grid gap-2 sm:grid-cols-2">
          {(spec.data.stages?.length ?? 0) > 1 && <Select label="Start from stage" value={stage} onChange={setStage}
            options={[{ value: "", label: "earliest affected (automatic)" }, ...(spec.data.stages ?? []).map((s) => ({ value: s, label: s }))]} />}
          {Object.entries(knobs).map(([k, vals]) => (
            <Select key={k} label={`${k} (now ${show(config[k])})`} value={over[k] ?? ""} onChange={(v) => setOver((o) => ({ ...o, [k]: v }))}
              options={[{ value: "", label: "unchanged" }, ...vals.filter((v) => v !== config[k]).map((v) => ({ value: JSON.stringify(v), label: show(v) }))]} />))}
        </div>
        <Button scope="operate" onClick={go} disabled={busy}>{busy ? "Replaying…" : "Replay in sandbox"}</Button>
        {res && <div className="space-y-2 rounded-lg border border-line bg-bg/50 p-3 text-xs">
          <div className="flex flex-wrap gap-1.5">{res.plan.reused.map((s) => <Badge key={s} tone="ok">reused {s}</Badge>)}{res.plan.invalidated.map((s) => <Badge key={s} tone="warn">re-run {s}</Badge>)}<Badge tone="violet">{res.environment}</Badge></div>
          {res.plan.reasons.map((r) => <div key={r} className="text-muted">{r}</div>)}
          <div className="grid gap-2 sm:grid-cols-2">
            <div><div className="font-semibold text-faint">Original</div><Outcome o={res.original_outcome} /></div>
            <div><div className="font-semibold text-faint">Replay</div><Outcome o={res.replay_outcome} /></div>
          </div>
          {res.notes.map((n) => <div key={n} className="text-faint">{n}</div>)}
          <Link href={`/runs/${res.replay_trace_id}`} className="text-accent hover:underline">Open replay trace →</Link>
        </div>}
        <InfoNote>Replays never touch live services: refunds run against a new simulator environment built from the same frozen fixture.</InfoNote>
      </div>
    </Card>
  );
}

function Outcome({ o }: { o: Record<string, unknown> | null }) {
  if (!o) return <div className="text-faint">not recorded</div>;
  return <div><Badge tone={o.correct ? "ok" : "bad"}>{o.correct ? "correct" : "incorrect"}</Badge>
    <div className="mt-1 font-mono text-[11px] text-muted">{Object.entries(o).filter(([k]) => !["correct", "graded_from", "root", "expected"].includes(k)).map(([k, v]) => `${k}=${show(v)}`).join("  ")}</div></div>;
}
