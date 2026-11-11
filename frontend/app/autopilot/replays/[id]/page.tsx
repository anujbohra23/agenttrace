"use client";

import Link from "next/link";
import { use } from "react";
import { ArrowLeft, Info } from "lucide-react";
import { api, type ExecSummary, type ReplayRecord } from "@/lib/api";
import { isActive, useResource } from "@/lib/hooks";
import { int, label, ms, num } from "@/lib/format";
import { Badge, Card, CardHeader, ErrorBox, InfoNote, LoadingBlock, OutcomeBadge, PageHeader, StatusBadge } from "@/components/ui";
import { DiffChips } from "@/components/autopilot";

function Side({ title, s, other }: { title: string; s: ExecSummary; other: ExecSummary }) {
  const changed = (a: unknown, b: unknown) => JSON.stringify(a) !== JSON.stringify(b);
  return (
    <Card className="min-w-0">
      <CardHeader title={title} right={<>{s.trace_id && <Link href={`/runs/${s.trace_id}`} className="text-xs text-accent hover:underline">trace</Link>}<StatusBadge status={s.status} /></>} />
      <div className="space-y-3 px-5 py-4 text-sm">
        <div className="flex flex-wrap items-center gap-2"><OutcomeBadge passed={s.passed} correctness={s.correctness} /><Badge>{label(s.grounding)}</Badge>{s.error_category && <Badge tone="bad">{label(s.error_category)}</Badge>}</div>
        <p className={changed(s.answer, other.answer) ? "rounded-lg border border-accent/30 bg-accent/5 p-2" : ""}>{s.answer ?? <span className="text-faint">no answer</span>}</p>
        {s.missing_facts && s.missing_facts.length > 0 && <p className="text-xs text-bad">Missing required facts: {s.missing_facts.map((g) => g.join(" / ")).join("; ")}</p>}
        <div><div className="mb-1 text-[11px] uppercase tracking-wide text-faint">Citations</div>
          <ul className="space-y-1 text-xs">{s.citations.map((c, i) => <li key={i} className="flex flex-wrap items-center gap-1.5"><span className="font-mono">{c.raw_passage_id ?? c.passage_id}</span>
            <Badge tone={c.exists && c.retrieved_in_run ? (c.supported ? "ok" : "warn") : "bad"}>{!c.exists ? "does not exist" : !c.retrieved_in_run ? "not retrieved" : c.supported ? "supported" : "weak support"}</Badge>
            {c.format_issue && <Badge tone="warn">format corrected</Badge>}</li>)}{s.citations.length === 0 && <li className="text-faint">none</li>}</ul></div>
        <div className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs text-muted">
          <span>Latency</span><span className="tabular-nums text-fg">{ms(s.latency_ms)}</span>
          <span>LLM / tool calls</span><span className="tabular-nums text-fg">{s.llm_calls} / {s.tool_calls}</span>
          <span>Tokens in / out</span><span className="tabular-nums text-fg">{int(s.input_tokens)} / {int(s.output_tokens)}</span>
          <span>NDCG@5 / recall@10</span><span className="tabular-nums text-fg">{num(s.retrieval_metrics?.["ndcg@5"] as number)} / {num(s.retrieval_metrics?.["recall@10"] as number)}</span>
        </div>
        <div><div className="mb-1 text-[11px] uppercase tracking-wide text-faint">Executed nodes</div><div className="font-mono text-[11px] text-muted">{s.node_path.map((n) => n.replace("node.", "")).join(" → ") || "—"}</div></div>
        <div><div className="mb-1 text-[11px] uppercase tracking-wide text-faint">Top retrieved passages</div><div className="font-mono text-[11px] text-muted">{s.retrieved_passage_ids.slice(0, 6).join(" · ")}</div></div>
      </div>
    </Card>
  );
}

