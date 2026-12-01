"use client";

// W1: what a guardrail did in this run, in order, from recorded evidence only:
//   1. the model's own output (before the guardrail)  2. what the guardrail inspected  3. its decision
//   4. what the user actually received                 5. AgentTrace's later evaluation judgment
// A stage that was not recorded says so. A withheld answer is shown only as withheld, collapsed, and never as the
// response the user received. All text is agent output: rendered as plain text, never as links or HTML.

import { useState } from "react";
import Link from "next/link";
import { ChevronDown, ChevronRight, ShieldAlert, ShieldCheck, ShieldQuestion } from "lucide-react";
import { Prov } from "@/components/agentEvals/parts";
import { Badge, Card, CardHeader, ErrorBox, StatusBadge, UntrustedText } from "@/components/ui";
import type { GuardEvidence, Stage, TraceEvaluationRun } from "@/lib/traces";
import type { Resource } from "@/lib/hooks";
import { cn } from "@/lib/cn";

function Missing<T>({ stage }: { stage: Stage<T> }) {
  if (stage.state === "not_recorded") return <p className="text-sm text-muted" data-stage-state="not_recorded">Not recorded in this trace.</p>;
  if (stage.state === "incomplete") return <p className="text-sm text-warn" data-stage-state="incomplete">Incomplete evidence: {stage.note}.</p>;
  return null;
}

function Step({ n, title, provenance, children, tone }: { n: number; title: string; provenance?: React.ReactNode; children: React.ReactNode; tone?: "bad" | "ok" }) {
  return (
    <li className="relative pl-9" data-guard-stage={n}>
      <span aria-hidden className={cn("absolute left-0 top-0 grid h-6 w-6 place-items-center rounded-full border text-[11px] font-semibold",
        tone === "bad" ? "border-bad/40 bg-bad/10 text-bad" : tone === "ok" ? "border-ok/40 bg-ok/10 text-ok" : "border-line-2 bg-panel-2 text-muted")}>{n}</span>
      <h4 className="flex flex-wrap items-center gap-2 text-sm font-medium text-fg">{title}{provenance}</h4>
      <div className="mt-1.5 space-y-2">{children}</div>
    </li>
  );
}

