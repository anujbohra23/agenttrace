"use client";

import type { Span } from "@/lib/api";
import { int, label, ms } from "@/lib/format";
import { Badge, IdChip, KV, Preview, StatusBadge } from "@/components/ui";
import { KindDot, kindLabel } from "./SpanTree";

export default function SpanInspector({ span }: { span: Span | null }) {
  if (!span) return <div className="p-5 text-sm text-muted">Select a span to inspect its inputs, outputs and metadata.</div>;
  const a = span.attributes ?? {};
  const { error_details, ...rest } = a as Record<string, unknown>;
  return (
    <div className="space-y-4 p-5">
      <div>
        <div className="flex items-center gap-2"><KindDot kind={span.kind} /><span className="text-xs text-muted">{kindLabel[span.kind] ?? span.kind}</span><StatusBadge status={span.status} /></div>
        <div className="mt-1.5 break-all font-mono text-sm text-fg">{span.name}</div>
        <div className="mt-1 flex items-center gap-1 text-xs text-faint">span <IdChip id={span.span_id} n={16} /></div>
      </div>
      {span.status === "ERROR" && (
        <div className="rounded-lg border border-bad/30 bg-bad/5 px-3 py-2.5">
          <div className="text-xs font-semibold text-bad">{label(span.error_category)}</div>
          <div className="mt-1 break-words text-xs text-muted">{span.error_message}</div>
          {error_details ? <Preview text={JSON.stringify(error_details)} maxH="max-h-32" /> : null}
        </div>
      )}
      <KV items={[
        ["Starts at", `+${ms(span.offset_ms, 1)}`],
        ["Duration", ms(span.duration_ms, 1)],
        ...(span.model_name ? [["Model", <span key="m" className="font-mono text-xs">{span.model_name}</span>] as [string, React.ReactNode]] : []),
        ...(span.tool_name ? [["Tool", <span key="t" className="font-mono text-xs">{span.tool_name}</span>] as [string, React.ReactNode]] : []),
        ...(span.kind === "llm" ? [["Tokens in / out", `${int(span.input_tokens)} / ${int(span.output_tokens)}`] as [string, string]] : []),
      ]} />
      {span.kind === "llm" && span.input_tokens === null && <Badge>Token counts not reported by provider (unknown, not zero)</Badge>}
      <Preview label="Input (redacted, truncated preview)" text={span.input_preview} />
      <Preview label="Output (redacted, truncated preview)" text={span.output_preview} />
      {Object.keys(rest).length > 0 && <Preview label="Attributes" text={JSON.stringify(rest)} maxH="max-h-56" />}
    </div>
  );
}
