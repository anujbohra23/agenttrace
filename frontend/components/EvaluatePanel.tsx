"use client";

import { useState } from "react";
import { Beaker } from "lucide-react";
import { api, type EvalOutcome } from "@/lib/api";
import { label, ms, num } from "@/lib/format";
import { Badge, Button, Card, CardHeader, ErrorBox, KV, OutcomeBadge } from "@/components/ui";

interface AdhocEval {
  matched_case: { case_key: string; expected_answer: string | null } | null; note?: string;
  passed: boolean | null; correctness: string | null; failure_category: string | null;
  metrics: { retrieval?: Record<string, number | null>; tools?: Record<string, number>; grounding?: Record<string, unknown>; performance?: Record<string, number | null> };
}

export default function EvaluatePanel({ executionId, evaluation }: { executionId: string; evaluation: EvalOutcome | null }) {
  const [res, setRes] = useState<AdhocEval | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function run() {
    setBusy(true); setErr(null);
    try { setRes(await api.post<AdhocEval>(`/executions/${executionId}/evaluate`, {})); }
    catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }
  return (
    <Card>
      <CardHeader title="Evaluation" subtitle="Deterministic scoring against the frozen dataset" right={!evaluation && <Button scope="operate" size="sm" onClick={run} disabled={busy}><Beaker className="h-3.5 w-3.5" />{busy ? "Scoring…" : "Evaluate run"}</Button>} />
      <div className="space-y-3 px-5 py-4 text-sm">
        {evaluation && <div className="flex items-center justify-between"><span className="text-muted">Case <span className="font-mono text-xs text-fg">{evaluation.case_key}</span></span><OutcomeBadge passed={evaluation.passed} correctness={evaluation.correctness} /></div>}
        {evaluation?.failure_category && <div className="text-xs text-muted">Failure category: <span className="text-bad">{label(evaluation.failure_category)}</span></div>}
        {!evaluation && !res && <p className="text-xs text-muted">Scores this run against the dataset case with the same question (if any), plus tool, grounding and latency checks.</p>}
        <ErrorBox error={err ? { message: err } : null} />
        {res && <>
          {res.matched_case ? <div className="flex items-center justify-between"><span className="text-muted">Matched case <span className="font-mono text-xs text-fg">{res.matched_case.case_key}</span></span><OutcomeBadge passed={res.passed} correctness={res.correctness} /></div>
            : <Badge>No dataset case for this question</Badge>}
          {res.note && <p className="text-xs text-muted">{res.note}</p>}
          {res.matched_case?.expected_answer && <p className="text-xs text-muted"><span className="text-faint">Expected: </span>{res.matched_case.expected_answer}</p>}
          <KV items={[
            ["Failure category", res.failure_category ? <span key="f" className="text-bad">{label(res.failure_category)}</span> : "none"],
            ["NDCG@5 / Recall@10", `${num(res.metrics.retrieval?.["ndcg@5"] as number)} / ${num(res.metrics.retrieval?.["recall@10"] as number)}`],
            ["Grounding", label(res.metrics.grounding?.verdict as string)],
            ["Tool calls (failures)", `${res.metrics.tools?.tool_calls ?? 0} (${res.metrics.tools?.tool_failures ?? 0})`],
            ["Retrieval / LLM time", `${ms(res.metrics.performance?.retrieval_latency_ms)} / ${ms(res.metrics.performance?.llm_latency_ms)}`],
          ]} />
        </>}
      </div>
    </Card>
  );
}
