"use client";

// W2: Evaluate → Compare. See components/agentEvals/Comparison.tsx.
import { Suspense } from "react";
import { LoadingBlock } from "@/components/ui";
import { ComparisonWorkspace } from "@/components/agentEvals/Comparison";

export default function ComparePage() {
  return <Suspense fallback={<LoadingBlock rows={4} />}><ComparisonWorkspace /></Suspense>;
}
