"use client";

import { use } from "react";
import { ReleaseView } from "@/components/improve/ReleaseViews";

export default function ReleasePage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <ReleaseView id={id} />;
}
