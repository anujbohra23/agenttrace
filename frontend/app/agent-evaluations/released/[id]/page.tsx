"use client";

import { use } from "react";
import { SignalsView } from "@/components/improve/ReleaseViews";

export default function SignalsPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <SignalsView id={id} />;
}
