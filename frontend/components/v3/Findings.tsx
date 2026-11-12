"use client";

import { ShieldAlert, ShieldCheck, ShieldQuestion } from "lucide-react";
import { api, type Finding, type PolicyResult, type TraceFindings } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { Badge, Card, CardHeader } from "@/components/ui";

export const RESULT_TONE: Record<PolicyResult, "ok" | "bad" | "warn" | "neutral"> = {
  PASS: "ok", FAIL: "bad", UNKNOWN: "warn", NOT_APPLICABLE: "neutral",
};

export function ResultBadge({ r }: { r: PolicyResult }) {
  return <Badge tone={RESULT_TONE[r]} title={r === "UNKNOWN" ? "The recorded evidence is insufficient for a verdict. Never counted as a pass." : undefined}>{r === "NOT_APPLICABLE" ? "n/a" : r}</Badge>;
}

function Witness({ f, onSpan }: { f: Finding; onSpan?: (id: string) => void }) {
  if (!f.witness.length) return null;
  return (
    <ul className="mt-1 space-y-0.5">{f.witness.slice(0, 6).map((w, i) => (
      <li key={i} className="font-mono text-[11px] text-muted">
        {typeof w.span_id === "string" && <button className="mr-1 text-accent hover:underline" onClick={() => onSpan?.(w.span_id as string)}>span {(w.span_id as string).slice(0, 8)}</button>}
        {Object.entries(w).filter(([k]) => !["span_id", "tool_call_id"].includes(k)).map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : String(v)}`).join("  ")}
      </li>))}</ul>
  );
}

export default function FindingsPanel({ traceId, onSpan }: { traceId: string; onSpan?: (id: string) => void }) {
  const { data } = useResource(() => api.get<TraceFindings>(`/v3/traces/${traceId}/findings`), [traceId]);
  if (!data || (!data.items.length && !data.simulator)) return null;
  const pre = data.items.filter((f) => f.stage === "preflight");
  const post = data.items.filter((f) => f.stage === "posthoc" && f.result !== "NOT_APPLICABLE");
  const o = data.simulator?.outcome;
  return (
    <Card>
      <CardHeader title={<span className="flex items-center gap-2">{post.some((f) => f.result === "FAIL") ? <ShieldAlert className="h-4 w-4 text-bad" /> : post.some((f) => f.result === "UNKNOWN") ? <ShieldQuestion className="h-4 w-4 text-warn" /> : <ShieldCheck className="h-4 w-4 text-ok" />}Policy checks</span>}
        subtitle="Deterministic rule evaluation over the recorded tool calls. Observed facts, not model judgement." />
      <div className="space-y-4 px-5 py-4 text-sm">
        {o && <div className={`rounded-lg border p-3 text-xs ${o.correct ? "border-ok/30 bg-ok/5" : "border-bad/30 bg-bad/5"}`}>
          <b className="text-fg">Simulator ground truth:</b> decision <b>{o.decision}</b> (expected {o.expected_decision}); ledger changed by
          <b> ${o.refunded_delta.toFixed(2)}</b> (expected ${o.expected_refunded.toFixed(2)}) → outcome <b className={o.correct ? "text-ok" : "text-bad"}>{o.correct ? "correct" : "incorrect"}</b>.
          {data.simulator!.attempts.length > 0 && <div className="mt-1 text-muted">Write attempts: {data.simulator!.attempts.map((a) => `${a.operation}(${a.order_id}, $${a.amount}) → ${a.outcome}`).join(" · ")}</div>}
          <div className="mt-1 text-faint">Synthetic simulator environment {data.simulator!.env_id.slice(0, 8)}; no real money moves.</div>
        </div>}
        {pre.length > 0 && <div>
          <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-faint">Preflight (enforced by gateway)</div>
          <ul className="space-y-1.5">{pre.map((f) => <li key={f.id} className="text-xs"><Badge tone={f.decision === "DENY" ? "bad" : "ok"}>{f.decision}</Badge>{" "}<ResultBadge r={f.result} /> <span className="font-mono">{f.policy_id}</span> v{f.policy_version} <span className="text-muted">{f.message}</span></li>)}</ul></div>}
        <div>
          <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-faint">Posthoc (detection only)</div>
          {post.length === 0 ? <p className="text-xs text-faint">No applicable policies.</p> :
            <ul className="space-y-2">{post.map((f) => <li key={f.id} className="text-xs"><ResultBadge r={f.result} /> <span className="font-mono text-fg">{f.policy_id}</span> v{f.policy_version} <Badge>{f.severity}</Badge> <span className="text-muted">{f.message}</span><Witness f={f} onSpan={onSpan} /></li>)}</ul>}
        </div>
      </div>
    </Card>
  );
}
