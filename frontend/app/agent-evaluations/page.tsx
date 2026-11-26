"use client";

// E7: evaluations of external agents, their server-side verdicts, and the evaluator suites and gates behind them.

import { Suspense } from "react";
import { PageHeader } from "@/components/ui";
import { EvaluationList } from "@/components/agentEvals/EvaluationList";

export default function AgentEvaluationsPage() {
  return (
    <>
      <PageHeader title="Agent evaluations" description="Runs of external agents on versioned datasets, scored and gated by AgentTrace. Server-computed results are labelled; runner- and agent-reported values never count as scores." />
      <Suspense fallback={null}><EvaluationList /></Suspense>
    </>
  );
}
