"use client";

// W3: the improvement review workspace. Four tabs over existing records (review queue, diagnoses, experiments, loops),
// the provenance chain of a proposal, review-authorization labels and the three outcomes kept apart. It adds no action:
// reviewing stays on the proposal page with its existing permissions, and the API decides every request.

import Link from "next/link";
import { useMemo } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { ArrowRight, CircleDashed, GitBranch, Lock, ShieldAlert } from "lucide-react";
import { ApiError } from "@/lib/api";
import { ApprovalBadge, Badge, Button, Card, CardHeader, Empty, ErrorBox, IdChip, LoadingBlock, Select, StatusBadge, Td, Th, Tabs } from "@/components/ui";
import { Prov, VerdictBadge } from "@/components/agentEvals/parts";
import { MeasuredBadge } from "@/components/improve/ExperimentView";
import { experimentsApi, loopsApi, type Experiment, type Proposal } from "@/lib/improve";
import { outcomesOf, provenanceChain, queueFilters, reviewApi, reviewLabel, tabOf, type ReviewAuthorization, type Stage, type Tab } from "@/lib/review";
import { ago, datetime } from "@/lib/format";
import { useResource } from "@/lib/hooks";
import { cn } from "@/lib/cn";

const PAGE = 25;

function Refused({ error, what }: { error: ApiError; what: string }) {
  if (error.status === 401 || error.status === 403) {
    return <Empty title={`You can't view ${what}`} icon={<Lock className="h-6 w-6" />}>{error.message}</Empty>;
  }
  return <div className="p-4"><ErrorBox error={error} /></div>;
}

export function ReviewBadge({ a }: { a: ReviewAuthorization | null | undefined }) {
  const l = reviewLabel(a);
  if (!l) return null;
  return <Badge tone={l.tone} title={a?.basis ?? undefined} data-review={l.kind}>{l.text}</Badge>;
}

/** An IMPROVED measurement under a gate that did not pass is a failed (or undecided) gate, never a success. */
export function OutcomeNotice({ x }: { x: Pick<Experiment, "results"> }) {
  const o = outcomesOf(x);
  if (!o.improvementBlocked) return null;
  return (
    <div role="status" data-testid="improvement-blocked" className={cn("flex items-start gap-2 rounded-xl border px-4 py-3 text-sm",
      o.gate === "FAIL" ? "border-bad/40 bg-bad/10" : "border-warn/40 bg-warn/10")}>
      <ShieldAlert className={cn("mt-0.5 h-4 w-4 shrink-0", o.gate === "FAIL" ? "text-bad" : "text-warn")} aria-hidden />
      <span><b>The gate {o.gate === "FAIL" ? "fails" : "is inconclusive"}.</b> The measured improvement does not override it: this candidate is not a release candidate.</span>
    </div>
  );
}

/** The three outcomes, always separate and in a fixed order. */
export function Outcomes({ x }: { x: Pick<Experiment, "results" | "status"> }) {
  const o = outcomesOf(x);
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs" data-testid="outcomes">
      <span className="text-muted">Measured</span>{o.measured ? <MeasuredBadge outcome={o.measured as never} /> : <span className="text-faint">not concluded</span>}
      <span className="text-muted">Gate</span>{o.gate ? <VerdictBadge verdict={o.gate} /> : <span className="text-faint">no verdict</span>}
      <span className="text-muted">Release</span>{o.eligible === null ? <span className="text-faint">not decided</span>
        : <Badge tone={o.eligible ? "ok" : "neutral"} title={o.blocking.map((b) => `${b.code}: ${b.message}`).join("\n")}>{o.eligible ? "eligible" : "not eligible"}</Badge>}
    </div>
  );
}

// ---- provenance -----------------------------------------------------------------------------------------------------

