"use client";

// I4: start an optimization loop from a completed experiment, or open the loops already seeded from it.

import Link from "next/link";
import { useState } from "react";
import { Button, Card, CardHeader, ErrorBox } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { loopsApi, stopReasonText, LOOP_CAPS, type LoopBudget, type LoopListItem } from "@/lib/improve";
import { ago } from "@/lib/format";
import { useResource } from "@/lib/hooks";
import { MODEL_OFF_REASON, modelFeatures, useAuth } from "@/lib/auth";

/** On a completed experiment that is not itself part of a loop: start a loop seeded from it, or open its loops. */
export function LoopStart({ seedId, canSeed }: { seedId: string; canSeed: boolean }) {
  const list = useResource(() => loopsApi.bySeed(seedId), [seedId]);
  const [budget, setBudget] = useState<Pick<LoopBudget, "max_iterations" | "max_candidates_per_iteration" | "max_experiments">>(
    { max_iterations: 2, max_candidates_per_iteration: 2, max_experiments: 4 });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const [started, setStarted] = useState<string | null>(null);
  const modelsOn = modelFeatures(useAuth().me);
  const start = async () => {
    setBusy(true); setError(null);
    try {
      const l = await loopsApi.start({ seed_experiment_id: seedId, budget, idempotency_key: `ui-${seedId}-${Date.now()}` });
      setStarted(l.id); list.reload();
    } catch (err) { setError(err as ApiError); } finally { setBusy(false); }
  };
  const items: LoopListItem[] = list.data?.items ?? [];
  const field = (k: keyof typeof budget, label: string) => (
    <label className="flex items-center gap-2 text-xs">{label}
      <input type="number" min={1} max={LOOP_CAPS[k]} value={budget[k]} aria-label={label}
        className="w-16 rounded border border-line bg-bg px-1 py-0.5"
        onChange={(e) => setBudget({ ...budget, [k]: Math.max(1, Math.min(LOOP_CAPS[k], Number(e.target.value) || 1)) })} />
      <span className="text-muted">max {LOOP_CAPS[k]}</span></label>);
  return (
    <Card data-testid="loop-start">
      <CardHeader title="Optimization loop" subtitle="Generate the next candidates from this experiment's measured results" />
      <div className="space-y-3 px-4 pb-4 text-sm">
        {items.length > 0 && <ul className="space-y-1 text-xs">{items.map((i) => <li key={i.id}>
          <Link className="underline" href={`/agent-evaluations/loops/${i.id}`}>Loop {i.id.slice(0, 12)}</Link> · {i.status.toLowerCase()}
          {i.stop_reason && ` (${stopReasonText(i.stop_reason)})`} {i.created_at && ago(i.created_at)}</li>)}</ul>}
        {canSeed ? <>
          <p className="text-xs text-muted">Starting a loop runs one candidate generation (a bounded number of model calls) and
            proposes up to the chosen number of candidates. It approves nothing and runs no agent.</p>
          <div className="flex flex-wrap gap-4">{field("max_iterations", "Iterations")}{field("max_candidates_per_iteration", "Candidates per iteration")}
            {field("max_experiments", "Experiments")}</div>
          <Button scope="operate" size="sm" disabled={busy || !modelsOn} title={modelsOn ? undefined : MODEL_OFF_REASON}
            onClick={start}>Start optimization loop</Button>
          {!modelsOn && <p className="text-xs text-warn" data-testid="model-off">{MODEL_OFF_REASON}.</p>}
          {started && <p className="text-xs">Started: <Link className="underline" href={`/agent-evaluations/loops/${started}`}>open loop {started.slice(0, 12)}</Link></p>}
        </> : <p className="text-xs text-muted">A loop can start once this experiment has completed with a measurement.</p>}
        {error && <ErrorBox error={error} title="Loop not started" />}
      </div>
    </Card>);
}