export default function ReplayPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { data, error, reload } = useResource(() => api.get<ReplayRecord>(`/replays/${id}`), [id], { pollMs: 1500, pollWhile: (r) => isActive(r.status) });
  if (error) return <ErrorBox error={error} onRetry={reload} />;
  if (!data) return <LoadingBlock rows={6} />;
  const c = data.comparison;
  const prov = (data.provenance ?? {}) as Record<string, unknown>;
  const rec = data.reconstruction as Record<string, unknown> | null;
  return (
    <div className="mx-auto max-w-7xl">
      <Link href={data.autopilot_job_id ? `/autopilot/jobs/${data.autopilot_job_id}` : "/autopilot"} className="mb-3 inline-flex items-center gap-1 text-xs text-muted hover:text-fg"><ArrowLeft className="h-3 w-3" />{data.autopilot_job_id ? "Optimization job" : "Autopilot"}</Link>
      <PageHeader eyebrow={label(data.mode)} title={data.mode === "reconstruction" ? "Reconstruction of a past execution" : "Original vs counterfactual"}
        right={<><StatusBadge status={data.status} />{c && <Badge tone={c.verdict === "fixed" ? "ok" : c.verdict === "broke" ? "bad" : "neutral"}>{label(c.verdict)}</Badge>}</>} />
      {data.error_message && <div className="mb-4"><ErrorBox error={{ message: data.error_message }} title={`Replay ${label(data.error_category)}`} /></div>}
      {data.mode === "reconstruction" && rec && (
        <div className="space-y-4">
          <InfoNote>{String(rec.note)}</InfoNote>
          <Card><CardHeader title={String(rec.question)} subtitle={`Original trace, ${String(rec.status)}`} right={<Link href={`/runs/${String(rec.trace_id)}`} className="text-xs text-accent hover:underline">trace</Link>} />
            <div className="space-y-2 px-5 py-4 text-sm"><p>{String(rec.answer ?? "")}</p>
              <p className="text-xs text-muted">Queries: {(rec.queries as string[] | undefined)?.join(" · ")} · passages used: {(rec.passages_used as string[] | undefined)?.join(", ")}</p>
              <p className="text-xs text-muted">Replay support: full {String((rec.replay_support as Record<string, boolean>)?.full)}, stage-scoped {String((rec.replay_support as Record<string, boolean>)?.stage_synthesis)}</p>
              {(rec.missing as string[]).length > 0 && <ul className="list-disc pl-4 text-xs text-warn">{(rec.missing as string[]).map((m) => <li key={m}>{m}</li>)}</ul>}</div></Card>
        </div>
      )}
      {c && (
        <div className="space-y-4">
          <Card className="p-4"><div className="flex flex-wrap items-center gap-3 text-sm"><span className="text-muted">Configuration change:</span><DiffChips diff={c.config_diff} />
            {c.case && <span className="text-xs text-muted">· case <span className="font-mono">{c.case.case_key}</span>{c.case.expected_answer && <> · expected: {c.case.expected_answer}</>}</span>}</div></Card>
          <div className="grid gap-4 lg:grid-cols-2"><Side title="Original" s={c.original} other={c.replay} /><Side title="Counterfactual" s={c.replay} other={c.original} /></div>
          <Card><CardHeader title="Provenance" subtitle="What was reused and what was newly executed" />
            <div className="grid gap-4 px-5 py-4 text-xs text-muted md:grid-cols-3">
              <div><div className="text-faint">Reused from the source run</div><div className="text-fg">{(prov.reused_operations as string[] | undefined)?.join(", ") || "nothing (full replay)"}</div></div>
              <div><div className="text-faint">Newly executed</div><div className="text-fg">{(prov.executed_operations as string[] | undefined)?.join(", ")}</div></div>
              <div><div className="text-faint">Corpus</div><div className="font-mono text-fg">{String(prov.source_corpus_hash ?? "unknown")} → {String(prov.current_corpus_hash)}</div><div>{String(prov.source_corpus_hash_source ?? "")}</div></div>
              <div><div className="text-faint">Agent version</div><div className="text-fg">{String(prov.source_agent_version)} → {String(prov.replay_agent_version)}</div></div>
              <div><div className="text-faint">Model</div><div className="text-fg">{String(prov.replay_model ?? "—")}</div></div>
              <div><div className="text-faint">Synthesis prompt hash</div><div className="font-mono text-fg">{String(((prov.replay_provenance as Record<string, Record<string, string>> | undefined)?.prompt_hashes ?? {}).synthesize ?? "—")}</div></div>
            </div></Card>
          <InfoNote><Info className="mr-1 inline h-3 w-3" />{c.note}</InfoNote>
        </div>
      )}
      {!c && data.mode !== "reconstruction" && isActive(data.status) && <InfoNote>Replay is running…</InfoNote>}
    </div>
  );
}
