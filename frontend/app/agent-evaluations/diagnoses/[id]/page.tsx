"use client";

import { use } from "react";
import { DiagnosisView } from "@/components/improve/DiagnosisView";

export default function DiagnosisPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <DiagnosisView id={id} />;
}