export function ProvenanceChain({ generation, proposal }: {
  generation: { id: string; diagnosis_id: string; evaluation_id: string; status: string; created_at: string | null; requested_by: string; feedback_hash?: string | null };
  proposal: Proposal;
}) {
  const latest = (proposal.experiments ?? [])[0] ?? null; // newest first
  const x = useResource(latest ? () => experimentsApi.get(latest.id) : null, [latest?.id]);
  const vals = useResource(latest ? () => reviewApi.validations(latest.id) : null, [latest?.id]);
  const validation = vals.data?.items?.[0] ?? null;
  const rel = useResource(validation ? () => reviewApi.releaseProposals(validation.id) : null, [validation?.id]);
  const stages = provenanceChain({
    evaluationId: generation.evaluation_id,
    diagnosis: { id: generation.diagnosis_id },
    generation: { id: generation.id, status: generation.status, at: generation.created_at, by: generation.requested_by, feedbackHash: generation.feedback_hash ?? null },
    proposal: { id: proposal.id, review_status: proposal.review_status, content_hash: proposal.content_hash, reviewed_by: proposal.reviewed_by, reviewed_at: proposal.reviewed_at },
    experiment: x.data ?? null, validation, release: rel.data?.items?.[0] ?? null,
  });
  const loading = (latest && !x.data && !x.error) || (latest && !vals.data && !vals.error);
  return (
    <div data-testid="provenance-chain">
      <div className="mb-1 text-[11px] font-medium uppercase tracking-wide text-faint">Provenance</div>
      {(x.error || vals.error) && <ErrorBox error={(x.error ?? vals.error)!} title="Part of the chain could not be loaded" />}
      <ol className="flex flex-wrap items-stretch gap-1.5">
        {stages.map((s, i) => <StageChip key={s.key} s={s} last={i === stages.length - 1} loading={!!loading && i >= 4} />)}
      </ol>
      {(proposal.experiments ?? []).length > 1 && <p className="mt-1 text-xs text-muted">Showing the newest of {(proposal.experiments ?? []).length} experiments.</p>}
    </div>
  );
}

