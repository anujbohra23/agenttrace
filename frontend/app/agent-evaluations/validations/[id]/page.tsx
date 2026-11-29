"use client";

import { use } from "react";
import { ValidationView } from "@/components/improve/ReleaseViews";

export default function ValidationPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  return <ValidationView id={id} />;
}
