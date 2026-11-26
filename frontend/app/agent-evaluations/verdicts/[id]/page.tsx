"use client";

import { use } from "react";
import { VerdictDetail } from "@/components/agentEvals/VerdictDetail";

export default function VerdictPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <VerdictDetail id={id} />;
}
