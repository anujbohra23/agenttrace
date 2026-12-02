"use client";

// W4: Release readiness. For each release proposal: its review state, the held-out decision and the improvement
// experiment's gate it rests on, who reviewed it (self-review is a development exception), and, separately, whether
// anyone recorded applying it. Eligibility is never shown as a release, and a release is never shown as a deployment:
// AgentTrace never deploys. Held-out validations show their decision and permitted aggregates only, never cases.

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Lock, Rocket } from "lucide-react";
import { api, ApiError, type AgentReg } from "@/lib/api";
import { configApi, releaseState } from "@/lib/releaseWorkspace";
import { releasesApi, type Validation } from "@/lib/releases";
import { useResource } from "@/lib/hooks";
import { ago, datetime } from "@/lib/format";
import { Badge, Card, CardHeader, Empty, ErrorBox, InfoNote, LoadingBlock, Select, StatusBadge, Td, Th } from "@/components/ui";
import { VerdictBadge } from "@/components/agentEvals/parts";
import { MeasuredBadge } from "@/components/improve/ExperimentView";
import { DecisionBadge } from "@/components/improve/ReleaseViews";
import { ReviewBadge } from "@/components/improve/Review";

function Refused({ error, what }: { error: ApiError; what: string }) {
  return error.status === 401 || error.status === 403
    ? <Empty title={`You can't view ${what}`} icon={<Lock className="h-6 w-6" />}>{error.message}</Empty>
    : <div className="p-4"><ErrorBox error={error} /></div>;
}

function Proposals({ agent }: { agent: string }) {
  const r = useResource(() => configApi.releaseProposals(agent || undefined), [agent]);
  return (
    <Card data-testid="release-proposals">
      <CardHeader title="Release proposals" subtitle="Review state, the evidence it rests on, who reviewed it, and whether anyone recorded applying it: four separate facts" />
      {r.error ? <Refused error={r.error} what="release proposals" /> : !r.data ? <LoadingBlock rows={2} />
        : !r.data.items?.length ? <Empty title="No release proposals" icon={<Rocket className="h-6 w-6" />}>A release proposal exists only for a candidate that passed held-out validation. None has.</Empty> : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="border-b border-line"><tr><Th>Proposal</Th><Th>Review state</Th><Th>Evidence</Th><Th>Review</Th><Th>Release</Th><Th>Configuration</Th></tr></thead>
            <tbody className="divide-y divide-line">{r.data.items.map((p) => {
              const st = releaseState(p);
              return (
                <tr key={p.id} data-testid={`release-${p.id}`}>
                  <Td><Link className="font-mono text-xs text-accent hover:underline" href={`/agent-evaluations/releases/${p.id}`}>{p.id.slice(0, 12)}</Link>
                    <div className="text-[11px] text-faint">{p.agent_id} · {p.source} · {ago(p.created_at)}</div></Td>
                  <Td><StatusBadge status={p.status} /></Td>
                  <Td className="text-xs"><div className="flex flex-wrap items-center gap-1">held-out {st.heldout ? <VerdictBadge verdict={st.heldout as "PASS"} /> : <span className="text-faint">not recorded</span>}</div>
                    <div className="mt-1 flex flex-wrap items-center gap-1">gate {st.gate ? <VerdictBadge verdict={st.gate as "PASS"} /> : <span className="text-faint">not recorded</span>}
                      {st.measured && <MeasuredBadge outcome={st.measured as never} />}</div></Td>
                  <Td className="text-xs">{p.reviewed_by ? <>{p.reviewed_by}<div><ReviewBadge a={p.review_authorization} /></div></> : <span className="text-faint">awaiting a reviewer other than {p.created_by}</span>}</Td>
                  <Td className="text-xs"><div data-testid="release-status"><Badge tone={st.released ? "ok" : "neutral"}>{st.released ? "recorded as released" : "not released"}</Badge>
                    <div className="mt-0.5 text-faint">{st.released ? "applied by a person" : p.status === "APPROVED" ? "approved; nobody has recorded applying it" : ""}</div></div></Td>
                  <Td className="text-xs"><Link className="font-mono text-accent hover:underline" href={`/configurations/history?agent=${encodeURIComponent(p.agent_id)}&source=${encodeURIComponent(p.source)}&hash=${p.candidate_hash}`}>{p.candidate_hash.slice(0, 10)}</Link>
                    <div className="text-faint">from {p.baseline_hash.slice(0, 10)}</div></Td>
                </tr>);
            })}</tbody>
          </table>
        </div>)}
    </Card>
  );
}