function StageChip({ s, last, loading }: { s: Stage; last: boolean; loading: boolean }) {
  const body = (
    <span className={cn("flex min-w-[8rem] flex-col rounded-lg border px-2.5 py-1.5 text-xs",
      s.state === "recorded" ? "border-line-2 bg-panel-2" : "border-dashed border-line text-faint")} data-stage={s.key} data-state={s.state}>
      <span className="text-[10px] uppercase tracking-wide text-faint">{s.label}</span>
      {s.state === "recorded" ? <>
        <span className="flex items-center gap-1">{s.id && <span className="font-mono">{s.id.slice(0, 8)}</span>}{s.status && <span className="text-muted">{s.status.replace(/_/g, " ").toLowerCase()}</span>}</span>
        {s.hash && <span className="font-mono text-[10px] text-faint" title={s.hash}>#{s.hash.slice(0, 10)}</span>}
        {(s.by || s.at) && <span className="text-[10px] text-faint">{s.by ?? ""}{s.at ? ` · ${datetime(s.at)}` : ""}</span>}
      </> : <span className="flex items-center gap-1"><CircleDashed className="h-3 w-3" aria-hidden />{loading ? "loading…" : s.state === "none_yet" ? `None yet${s.note && s.note !== "none yet" ? ` (${s.note})` : ""}` : "Not recorded"}</span>}
    </span>
  );
  return (
    <li className="flex items-center gap-1.5">
      {s.href && s.state === "recorded" ? <Link href={s.href} className="hover:opacity-80">{body}</Link> : body}
      {!last && <ArrowRight className="h-3 w-3 shrink-0 text-faint" aria-hidden />}
    </li>
  );
}

// ---- tabs -----------------------------------------------------------------------------------------------------------

function Pager({ total, page, set }: { total: number; page: number; set: (p: number) => void }) {
  if (!total) return null;
  return (
    <nav aria-label="Pages" className="flex flex-wrap items-center justify-between gap-2 border-t border-line px-4 py-2.5 text-xs text-muted">
      <span>{page * PAGE + 1}–{Math.min((page + 1) * PAGE, total)} of {total}</span>
      <div className="flex gap-2">
        <Button size="sm" variant="secondary" disabled={page === 0} onClick={() => set(page - 1)}>Previous</Button>
        <Button size="sm" variant="secondary" disabled={(page + 1) * PAGE >= total} onClick={() => set(page + 1)}>Next</Button>
      </div>
    </nav>
  );
}

function Queue({ sp, set }: { sp: URLSearchParams; set: (p: Record<string, string>) => void }) {
  const f = queueFilters(sp);
  const list = useResource(() => reviewApi.proposals({ agent_id: f.agent_id || undefined, source: f.source || undefined,
    review_status: f.review_status || undefined, screen_status: f.screen_status || undefined, author_kind: f.author_kind || undefined,
    limit: PAGE, offset: f.page * PAGE }), [JSON.stringify(f)]);
  return (
    <Card data-testid="review-queue">
      <CardHeader title="Review queue" subtitle="Proposals across every generation, newest first. Screening is deterministic; titles are model or human text."
        right={<div className="flex flex-wrap items-end gap-2">
          <Select label="Review" value={f.review_status} onChange={(v) => set({ review: v, page: "" })} className="w-44" options={[
            { value: "", label: "Any" }, { value: "PROPOSED", label: "awaiting review" }, { value: "APPROVED_FOR_EXPERIMENT", label: "approved for experiment" }, { value: "REJECTED", label: "rejected" }]} />
          <Select label="Screening" value={f.screen_status} onChange={(v) => set({ screen: v, page: "" })} className="w-32" options={[
            { value: "", label: "Any" }, { value: "VALID", label: "valid" }, { value: "INVALID", label: "invalid" }, { value: "REDUNDANT", label: "redundant" }]} />
          <Select label="Author" value={f.author_kind} onChange={(v) => set({ author: v, page: "" })} className="w-32" options={[
            { value: "", label: "Any" }, { value: "model", label: "model" }, { value: "human", label: "human" }]} />
        </div>} />
      {(f.agent_id || f.source) && <p className="px-4 pb-2 text-xs text-muted">Agent {f.agent_id || "any"} · source {f.source || "any"} · <button className="underline" onClick={() => set({ agent: "", source: "", page: "" })}>all</button></p>}
      {list.error ? <Refused error={list.error} what="proposals" /> : !list.data ? <LoadingBlock rows={4} />
        : !list.data.items?.length ? <Empty title="No proposals match">Proposals come from a diagnosis of an evaluation.</Empty> : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="border-b border-line"><tr><Th>Proposal</Th><Th>Agent · source</Th><Th>Author</Th><Th>Screening</Th><Th>Review</Th><Th>Experiments</Th><Th>Created</Th></tr></thead>
            <tbody className="divide-y divide-line">{list.data.items.map((p) => (
              <tr key={p.id} data-testid={`queue-${p.id}`}>
                <Td className="max-w-[320px]"><Link className="block truncate text-fg hover:text-accent" href={`/agent-evaluations/proposals/${p.generation.id}`} title={p.title}>{p.title}</Link>
                  <div className="mt-0.5 flex items-center gap-1"><IdChip id={p.id} /><span className="font-mono text-[10px] text-faint">#{p.content_hash.slice(0, 8)}</span></div></Td>
                <Td className="text-xs"><button className="hover:underline" onClick={() => set({ agent: p.agent_id, source: p.source, page: "" })}>{p.agent_id}</button><div className="text-faint">{p.source}</div></Td>
                <Td><Badge tone={p.author_kind === "model" ? "violet" : "info"}>{p.author_kind}</Badge></Td>
                <Td><Badge tone={p.screen_status === "VALID" ? "ok" : p.screen_status === "REDUNDANT" ? "warn" : "bad"} title="deterministic screening (server)">{p.screen_status.toLowerCase()}</Badge></Td>
                <Td><StatusBadge status={p.review_status === "APPROVED_FOR_EXPERIMENT" ? "APPROVED" : p.review_status === "PROPOSED" ? "PENDING" : p.review_status} />
                  {p.reviewed_by && <div className="text-[10px] text-faint">by {p.reviewed_by}</div>}</Td>
                <Td className="tabular-nums">{p.experiment_count}</Td>
                <Td className="whitespace-nowrap text-xs text-muted">{ago(p.created_at)}</Td>
              </tr>))}</tbody>
          </table>
        </div>)}
      {list.data && <Pager total={list.data.total} page={f.page} set={(p) => set({ page: p ? String(p) : "" })} />}
    </Card>
  );
}

