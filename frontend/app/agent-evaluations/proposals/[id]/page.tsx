"use client";

import { use } from "react";
import { GenerationView } from "@/components/improve/GenerationView";

export default function GenerationPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <GenerationView id={id} />;
}
