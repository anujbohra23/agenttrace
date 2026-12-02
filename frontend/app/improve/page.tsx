"use client";

// W3: Improve → the review workspace (review queue, diagnoses, experiments, loops). The tab is in the URL.
import Link from "next/link";
import { Suspense } from "react";
import { LoadingBlock, PageHeader } from "@/components/ui";
import { ReviewWorkspace } from "@/components/improve/Review";

export default function ImprovePage() {
  return (
    <>
      <PageHeader title="Improvements" description={<>Evaluation → diagnosis → reviewed proposal → approved experiment → measured result. A measured
        improvement, a gate verdict and release eligibility are separate results; release readiness is decided on held-out data under{" "}
        <Link className="underline" href="/release">Release readiness</Link>.</>} />
      <Suspense fallback={<LoadingBlock rows={4} />}><ReviewWorkspace /></Suspense>
    </>
  );
}
