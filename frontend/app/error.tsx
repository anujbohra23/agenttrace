"use client";

// W0: the standard error state for an unexpected rendering error. The error's message is shown as text only.
import { useEffect } from "react";
import { ErrorBox } from "@/components/ui";

export default function RouteError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  useEffect(() => { console.error(error); }, [error]);
  return (
    <div className="py-10">
      <h1 className="sr-only">Something went wrong</h1>
      <ErrorBox title="This page failed to render" error={{ message: error.digest ? `Reference ${error.digest}` : error.message }} onRetry={reset} />
    </div>
  );
}
