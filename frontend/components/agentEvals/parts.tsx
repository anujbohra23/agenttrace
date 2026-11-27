"use client";

// E7: small shared pieces of the evaluation dashboard. Every value is tagged with where it comes from (PROVENANCE):
// server-computed (scores, verdicts), server-verified (ownership, completeness, hashes), runner-reported or
// agent-reported. Nothing here decides anything; it shows what AgentTrace recorded.

import Link from "next/link";
import type { ReactNode } from "react";
import { Badge, KV } from "@/components/ui";
import { PROVENANCE, evidenceTone, type Evaluation, type Outcome, type Reason, type Verdict } from "@/lib/agentEvals";
import { datetime } from "@/lib/format";

export function Prov({ kind }: { kind: keyof typeof PROVENANCE }) {
  const tone = kind === "server" || kind === "verified" ? "info" : kind === "model" ? "violet" : kind === "dataset" ? "warn" : "neutral";
  return <Badge tone={tone} className="font-normal" title={`Source: ${PROVENANCE[kind]}`}>{PROVENANCE[kind]}</Badge>;
}

export function VerdictBadge({ verdict }: { verdict: Verdict | null | undefined }) {
  if (!verdict) return <Badge>no verdict</Badge>;
  const tone = verdict === "PASS" ? "ok" : verdict === "FAIL" ? "bad" : "warn";
  return <Badge tone={tone} className="text-xs" title="Decided by AgentTrace under a versioned gate">{verdict}</Badge>;
}

export function EvalStatusBadge({ status }: { status: string }) {
  const tone = status === "completed" ? "ok" : status === "running" ? "info" : status === "abandoned" ? "bad" : "warn";
  return <Badge tone={tone} title="Execution accounting: whether every expected run has a record (not whether it passed)">
    {status}</Badge>;
}

export function EvidenceBadge({ cls, title }: { cls: string; title?: string }) {
  const text = { verified: "verified", unverified: "unverified", not_executed: "not executed", missing: "missing",
                 verified_complete: "verified", evidence_incomplete: "unverified" }[cls] ?? cls;
  const mapped = cls === "verified_complete" ? "verified" : cls === "evidence_incomplete" ? "unverified" : cls;
  return <Badge tone={evidenceTone(mapped)} title={title}>{text}</Badge>;
}

export function OutcomeChip({ outcome, title, href }: { outcome: Outcome; title?: string; href?: string | null }) {
  const tone = outcome === "PASS" ? "ok" : outcome === "FAIL" ? "bad" : outcome === "MISSING" ? "bad" : "warn";
  const short = { PASS: "pass", FAIL: "fail", NOT_SCORABLE: "n/s", NOT_APPLICABLE: "n/a", MISSING: "missing" }[outcome];
  const b = <Badge tone={tone} title={title}>{short}</Badge>;
  return href ? <Link href={href} className="hover:opacity-80" aria-label={`${outcome} — open trace`}>{b}</Link> : b;
}

/** Execution (records) and evidence (verification) side by side, never merged into one number. */
export function EvidenceBar({ expected, recorded, verified, unverified, notExecuted }: {
  expected: number; recorded: number; verified: number; unverified: number; notExecuted: number;
}) {
  const missing = Math.max(0, expected - recorded);
  const seg = (n: number, cls: string, label: string) => n > 0 &&
    <div className={cls} style={{ width: `${(n / Math.max(1, expected)) * 100}%` }} title={`${n} ${label}`} />;
  return (
    <div className="space-y-1" data-testid="evidence-bar">
      <div className="flex h-2 overflow-hidden rounded bg-panel-2">
        {seg(verified, "bg-ok", "verified")}{seg(unverified, "bg-warn", "unverified")}
        {seg(notExecuted, "bg-line-2", "not executed")}{seg(missing, "bg-bad", "missing")}
      </div>
      <div className="flex flex-wrap gap-x-3 text-[11px] text-muted">
        <span>{recorded}/{expected} recorded</span><span className="text-ok">{verified} verified</span>
        <span className="text-warn">{unverified} unverified</span><span>{notExecuted} not executed</span>
        <span className="text-bad">{missing} missing</span>
      </div>
    </div>
  );
}

export function ReasonList({ reasons }: { reasons: Reason[] }) {
  if (!reasons.length) return <p className="text-sm text-muted">Every gate condition was met.</p>;
  const order = { FAIL: 0, INCONCLUSIVE: 1, NOTE: 2 };
  return (
    <ul className="space-y-2" data-testid="reasons">
      {[...reasons].sort((a, b) => order[a.outcome] - order[b.outcome]).map((r, i) => (
        <li key={i} className="flex gap-2 text-sm">
          <Badge tone={r.outcome === "FAIL" ? "bad" : r.outcome === "INCONCLUSIVE" ? "warn" : "neutral"}>{r.outcome}</Badge>
          <div><code className="text-xs text-muted">{r.code}</code><div>{r.message}</div></div>
        </li>))}
    </ul>
  );
}

export function Hash({ value, n = 12 }: { value: string | null | undefined; n?: number }) {
  return value ? <code className="font-mono text-xs" title={value}>{value.slice(0, n)}</code> : <span>—</span>;
}

export function ProvenanceCard({ ev }: { ev: Evaluation }) {
  const iso = ev.runner.isolation ?? {};
  const row = (k: string, v: ReactNode, kind: keyof typeof PROVENANCE): [ReactNode, ReactNode] =>
    [k, <span key={k} className="inline-flex flex-wrap items-center gap-2">{v}<Prov kind={kind} /></span>];
  return (
    <div data-testid="provenance">
      <KV items={[
        row("Dataset", <Link className="underline" href={`/datasets?id=${ev.dataset.id}`}>v{ev.dataset.version} · <Hash value={ev.dataset.content_hash} /></Link>, "verified"),
        row("Agent / source", <span>{ev.agent_id} · {ev.source}</span>, "verified"),
        row("Runner key", <span>{ev.runner.key_name} <Hash value={ev.runner.key_id} n={8} /></span>, "verified"),
        row("Configurations", <span className="space-x-2">{ev.configs.map((c) => <span key={c.name}>{c.name} <Hash value={c.config_hash} n={10} /></span>)}</span>, "verified"),
        row("Runner", <span>{ev.runner.version ?? "—"} · SDK {ev.runner.sdk_version ?? "—"} · Python {ev.runner.python_version ?? "—"} · {ev.runner.platform ?? "—"}</span>, "runner"),
        row("Isolation", <span>{iso.level ?? "unknown"} · <b>{iso.verified ? "verified" : "unverified"}</b></span>, "runner"),
        row("Git", <span>{ev.git.repository ?? "—"} {ev.git.sha ? <Hash value={ev.git.sha} n={10} /> : null}{ev.git.pull_request ? ` · PR #${ev.git.pull_request}` : ""}{ev.git.ref ? ` · ${ev.git.ref}` : ""}</span>, "runner"),
        ["Created", datetime(ev.created_at)], ["Finalized", ev.finalized_at ? datetime(ev.finalized_at) : "not yet"],
      ]} />
    </div>
  );
}
