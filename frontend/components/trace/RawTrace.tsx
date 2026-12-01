"use client";

// W1: the trace exactly as the API returned it (already redacted and truncated server-side), for debugging. Rendered
// only when opened, as plain text, and capped so a very large trace cannot freeze the page.

import { useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import type { TraceDetail } from "@/lib/api";
import { Card } from "@/components/ui";

export const RAW_LIMIT = 200_000;

export function rawText(d: TraceDetail): { text: string; omitted: number } {
  const full = JSON.stringify(d, null, 2);
  return full.length > RAW_LIMIT ? { text: full.slice(0, RAW_LIMIT), omitted: full.length - RAW_LIMIT } : { text: full, omitted: 0 };
}

export default function RawTrace({ detail }: { detail: TraceDetail }) {
  const [open, setOpen] = useState(false);
  const raw = open ? rawText(detail) : null;
  return (
    <Card>
      <button type="button" aria-expanded={open} onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-2 px-5 py-3.5 text-left text-sm font-semibold text-fg">
        {open ? <ChevronDown className="h-4 w-4 text-faint" aria-hidden /> : <ChevronRight className="h-4 w-4 text-faint" aria-hidden />}
        Raw trace <span className="font-normal text-muted">(as returned by the API: redacted and truncated by the server)</span>
      </button>
      {raw && (
        <div className="border-t border-line px-5 py-4" data-untrusted="true">
          {raw.omitted > 0 && <p className="mb-2 text-xs text-warn">Showing the first {RAW_LIMIT.toLocaleString()} characters; {raw.omitted.toLocaleString()} more are not shown.</p>}
          <pre className="prose-preview max-h-[480px] overflow-auto rounded-lg border border-line bg-bg px-3 py-2 font-mono text-[11px] leading-relaxed text-muted">{raw.text}</pre>
        </div>
      )}
    </Card>
  );
}
