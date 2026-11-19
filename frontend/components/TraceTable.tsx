"use client";

import { useRouter } from "next/navigation";
import { AlertTriangle } from "lucide-react";
import type { TraceSummary } from "@/lib/api";
import { ago, label, ms } from "@/lib/format";
import { Badge, IdChip, OutcomeBadge, StatusBadge, SyntheticBadge, Td, Th } from "@/components/ui";

export default function TraceTable({ traces, compact = false }: { traces: TraceSummary[]; compact?: boolean }) {
  const router = useRouter();
  return (
    <div className="overflow-x-auto">
      <table className={compact ? "w-full min-w-[560px]" : "w-full min-w-[760px]"}>
        <thead className="border-b border-line">
          <tr>
            <Th>Run</Th><Th>Status</Th>{!compact && <Th>Agent</Th>}{!compact && <Th>Strategy</Th>}<Th className="text-right">Duration</Th>
            {!compact && <Th>Model</Th>}<Th className="text-right"><span title="top-level tool executions (nested tool spans are not counted twice)">Tool runs</span></Th><Th>Evaluation</Th><Th>Started</Th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {traces.map((t) => (
            <tr key={t.trace_id} tabIndex={0} role="link" aria-label={`Open trace: ${t.input_preview ?? t.trace_id}`}
              onClick={() => router.push(`/runs/${t.trace_id}`)} onKeyDown={(e) => e.key === "Enter" && router.push(`/runs/${t.trace_id}`)}
              className="cursor-pointer transition-colors hover:bg-panel-2/60">
              <Td className="max-w-[340px]">
                <div className="truncate text-fg" title={t.input_preview ?? ""}>{t.input_preview ?? t.name}</div>
                <div className="mt-0.5 flex items-center gap-1.5">
                  <IdChip id={t.trace_id} />
                  <SyntheticBadge fault={t.synthetic_fault} />
                  {t.experiment_id && <Badge>experiment</Badge>}
                  {!t.experiment_id && t.eval_run_id && <Badge>eval run</Badge>}
                  {t.config_version && <Badge title={`config: ${t.config_version.basis}`}>{t.config_version.label}</Badge>}
                  {t.environment && !["legacy_unknown", "live", "unknown"].includes(t.environment) && <Badge tone={t.environment === "sandbox" || t.environment === "replay" ? "violet" : "info"}>{t.environment}</Badge>}
                </div>
              </Td>
              <Td>
                <div className="flex flex-col items-start gap-1">
                  <StatusBadge status={t.status} />
                  {t.error_category && <span className="text-[11px] text-bad">{label(t.error_category)}</span>}
                  {!t.error_category && t.error_span_count > 0 && <span className="inline-flex items-center gap-1 text-[11px] text-warn"><AlertTriangle className="h-3 w-3" />{t.error_span_count} error span{t.error_span_count > 1 ? "s" : ""}</span>}
                  {t.telemetry_status === "incomplete" && <span className="text-[11px] text-warn" title="AD-16: known telemetry gaps; PASS findings become UNKNOWN">telemetry incomplete</span>}
                </div>
              </Td>
              {!compact && <Td className="text-muted">{t.agent_id.replace(/_/g, " ")}</Td>}
              {!compact && <Td className="text-muted">{label(t.retrieval_strategy)}</Td>}
              <Td className="text-right tabular-nums">{ms(t.duration_ms)}</Td>
              {!compact && <Td className="text-xs text-muted">{t.model_name ?? "—"}</Td>}
              <Td className="text-right tabular-nums text-muted"><span title={`${t.tool_call_count} tool span(s)`}>{t.tool_execution_count ?? t.tool_call_count}</span></Td>
              <Td>{t.evaluation ? <OutcomeBadge passed={t.evaluation.passed} correctness={t.evaluation.correctness} /> : <span className="text-xs text-faint">—</span>}</Td>
              <Td className="whitespace-nowrap text-xs text-muted" >{ago(t.started_at)}</Td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