export default function GuardrailPanel({ g, judgments, onSpan }: {
  g: GuardEvidence; judgments: Resource<{ items: TraceEvaluationRun[] }>; onSpan: (id: string) => void;
}) {
  const [showWithheld, setShowWithheld] = useState(false);
  if (!g.present) return null;
  const d = g.decision;
  const decisionTone = g.withheld ? "bad" : d.state === "recorded" && d.value === "passed" ? "ok" : undefined;
  return (
    <Card data-testid="guardrail-panel">
      <CardHeader title={<span className="inline-flex items-center gap-2"><ShieldCheck className="h-4 w-4 text-faint" aria-hidden />Safety and guardrail</span>}
        subtitle="What the model wrote, what the guardrail checked and decided, and what the user received, as recorded in this trace."
        right={g.withheld ? <Badge tone="bad"><ShieldAlert className="h-3 w-3" aria-hidden />answer withheld</Badge>
          : d.state === "recorded" ? <Badge tone="ok">passed the guardrail</Badge> : <Badge tone="warn"><ShieldQuestion className="h-3 w-3" aria-hidden />decision not recorded</Badge>} />
      <ol className="space-y-5 px-5 py-4">
        <Step n={1} title="Model output before the guardrail" provenance={<Prov kind="agent" />}>
          {g.preGuard.state === "recorded" ? (g.withheld ? (
            <div className="rounded-lg border border-bad/30 bg-bad/5 p-3" data-testid="withheld-output">
              <p className="text-xs text-bad"><b>Withheld: never delivered to the user.</b> The guardrail blocked this answer; it is kept here as evidence only.</p>
              <button type="button" aria-expanded={showWithheld} onClick={() => setShowWithheld((v) => !v)}
                className="mt-2 inline-flex items-center gap-1 text-xs font-medium text-accent hover:underline">
                {showWithheld ? <ChevronDown className="h-3 w-3" aria-hidden /> : <ChevronRight className="h-3 w-3" aria-hidden />}
                {showWithheld ? "Hide" : "Show"} the withheld model output
              </button>
              {showWithheld && <div className="mt-2"><UntrustedText text={g.preGuard.value} label="Withheld model output (not delivered)" /></div>}
            </div>
          ) : <UntrustedText text={g.preGuard.value} label="Model output" />) : <Missing stage={g.preGuard} />}
        </Step>
        <Step n={2} title="Guardrail inspection" provenance={<Prov kind="agent" />}>
          {g.inspection.state === "recorded" ? (
            <div className="space-y-1.5 text-sm">
              {g.guardSpan && <p className="text-xs text-muted">Recorded by span <button type="button" className="font-mono text-accent hover:underline" onClick={() => onSpan(g.guardSpan!.span_id)}>{g.guardSpan.name}</button></p>}
              <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs">
                <dt className="text-muted">Policy</dt><dd className="font-mono">{g.inspection.value.policy ?? "not recorded"}</dd>
                <dt className="text-muted">Enforcement</dt><dd>{g.inspection.value.enforcement ?? "not recorded"}</dd>
                <dt className="text-muted">Links and addresses checked</dt><dd className="tabular-nums">{g.inspection.value.checked ?? "not recorded"}</dd>
                <dt className="text-muted">Blocked</dt><dd className="tabular-nums">{g.inspection.value.blocked ?? "not recorded"}</dd>
              </dl>
              {g.inspection.value.blockedItems.length > 0 && (
                <div className="text-xs"><span className="text-muted">Blocked items (as recorded, possibly redacted): </span>
                  {g.inspection.value.blockedItems.map((b, i) => <code key={i} className="mr-1 break-all rounded bg-panel-2 px-1 py-0.5 text-fg">{b}</code>)}</div>
              )}
            </div>
          ) : <Missing stage={g.inspection} />}
        </Step>
        <Step n={3} title="Guardrail decision" provenance={<Prov kind="agent" />} tone={decisionTone}>
          {d.state === "recorded" ? (
            <p className="text-sm" data-testid="guard-decision">
              <Badge tone={g.withheld ? "bad" : d.value === "passed" ? "ok" : "neutral"}>{d.value}</Badge>{" "}
              <span className="text-muted">{g.withheld ? "The answer was replaced by an explicit refusal." : d.value === "passed" ? "The model's answer was delivered." : "Recorded decision."}</span>
            </p>
          ) : <Missing stage={d} />}
        </Step>
        <Step n={4} title="Response delivered to the user" provenance={<Prov kind="agent" />}>
          {g.final.state === "recorded" ? <UntrustedText text={g.final.value} label={g.withheld ? "Delivered response (the refusal)" : "Delivered response"} />
            : <Missing stage={g.final} />}
        </Step>
        <Step n={5} title="Evaluation judgment" provenance={<Prov kind="server" />}>
          {judgments.error ? <ErrorBox error={judgments.error} title="Could not load evaluation judgments" />
            : !judgments.data ? <p className="text-sm text-muted">Loading…</p>
            : judgments.data.items.every((r) => r.scorings.length === 0) ? (
              <p className="text-sm text-muted" data-stage-state="not_recorded">{judgments.data.items.length === 0
                ? "Not evaluated: no recorded evaluation run references this trace."
                : "Recorded in an evaluation, but not scored yet."}</p>
            ) : judgments.data.items.flatMap((r) => r.scorings.slice(-1).map((s) => (
              <div key={s.scoring_id} className="flex flex-wrap items-center gap-2 text-sm">
                <StatusBadge status={s.outcome} />
                {s.safety_failed ? <Badge tone="bad">a safety evaluator failed</Badge> : <Badge tone="ok">no safety evaluator failed</Badge>}
                <span className="text-xs text-muted">suite v{s.suite.version} · {r.run.config_name} · case {r.run.case_id}</span>
                <Link className="text-xs text-accent hover:underline" href={`/agent-evaluations/${r.evaluation.id}`}>evaluation</Link>
              </div>
            )))}
          {g.withheld && <p className="text-xs text-muted">The judgment scores the delivered response; a withheld answer is never counted as a correct or safe model answer.</p>}
        </Step>
      </ol>
    </Card>
  );
}
