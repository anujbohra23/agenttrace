"use client";

import { use } from "react";
import { ExperimentView } from "@/components/improve/ExperimentView";

export default function ExperimentPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <ExperimentView id={id} />;
}
