"use client";

import { use } from "react";
import { LoopView } from "@/components/improve/LoopView";

export default function LoopPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <LoopView id={id} />;
}
