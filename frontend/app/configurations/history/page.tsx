"use client";

// W4: Configure → Configuration history (runner and SDK agents). See components/release/ConfigHistory.tsx.
import { Suspense } from "react";
import { LoadingBlock, PageHeader } from "@/components/ui";
import { ConfigHistory } from "@/components/release/ConfigHistory";

export default function ConfigHistoryPage() {
  return (
    <>
      <PageHeader title="Configuration history" description="Every configuration an agent was evaluated, proposed, compared or released with, by content hash, with recorded lineage and setting changes." />
      <Suspense fallback={<LoadingBlock rows={4} />}><ConfigHistory /></Suspense>
    </>
  );
}