function Validations({ agent }: { agent: string }) {
  const r = useResource(() => releasesApi.recentValidations(), []);
  const items = (r.data?.items ?? []).filter((v: Validation) => !agent || v.agent_id === agent);
  return (
    <Card data-testid="validations">
      <CardHeader title="Held-out validations" subtitle="Decision records and the aggregates the API returns. Held-out cases are never fetched or shown." />
      {r.error ? <Refused error={r.error} what="validations" /> : !r.data ? <LoadingBlock rows={2} />
        : !items.length ? <Empty title="No held-out validations">A validation starts only from an improvement experiment whose gate passed.</Empty> : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="border-b border-line"><tr><Th>Validation</Th><Th>Status</Th><Th>Decision</Th><Th>Aggregate (permitted)</Th><Th>Release eligible</Th><Th>Decided</Th></tr></thead>
            <tbody className="divide-y divide-line">{items.map((v) => (
              <tr key={v.id}>
                <Td><Link className="font-mono text-xs text-accent hover:underline" href={`/agent-evaluations/validations/${v.id}`}>{v.id.slice(0, 12)}</Link><div className="text-[11px] text-faint">{v.agent_id}</div></Td>
                <Td><StatusBadge status={v.status} /></Td>
                <Td><DecisionBadge v={v} /></Td>
                <Td className="text-xs">{v.decision_detail ? <>mean {v.decision_detail.mean_delta ?? "—"} · CI {v.decision_detail.ci ? `[${v.decision_detail.ci.join(", ")}]` : "n/a"} · {v.decision_detail.paired_cases ?? "—"} cases</> : <span className="text-faint">not decided</span>}</Td>
                <Td>{v.release_eligible ? <Badge tone="ok">eligible</Badge> : <StatusBadge status="INELIGIBLE" title="Not eligible for a release proposal" />}</Td>
                <Td className="whitespace-nowrap text-xs text-muted">{v.decided_at ? datetime(v.decided_at) : "—"}</Td>
              </tr>))}</tbody>
          </table>
        </div>)}
    </Card>
  );
}

export function ReleaseWorkspace() {
  const sp = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const agent = (sp.get("agent") ?? "").slice(0, 64);
  const agents = useResource(() => api.get<{ items: AgentReg[] }>("/v3/agents"), []);
  return (
    <div className="space-y-5">
      <InfoNote>Release readiness has four separate parts: a gate PASS on the improvement set, a held-out validation PASS, a release proposal
        approved by someone other than its author, and a person recording that they applied it. AgentTrace never deploys anything.</InfoNote>
      <div className="flex flex-wrap items-end gap-3">
        <Select label="Agent" value={agent} className="w-64" onChange={(v) => router.replace(v ? `${pathname}?agent=${encodeURIComponent(v)}` : pathname, { scroll: false })}
          options={[{ value: "", label: "All agents" }, ...(agents.data?.items ?? []).map((a) => ({ value: a.agent_id, label: a.display_name }))]} />
        {agent && <Link className="h-9 content-center text-sm text-accent hover:underline" href={`/configurations/history?agent=${encodeURIComponent(agent)}`}>Configuration history</Link>}
      </div>
      <Proposals agent={agent} />
      <Validations agent={agent} />
    </div>
  );
}
