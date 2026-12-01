"use client";

import { useMemo, useState } from "react";
import { ChevronDown, ChevronRight, XCircle } from "lucide-react";
import type { Span } from "@/lib/api";
import { KIND_COLORS } from "@/lib/colors";
import { ms } from "@/lib/format";
import { cn } from "@/lib/cn";

interface Node { span: Span; depth: number; children: Node[] }

export function buildTree(spans: Span[]): Node[] {
  const byParent = new Map<string | null, Span[]>();
  const ids = new Set(spans.map((s) => s.span_id));
  for (const s of spans) {
    const p = s.parent_span_id && ids.has(s.parent_span_id) ? s.parent_span_id : null;
    byParent.set(p, [...(byParent.get(p) ?? []), s]);
  }
  const make = (s: Span, depth: number): Node => ({
    span: s, depth,
    children: (byParent.get(s.span_id) ?? []).sort((a, b) => a.offset_ms - b.offset_ms || a.sequence - b.sequence).map((c) => make(c, depth + 1)),
  });
  return (byParent.get(null) ?? []).sort((a, b) => a.offset_ms - b.offset_ms).map((s) => make(s, 0));
}

export const kindLabel: Record<string, string> = {
  agent: "agent", node: "graph node", llm: "LLM", tool: "tool", retrieval: "retrieval", rerank: "rerank",
  validation: "validation", evaluation: "evaluation", custom: "custom",
};

export function KindDot({ kind }: { kind: string }) {
  return <span className="inline-block h-2 w-2 shrink-0 rounded-sm" style={{ background: KIND_COLORS[kind] ?? KIND_COLORS.custom }} aria-hidden />;
}

export default function SpanTree({ spans, totalMs, selected, onSelect, running }: {
  spans: Span[]; totalMs: number; selected: string | null; onSelect: (id: string) => void; running?: boolean;
}) {
  const tree = useMemo(() => buildTree(spans), [spans]);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const rows: Node[] = [];
  const walk = (n: Node) => { rows.push(n); if (!collapsed.has(n.span.span_id)) n.children.forEach(walk); };
  tree.forEach(walk);
  const total = Math.max(totalMs, 1);
  const ticks = [0, 0.25, 0.5, 0.75, 1];

  return (
    <div className="overflow-x-auto text-sm" role="tree" aria-label="Span hierarchy and timeline">
      <div className="grid grid-cols-[minmax(240px,1fr)_minmax(200px,1.3fr)] border-b border-line px-3 py-2 text-[11px] text-faint">
        <div>Span</div>
        <div className="relative h-4">
          {ticks.map((t) => <span key={t} className={`absolute whitespace-nowrap tabular-nums ${t === 0 ? "" : t === 1 ? "-translate-x-full" : "-translate-x-1/2"}`} style={{ left: `${t * 100}%` }}>{ms(total * t)}</span>)}
        </div>
      </div>
      <div className="max-h-[560px] overflow-y-auto">
        {rows.map(({ span: s, depth, children }) => {
          const left = (s.offset_ms / total) * 100;
          const width = s.duration_ms !== null ? Math.max((s.duration_ms / total) * 100, 0.4) : Math.max(100 - left, 0.4);
          const isSel = selected === s.span_id;
          const isErr = s.status === "ERROR";
          return (
            <div key={s.span_id} role="treeitem" aria-selected={isSel} aria-expanded={children.length ? !collapsed.has(s.span_id) : undefined}
              tabIndex={0} onClick={() => onSelect(s.span_id)} onKeyDown={(e) => e.key === "Enter" && onSelect(s.span_id)}
              className={cn("grid cursor-pointer grid-cols-[minmax(240px,1fr)_minmax(200px,1.3fr)] items-center border-b border-line/50 px-3 py-1.5 transition-colors",
                isSel ? "bg-accent/10" : "hover:bg-panel-2/60", isErr && !isSel && "bg-bad/[0.04]")}>
              <div className="flex min-w-0 items-center gap-1.5" style={{ paddingLeft: depth * 14 }}>
                {children.length ? (
                  <button type="button" aria-label={collapsed.has(s.span_id) ? "Expand" : "Collapse"}
                    onClick={(e) => { e.stopPropagation(); setCollapsed((c) => { const n = new Set(c); if (n.has(s.span_id)) n.delete(s.span_id); else n.add(s.span_id); return n; }); }}
                    className="grid h-4 w-4 place-items-center rounded text-faint hover:text-fg">
                    {collapsed.has(s.span_id) ? <ChevronRight className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                  </button>
                ) : <span className="w-4" />}
                <KindDot kind={s.kind} />
                <span className={cn("truncate font-mono text-[12px]", isErr ? "text-bad" : "text-fg")} title={s.name}>{s.name}</span>
                {s.actor && s.actor !== s.name && <span className="shrink-0 rounded bg-panel-2 px-1 text-[10px] text-muted" title="acting agent">{s.actor}</span>}
                {isErr && <XCircle className="h-3.5 w-3.5 shrink-0 text-bad" aria-label="error" />}
                {s.status === "RUNNING" && <span className="h-1.5 w-1.5 shrink-0 animate-pulse rounded-full bg-info" aria-label="running" />}
                <span className="ml-auto shrink-0 pl-2 text-[11px] tabular-nums text-faint">{s.duration_ms !== null ? ms(s.duration_ms) : running ? "running" : "—"}</span>
              </div>
              <div className="relative h-4">
                <div className="absolute inset-y-0 left-0 right-0 rounded bg-panel-2/40" />
                <div className={cn("absolute top-0.5 h-3 rounded-[3px]", s.status === "RUNNING" && "animate-pulse")}
                  style={{ left: `${left}%`, width: `${Math.min(width, 100 - left)}%`, background: isErr ? "#f87171" : KIND_COLORS[s.kind] ?? KIND_COLORS.custom, opacity: isSel ? 1 : 0.85 }}
                  title={`${s.name}: starts +${ms(s.offset_ms)}, ${ms(s.duration_ms)}`} />
              </div>
            </div>
          );
        })}
      </div>
      <div className="flex flex-wrap gap-3 px-3 py-2.5 text-[11px] text-muted">
        {Object.keys(kindLabel).filter((k) => spans.some((s) => s.kind === k)).map((k) => (
          <span key={k} className="inline-flex items-center gap-1.5"><KindDot kind={k} />{kindLabel[k]}</span>
        ))}
        <span className="inline-flex items-center gap-1.5"><span className="inline-block h-2 w-2 rounded-sm bg-bad" />error</span>
      </div>
    </div>
  );
}
