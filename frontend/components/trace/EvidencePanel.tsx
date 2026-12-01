"use client";

// W1: where this trace sits in the evidence chain: its agent, the evaluation runs that recorded it and every
// server-side judgment of them, the improvement experiment that owns the evaluation, and legacy V1 links. Only what
// the API returns for this principal is shown; an evaluation it may not read is simply absent.

import { useState } from "react";
import Link from "next/link";
import { ChevronDown, ChevronRight, Link2 } from "lucide-react";
import type { TraceDetail } from "@/lib/api";
import type { Resource } from "@/lib/hooks";
import type { TraceEvaluationRun } from "@/lib/traces";
import { datetime } from "@/lib/format";
import { MeasuredBadge } from "@/components/improve/ExperimentView";
import { Prov, VerdictBadge } from "@/components/agentEvals/parts";
import { Badge, Card, CardHeader, ErrorBox, StatusBadge, Td, Th } from "@/components/ui";

function Judgment({ r }: { r: TraceEvaluationRun }) {
  const [open, setOpen] = useState(false);
  const s = r.scorings[r.scorings.length - 1];
  return (
    <li className="space-y-2 px-5 py-3" data-testid="evaluation-run">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm">
        <Link className="font-medium text-accent hover:underline" href={`/agent-evaluations/${r.evaluation.id}`}>Evaluation {r.evaluation.id.slice(0, 8)}</Link>
        <span className="text-xs text-muted">{r.run.config_name} · case <span className="font-mono">{r.run.case_id}</span> · repeat {r.run.repeat_index}</span>
        <Badge title="runner-reported execution status">{r.run.runner_status}</Badge>
        <Badge tone={r.run.verification === "verified_complete" ? "ok" : "warn"} title="server-verified evidence">{r.run.verification.replace(/_/g, " ")}</Badge>
      </div>
      {r.experiment && (
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <Link className="text-accent hover:underline" href={`/agent-evaluations/experiments/${r.experiment.id}`}>
            {r.experiment.purpose === "holdout_validation" ? "Held-out validation" : "Improvement experiment"} {r.experiment.id.slice(0, 8)}</Link>
          {r.experiment.role && <Badge tone="violet">{r.experiment.role} run</Badge>}
          <StatusBadge status={r.experiment.status} />
          {r.experiment.gate_verdict && <VerdictBadge verdict={r.experiment.gate_verdict as "PASS" | "FAIL" | "INCONCLUSIVE"} />}
          {r.experiment.measured_outcome && <MeasuredBadge outcome={r.experiment.measured_outcome as never} />}
        </div>
      )}
      {!s ? <p className="text-xs text-muted">Not scored yet.</p> : (
        <div className="text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-muted">Judgment</span><Prov kind="server" /><StatusBadge status={s.outcome} />
            {s.safety_failed && <Badge tone="bad">safety evaluator failed</Badge>}
            <span className="text-faint">suite v{s.suite.version} · {datetime(s.created_at)}{r.scorings.length > 1 ? ` · latest of ${r.scorings.length} scorings` : ""}</span>
            {s.runner_reported_passed !== null && <span className="text-faint" title="runner-reported; never used as the outcome">runner claimed {s.runner_reported_passed ? "pass" : "fail"}</span>}
          </div>
          <button type="button" aria-expanded={open} onClick={() => setOpen((v) => !v)} className="mt-1.5 inline-flex items-center gap-1 font-medium text-accent hover:underline">
            {open ? <ChevronDown className="h-3 w-3" aria-hidden /> : <ChevronRight className="h-3 w-3" aria-hidden />}{s.results.length} evaluator result{s.results.length === 1 ? "" : "s"}
          </button>
          {open && (
            <div className="mt-2 overflow-x-auto rounded-lg border border-line">
              <table className="w-full">
                <thead className="border-b border-line"><tr><Th>Evaluator</Th><Th>Kind</Th><Th>Outcome</Th><Th>Reason</Th></tr></thead>
                <tbody className="divide-y divide-line">
                  {s.results.map((x) => (
                    <tr key={x.id}><Td className="font-mono text-xs">{x.id}</Td><Td className="text-xs text-muted">{x.kind ?? "—"}</Td>
                      <Td><StatusBadge status={x.outcome} /></Td><Td className="max-w-[420px] break-words text-xs text-muted">{x.reason ?? "—"}</Td></tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </li>
  );
}

export default function EvidencePanel({ detail, runs }: { detail: TraceDetail; runs: Resource<{ items: TraceEvaluationRun[] }> }) {
  const t = detail.trace;
  return (
    <Card data-testid="evidence-panel">
      <CardHeader title={<span className="inline-flex items-center gap-2"><Link2 className="h-4 w-4 text-faint" aria-hidden />Evidence and links</span>}
        subtitle="Evaluations, judgments and experiments that reference this trace" />
      <ul className="divide-y divide-line">
        <li className="flex flex-wrap items-center gap-2 px-5 py-3 text-sm">
          <span className="text-muted">Agent</span>
          <Link className="font-mono text-accent hover:underline" href={`/agents/${encodeURIComponent(t.agent_id)}`}>{t.agent_id}</Link>
          {t.source && <span className="text-xs text-faint">source {t.source}</span>}
        </li>
        {runs.error ? <li className="px-5 py-3"><ErrorBox error={runs.error} title="Could not load evaluation runs" onRetry={runs.reload} /></li>
          : !runs.data ? <li className="px-5 py-3 text-sm text-muted">Loading evaluation runs…</li>
          : runs.data.items.length === 0 ? <li className="px-5 py-3 text-sm text-muted" data-testid="no-evaluation-runs">No evaluation run references this trace.</li>
          : runs.data.items.map((r) => <Judgment key={`${r.run.evaluation_id}-${r.run.config_name}-${r.run.case_id}-${r.run.repeat_index}`} r={r} />)}
        {(t.eval_run_id || t.experiment_id) && (
          <li className="flex flex-wrap gap-3 px-5 py-3 text-sm">
            {t.eval_run_id && <Link className="text-accent hover:underline" href={`/evaluations/${t.eval_run_id}`}>V1 evaluation run {t.eval_run_id.slice(0, 8)}</Link>}
            {t.experiment_id && <Link className="text-accent hover:underline" href={`/experiments/${t.experiment_id}`}>V1 experiment {t.experiment_id.slice(0, 8)}</Link>}
          </li>
        )}
      </ul>
    </Card>
  );
}
