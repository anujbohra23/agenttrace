"use client";

import { use } from "react";
import { EvaluationDetail } from "@/components/agentEvals/EvaluationDetail";

export default function AgentEvaluationPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <EvaluationDetail id={id} />;
}
