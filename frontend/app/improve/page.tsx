"use client";

// W0: Improve section landing page. Lists only what existing endpoints already return (recent improvement
// experiments and optimization loops); diagnoses and proposals are reached from an evaluation until the cross-agent
// proposal list (plan gap G1) exists.

import Link from "next/link";
import { ApprovalBadge, Badge, Card, CardHeader, Empty, ErrorBox, LoadingBlock, PageHeader, StatusBadge, Td, Th } from "@/components/ui";
import { MeasuredBadge } from "@/components/improve/ExperimentView";
import { VerdictBadge } from "@/components/agentEvals/parts";
import { experimentsApi, loopsApi } from "@/lib/improve";
import { ago } from "@/lib/format";
import { useResource } from "@/lib/hooks";

function Experiments() {
  const r = useResource(() => experimentsApi.recent(25), []);
  return (
    <Card>
      <CardHeader title="Improvement experiments" subtitle="Most recent first. Each compares an approved proposal with its baseline under a versioned gate." />
      {r.loading && !r.data ? <LoadingBlock /> : r.error ? <div className="p-4"><ErrorBox error={r.error} onRetry={r.reload} /></div>
        : !r.data?.items.length ? <Empty title="No improvement experiments yet">Experiments start from a reviewed proposal: open an
            evaluation in <Link className="underline" href="/agent-evaluations">Evaluations</Link>, diagnose it, then review its proposals.</Empty>
        : (
          <div className="overflow-x-auto">
            <table className="w-full">
              <thead className="border-b border-line"><tr><Th>Experiment</Th><Th>Agent</Th><Th>Execution</Th><Th>Gate verdict</Th><Th>Measured</Th><Th>Approval</Th><Th>Created</Th></tr></thead>
              <tbody className="divide-y divide-line">
                {r.data.items.map((x) => (
                  <tr key={x.id}>
                    <Td><Link className="font-mono text-xs underline" href={`/agent-evaluations/experiments/${x.id}`}>{x.id.slice(0, 12)}</Link>
                      {x.purpose === "holdout_validation" && <Badge className="ml-1.5" tone="violet">held-out validation</Badge>}</Td>
                    <Td className="text-xs">{x.agent_id}</Td>
                    <Td><StatusBadge status={x.status} title="Execution status only (not whether the candidate improved)" /></Td>
                    <Td>{x.results ? <VerdictBadge verdict={x.results.gate_verdict.verdict} /> : <span className="text-xs text-faint">—</span>}</Td>
                    <Td>{x.results ? <MeasuredBadge outcome={x.results.measured_outcome} /> : <span className="text-xs text-faint">—</span>}</Td>
                    <Td><ApprovalBadge approvedBy={x.authorization?.experiment.approved_by ?? null}
                      selfApproval={x.authorization?.experiment.self_approval ?? false} basis={x.authorization?.experiment.basis} /></Td>
                    <Td className="whitespace-nowrap text-xs text-muted">{ago(x.created_at)}</Td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
    </Card>
  );
}

function Loops() {
  const r = useResource(() => loopsApi.recent(25), []);
  return (
    <Card>
      <CardHeader title="Optimization loops" subtitle="Bounded closed loops: each iteration is its own proposal and experiment, each approved separately." />
      {r.loading && !r.data ? <LoadingBlock rows={2} /> : r.error ? <div className="p-4"><ErrorBox error={r.error} onRetry={r.reload} /></div>
        : !r.data?.items.length ? <Empty title="No optimization loops yet">A loop starts from a completed improvement experiment.</Empty>
        : (
          <div className="overflow-x-auto">
            <table className="w-full">
              <thead className="border-b border-line"><tr><Th>Loop</Th><Th>Agent</Th><Th>Status</Th><Th>Stop reason</Th><Th>Created</Th></tr></thead>
              <tbody className="divide-y divide-line">
                {r.data.items.map((l) => (
                  <tr key={l.id}>
                    <Td><Link className="font-mono text-xs underline" href={`/agent-evaluations/loops/${l.id}`}>{l.id.slice(0, 12)}</Link></Td>
                    <Td className="text-xs">{l.agent_id}</Td>
                    <Td><StatusBadge status={l.status} /></Td>
                    <Td className="text-xs text-muted">{l.stop_reason ?? "—"}</Td>
                    <Td className="whitespace-nowrap text-xs text-muted">{ago(l.created_at)}</Td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
    </Card>
  );
}

export default function ImprovePage() {
  return (
    <>
      <PageHeader title="Improvements" description={<>Evaluation → diagnosis → reviewed proposal → approved experiment → measured result. Nothing is
        promoted or released from here: release readiness is decided separately, on held-out data, under{" "}
        <Link className="underline" href="/release">Release readiness</Link>.</>} />
      <div className="space-y-5">
        <Experiments />
        <Loops />
      </div>
    </>
  );
}
