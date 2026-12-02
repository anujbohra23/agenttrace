"use client";

// W4: Release → readiness: release proposals, held-out validation decisions, review provenance and recorded releases.
import { Suspense } from "react";
import { LoadingBlock, PageHeader } from "@/components/ui";
import { ReleaseWorkspace } from "@/components/release/ReleaseWorkspace";

export default function ReleasePage() {
  return (
    <>
      <PageHeader title="Release readiness" description="Held-out validation decisions, release proposals, who reviewed them, and whether anyone recorded applying them." />
      <Suspense fallback={<LoadingBlock rows={4} />}><ReleaseWorkspace /></Suspense>
    </>
  );
}