function Diagnoses({ sp, set }: { sp: URLSearchParams; set: (p: Record<string, string>) => void }) {
  const page = Math.max(0, Number(sp.get("page")) || 0);
  const list = useResource(() => reviewApi.diagnoses({ limit: PAGE, offset: page * PAGE }), [page]);
  return (
    <Card data-testid="diagnoses-tab">
      <CardHeader title="Diagnoses" subtitle={<>Facts are computed from scored evaluations <Prov kind="server" />; hypotheses are a model&apos;s, advisory until an experiment tests them <Prov kind="model" /></>} />
      {list.error ? <Refused error={list.error} what="diagnoses" /> : !list.data ? <LoadingBlock rows={3} />
        : !list.data.items?.length ? <Empty title="No diagnoses yet">A diagnosis starts from a scored evaluation.</Empty> : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="border-b border-line"><tr><Th>Diagnosis</Th><Th>Agent · source</Th><Th>Evaluation</Th><Th>Facts</Th><Th>Hypotheses (advisory)</Th><Th>Generations</Th><Th>Created</Th></tr></thead>
            <tbody className="divide-y divide-line">{list.data.items.map((d) => (
              <tr key={d.id}>
                <Td><Link className="font-mono text-xs text-accent hover:underline" href={`/agent-evaluations/diagnoses/${d.id}`}>{d.id.slice(0, 12)}</Link> <StatusBadge status={d.status} /></Td>
                <Td className="text-xs">{d.agent_id}<div className="text-faint">{d.source}</div></Td>
                <Td className="text-xs"><Link className="underline" href={`/agent-evaluations/${d.evaluation_id}`}>{d.evaluation_id.slice(0, 8)}</Link> · {d.config_name}</Td>
                <Td className="tabular-nums">{d.counts.facts}</Td>
                <Td className="tabular-nums">{d.counts.hypotheses}{d.counts.rejected ? <span className="text-faint"> (+{d.counts.rejected} rejected)</span> : null}</Td>
                <Td className="tabular-nums">{d.generation_count}</Td>
                <Td className="whitespace-nowrap text-xs text-muted">{ago(d.created_at)}</Td>
              </tr>))}</tbody>
          </table>
        </div>)}
      {list.data && <Pager total={list.data.total} page={page} set={(p) => set({ page: p ? String(p) : "" })} />}
    </Card>
  );
}

function Experiments() {
  const r = useResource(() => reviewApi.experiments({ limit: 50 }), []);
  return (
    <Card data-testid="experiments-tab">
      <CardHeader title="Improvement experiments" subtitle="Measured change, gate verdict and release eligibility are three separate results" />
      {r.error ? <Refused error={r.error} what="experiments" /> : !r.data ? <LoadingBlock rows={4} />
        : !r.data.items?.length ? <Empty title="No improvement experiments yet" /> : (
        <ul className="divide-y divide-line">{r.data.items.map((x) => (
          <li key={x.id} className="space-y-1.5 px-4 py-3" data-testid={`experiment-${x.id}`}>
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <Link className="font-mono text-xs text-accent hover:underline" href={`/agent-evaluations/experiments/${x.id}`}>{x.purpose === "holdout_validation" ? "Held-out validation" : "Experiment"} {x.id.slice(0, 12)}</Link>
              <StatusBadge status={x.status} title="execution status" />
              <span className="text-xs text-muted">{x.agent_id} · {x.baseline_config.name} → {x.candidate_config.name}</span>
              <ApprovalBadge approvedBy={x.authorization?.experiment.approved_by ?? null} selfApproval={x.authorization?.experiment.self_approval ?? false} basis={x.authorization?.experiment.basis} />
            </div>
            <Outcomes x={x} />
            <OutcomeNotice x={x} />
            <div className="flex flex-wrap gap-3 text-xs">
              <Link className="text-accent hover:underline" href={`/agent-evaluations/proposals/${x.proposal.generation_id}`}>proposal {x.proposal.id.slice(0, 8)}</Link>
              {x.evaluation && <Link className="text-accent hover:underline" href={`/agent-evaluations/${x.evaluation.id}`}>evaluation</Link>}
              {x.evaluation && <Link className="text-accent hover:underline" href={`/agent-evaluations/compare?baseline=${x.evaluation.id}:${x.baseline_config.name}&candidate=${x.evaluation.id}:${x.candidate_config.name}&gate=${x.gate.id}`}>compare</Link>}
            </div>
          </li>))}</ul>)}
    </Card>
  );
}

