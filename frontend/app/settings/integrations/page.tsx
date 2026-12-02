"use client";

// W5: Settings → Integrations. See components/settings/Integrations.tsx.
import { Suspense } from "react";
import { LoadingBlock, PageHeader } from "@/components/ui";
import { Integrations } from "@/components/settings/Integrations";

export default function IntegrationsPage() {
  return (<><PageHeader title="Integrations" description="Connect Python, LangGraph and HTTP agents and the evaluation runner; keys, settings and troubleshooting." />
    <Suspense fallback={<LoadingBlock rows={4} />}><Integrations /></Suspense></>);
}
