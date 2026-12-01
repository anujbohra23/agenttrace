"use client";

// W0: Release section landing page. Shows the existing decision records (held-out validations, release proposals)
// that the API returns. No held-out case, answer or dataset content is fetched or shown here, and nothing can be
// approved from this page: reviews happen on each record's own page, where the API authorizes them.

import Link from "next/link";
import { Badge, Card, CardHeader, Empty, ErrorBox, InfoNote, LoadingBlock, PageHeader, StatusBadge, Td, Th } from "@/components/ui";
import { DecisionBadge } from "@/components/improve/ReleaseViews";
import { releasesApi } from "@/lib/releases";
import { ago } from "@/lib/format";
import { useResource } from "@/lib/hooks";

function Proposals() {
  const r = useResource(() => releasesApi.recentProposals(), []);
  return (
    <Card>
      <CardHeader title="Release proposals" subtitle="A proposal exists only for a candidate that passed held-out validation. Each needs a separate reviewer." />
      {r.loading && !r.data ? <LoadingBlock rows={2} /> : r.error ? <div className="p-4"><ErrorBox error={r.error} onRetry={r.reload} /></div>
        : !r.data?.items.length ? <Empty title="No release proposals">No candidate has passed held-out validation, so nothing is awaiting release review.</Empty>
        : (
          <div className="overflow-x-auto">
            <table className="w-full">
              <thead className="border-b border-line"><tr><Th>Proposal</Th><Th>Agent</Th><Th>Status</Th><Th>Reviewed by</Th><Th>Created</Th></tr></thead>
              <tbody className="divide-y divide-line">
                {r.data.items.map((p) => (
                  <tr key={p.id}>
                    <Td><Link className="font-mono text-xs underline" href={`/agent-evaluations/releases/${p.id}`}>{p.id.slice(0, 12)}</Link></Td>
                    <Td className="text-xs">{p.agent_id}</Td>
                    <Td><StatusBadge status={p.status} /></Td>
                    <Td className="text-xs text-muted">{p.reviewed_by ?? "awaiting review"}</Td>
                    <Td className="whitespace-nowrap text-xs text-muted">{ago(p.created_at)}</Td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
    </Card>
  );
}

function Validations() {
  const r = useResource(() => releasesApi.recentValidations(), []);
  return (
    <Card>
      <CardHeader title="Held-out validations" subtitle="Decision records only. Held-out cases are never listed in the application." />
      {r.loading && !r.data ? <LoadingBlock rows={2} /> : r.error ? <div className="p-4"><ErrorBox error={r.error} onRetry={r.reload} /></div>
        : !r.data?.items.length ? <Empty title="No held-out validations">A validation starts only from an improvement experiment whose
            gate verdict passed. None has qualified yet.</Empty>
        : (
          <div className="overflow-x-auto">
            <table className="w-full">
              <thead className="border-b border-line"><tr><Th>Validation</Th><Th>Agent</Th><Th>Status</Th><Th>Decision</Th><Th>Release eligible</Th><Th>Created</Th></tr></thead>
              <tbody className="divide-y divide-line">
                {r.data.items.map((v) => (
                  <tr key={v.id}>
                    <Td><Link className="font-mono text-xs underline" href={`/agent-evaluations/validations/${v.id}`}>{v.id.slice(0, 12)}</Link></Td>
                    <Td className="text-xs">{v.agent_id}</Td>
                    <Td><StatusBadge status={v.status} /></Td>
                    <Td><DecisionBadge v={v} /></Td>
                    <Td>{v.release_eligible ? <Badge tone="ok">eligible</Badge> : <StatusBadge status="INELIGIBLE" title="Not eligible for a release proposal" />}</Td>
                    <Td className="whitespace-nowrap text-xs text-muted">{ago(v.created_at)}</Td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
    </Card>
  );
}

export default function ReleasePage() {
  return (
    <>
      <PageHeader title="Release readiness" description="Held-out validation decisions and release proposals, as recorded by AgentTrace." />
      <div className="space-y-5">
        <InfoNote>A passing development gate is not release readiness. Release requires a passing held-out validation, a release
          proposal and an approval by someone other than its creator. This page only shows those records; it starts and approves nothing.</InfoNote>
        <Proposals />
        <Validations />
      </div>
    </>
  );
}
