"use client";

// Trace rows. W1: each row has a real link (keyboard and screen readers), names the agent and the source that sent it,
// shows absolute start times on hover, and becomes a stacked list on narrow screens instead of a sideways table (one layout in the DOM at a time).
// Previews are untrusted agent content: rendered as text only, never as links or HTML.

import Link from "next/link";
import { useRouter } from "next/navigation";
import { AlertTriangle } from "lucide-react";
import type { TraceSummary } from "@/lib/api";
import { ago, datetime, label, ms } from "@/lib/format";
import { useMediaQuery } from "@/lib/hooks";
import { Badge, IdChip, OutcomeBadge, StatusBadge, SyntheticBadge, Td, Th } from "@/components/ui";

function title(t: TraceSummary): string {
  return t.input_preview || `${t.name || "trace"} · no recorded input`;
}

function Problems({ t }: { t: TraceSummary }) {
  return (
    <>
      {t.error_category && <span className="text-[11px] text-bad">{label(t.error_category)}</span>}
      {!t.error_category && t.error_span_count > 0 && <span className="inline-flex items-center gap-1 text-[11px] text-warn"><AlertTriangle className="h-3 w-3" aria-hidden />{t.error_span_count} error span{t.error_span_count > 1 ? "s" : ""}</span>}
      {t.telemetry_status === "incomplete" && <span className="text-[11px] text-warn" title="AD-16: known telemetry gaps; PASS findings become UNKNOWN">telemetry incomplete</span>}
    </>
  );
}

function Tags({ t }: { t: TraceSummary }) {
  return (
    <>
      <SyntheticBadge fault={t.synthetic_fault} />
      {t.experiment_id && <Badge>experiment</Badge>}
      {!t.experiment_id && t.eval_run_id && <Badge>eval run</Badge>}
      {t.config_version && <Badge title={`config: ${t.config_version.basis}`}>{t.config_version.label}</Badge>}
      {t.environment && !["legacy_unknown", "live", "unknown"].includes(t.environment) && <Badge tone={t.environment === "sandbox" || t.environment === "replay" ? "violet" : "info"}>{t.environment}</Badge>}
    </>
  );
}

export default function TraceTable({ traces, compact = false }: { traces: TraceSummary[]; compact?: boolean }) {
  const router = useRouter();
  const narrow = useMediaQuery("(max-width: 767px)");
  if (narrow) return (
      <ul className="divide-y divide-line" aria-label="Traces">
        {traces.map((t) => (
          <li key={t.trace_id} className="px-4 py-3">
            <Link href={`/runs/${t.trace_id}`} className="block min-w-0 hover:text-accent">
              <div className="line-clamp-2 break-words text-sm text-fg">{title(t)}</div>
            </Link>
            <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[11px] text-muted">
              <StatusBadge status={t.status} />
              <span>{t.agent_id}</span>{t.source && <span className="text-faint">· {t.source}</span>}
              <span>· {ms(t.duration_ms)}</span>
              <span title={datetime(t.started_at)}>· {ago(t.started_at)}</span>
              {t.evaluation && <OutcomeBadge passed={t.evaluation.passed} correctness={t.evaluation.correctness} />}
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-1.5"><Tags t={t} /><Problems t={t} /></div>
          </li>
        ))}
      </ul>
  );
  return (
      <div className="overflow-x-auto">
        <table className={compact ? "w-full min-w-[560px]" : "w-full min-w-[820px]"}>
          <thead className="border-b border-line">
            <tr>
              <Th>Run</Th><Th>Status</Th>{!compact && <Th>Agent · source</Th>}{!compact && <Th>Strategy</Th>}<Th className="text-right">Duration</Th>
              {!compact && <Th>Model</Th>}<Th className="text-right"><span title="top-level tool executions (nested tool spans are not counted twice)">Tool runs</span></Th><Th>Evaluation</Th><Th>Started</Th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {traces.map((t) => (
              <tr key={t.trace_id} onClick={(e) => { if (!(e.target as HTMLElement).closest("a,button")) router.push(`/runs/${t.trace_id}`); }}
                className="cursor-pointer transition-colors hover:bg-panel-2/60">
                <Td className="max-w-[340px]">
                  <Link href={`/runs/${t.trace_id}`} aria-label={`Open trace: ${title(t)}`} className="block truncate text-fg hover:text-accent" title={title(t)}>{title(t)}</Link>
                  <div className="mt-0.5 flex items-center gap-1.5"><IdChip id={t.trace_id} /><Tags t={t} /></div>
                </Td>
                <Td><div className="flex flex-col items-start gap-1"><StatusBadge status={t.status} /><Problems t={t} /></div></Td>
                {!compact && <Td className="text-xs"><div className="text-fg">{t.agent_id}</div>{t.source && <div className="text-faint">{t.source}</div>}</Td>}
                {!compact && <Td className="text-muted">{label(t.retrieval_strategy)}</Td>}
                <Td className="text-right tabular-nums">{ms(t.duration_ms)}</Td>
                {!compact && <Td className="text-xs text-muted">{t.model_name ?? "—"}</Td>}
                <Td className="text-right tabular-nums text-muted"><span title={`${t.tool_call_count} tool span(s)`}>{t.tool_execution_count ?? t.tool_call_count}</span></Td>
                <Td>{t.evaluation ? <OutcomeBadge passed={t.evaluation.passed} correctness={t.evaluation.correctness} /> : <span className="text-xs text-faint">—</span>}</Td>
                <Td className="whitespace-nowrap text-xs text-muted"><time dateTime={t.started_at} title={datetime(t.started_at)}>{ago(t.started_at)}</time></Td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
  );
}