function Loops() {
  const r = useResource(() => loopsApi.recent(50), []);
  return (
    <Card data-testid="loops-tab">
      <CardHeader title="Optimization loops" subtitle="Each iteration is its own proposal and experiment, each approved separately; feedback to the next iteration is hashed" />
      {r.error ? <Refused error={r.error} what="loops" /> : !r.data ? <LoadingBlock rows={2} />
        : !r.data.items?.length ? <Empty title="No optimization loops yet" icon={<GitBranch className="h-6 w-6" />}>A loop starts from a completed improvement experiment.</Empty> : (
        <ul className="divide-y divide-line">{r.data.items.map((l) => <LoopRow key={l.id} id={l.id} />)}</ul>)}
    </Card>
  );
}

function LoopRow({ id }: { id: string }) {
  const l = useResource(() => loopsApi.get(id), [id]);
  if (l.error) return <li className="px-4 py-3"><ErrorBox error={l.error} /></li>;
  if (!l.data) return <li className="px-4 py-3"><LoadingBlock rows={1} /></li>;
  const x = l.data;
  const used = (x.used ?? null) as unknown as Record<string, number> | null;
  const budget = (x.budget ?? null) as unknown as Record<string, number> | null;
  return (
    <li className="space-y-1 px-4 py-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <Link className="font-mono text-xs text-accent hover:underline" href={`/agent-evaluations/loops/${x.id}`}>Loop {x.id.slice(0, 12)}</Link>
        <StatusBadge status={x.status} />{x.stop_reason && <Badge>{x.stop_reason.replace(/_/g, " ")}</Badge>}
        <span className="text-xs text-muted">{x.agent_id} · {x.iterations?.length ?? 0} iteration{(x.iterations?.length ?? 0) === 1 ? "" : "s"}</span>
      </div>
      {used && budget && <div className="text-xs text-muted" data-testid="loop-budget">Budget used: {Object.entries(used).map(([k, v]) => `${k.replace(/_/g, " ")} ${v}/${budget[`max_${k}`] ?? "?"}`).join(" · ")}</div>}
      <ul className="text-xs">{(x.iterations ?? []).map((it) => (
        <li key={it.id} className="flex flex-wrap items-center gap-2"><span className="text-muted">#{it.index}</span><StatusBadge status={it.status} />
          {it.feedback_hash ? <span className="font-mono text-faint" title={`feedback ${it.feedback_version ?? ""}`}>feedback #{it.feedback_hash.slice(0, 10)}</span> : <span className="text-faint">no feedback recorded</span>}</li>))}</ul>
    </li>
  );
}

export function ReviewWorkspace() {
  const sp = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const tab = tabOf(sp.get("tab"));
  const params = useMemo(() => new URLSearchParams(sp.toString()), [sp]);
  const set = (patch: Record<string, string>) => {
    const p = new URLSearchParams(sp.toString());
    for (const [k, v] of Object.entries(patch)) { if (v) p.set(k, v); else p.delete(k); }
    router.replace(p.toString() ? `${pathname}?${p.toString()}` : pathname, { scroll: false });
  };
  const changeTab = (t: Tab) => {
    const p = new URLSearchParams();
    if (t !== "queue") p.set("tab", t);
    router.replace(p.toString() ? `${pathname}?${p.toString()}` : pathname, { scroll: false });
  };
  return (
    <div className="space-y-4">
      <Tabs value={tab} onChange={changeTab} tabs={[{ value: "queue", label: "Review queue" }, { value: "diagnoses", label: "Diagnoses" },
        { value: "experiments", label: "Experiments" }, { value: "loops", label: "Loops" }]} />
      {tab === "queue" && <Queue sp={params} set={set} />}
      {tab === "diagnoses" && <Diagnoses sp={params} set={set} />}
      {tab === "experiments" && <Experiments />}
      {tab === "loops" && <Loops />}
    </div>
  );
}

