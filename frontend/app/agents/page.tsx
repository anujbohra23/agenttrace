"use client";

import Link from "next/link";
import { Bot, Plug } from "lucide-react";
import { api, type AgentReg } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { ago } from "@/lib/format";
import { Badge, Card, CardHeader, Empty, ErrorBox, InfoNote, LoadingBlock, PageHeader, Td, Th } from "@/components/ui";
import { CapabilityBadges } from "@/components/v3/Capability";

const SNIPPET = `from agenttrace_sdk import V3Client, trace_run, start_span, trace_tool, record_handoff

client = V3Client(endpoint="http://127.0.0.1:8000", agent_id="my_agent")
client.register(display_name="My agent", capabilities=("OBSERVE",),
                tools=[{"name": "lookup", "effect": "read"}, {"name": "refund", "effect": "irreversible"}])

@trace_tool("lookup", effect="read")
def lookup(order_id): ...

with trace_run(client, "handle ticket", input={"ticket": "..."}):
    with start_span("plan", "node"):
        lookup("A-1")
        record_handoff(to_agent="executor", fields=[{"name": "amount", "value": 40, "unit": "USD"}])
client.flush()   # returns a DeliveryReport; failures are reported, never hidden`;

export default function AgentsPage() {
  const { data, error, loading, reload } = useResource(() => api.get<{ items: AgentReg[] }>("/v3/agents"), [], { pollMs: 10000 });
  const items = data?.items ?? [];
  return (
    <div className="mx-auto max-w-7xl">
      <PageHeader eyebrow="Agents" title="Connected agents"
        description="Every agent AgentTrace knows about, built-in or connected through the SDK. Capabilities are granted by the server: an agent can declare REPLAY or OPTIMIZE, but only trusted adapters installed in AgentTrace make them real." />
      <ErrorBox error={error} onRetry={reload} />
      <div className="grid gap-5 lg:grid-cols-[1fr_440px]">
        <Card className="min-w-0">
          <CardHeader title="Agent directory" subtitle={`${items.length} registered`} />
          {loading && !data ? <LoadingBlock rows={4} /> : items.length === 0 ? <Empty title="No agents yet" icon={<Bot className="h-6 w-6" />}>Connect one with the SDK snippet.</Empty> : (
            <div className="overflow-x-auto"><table className="w-full min-w-[720px]">
              <thead className="border-b border-line"><tr><Th>Agent</Th><Th>Capability</Th><Th>Integration</Th><Th className="text-right">Runs</Th><Th>Last run</Th></tr></thead>
              <tbody className="divide-y divide-line">{items.map((a) => (
                <tr key={a.agent_id} className="align-top hover:bg-panel-2/60">
                  <Td><Link href={`/agents/${a.agent_id}`} className="font-medium hover:text-accent">{a.display_name}</Link>
                    <div className="font-mono text-[11px] text-faint">{a.agent_id} · v{a.agent_version}{a.framework ? ` · ${a.framework}` : ""}</div></Td>
                  <Td><CapabilityBadges level={a.effective_level} declared={a.declared_capabilities} /></Td>
                  <Td><Badge tone={a.integration === "builtin" ? "neutral" : "accent"}>{a.integration === "builtin" ? "built-in" : `SDK ${a.sdk_version ?? ""}`}</Badge></Td>
                  <Td className="text-right tabular-nums">{a.stats?.runs ?? 0}</Td>
                  <Td className="text-xs text-muted">{a.stats?.last_run_at ? ago(a.stats.last_run_at) : "never"}</Td>
                </tr>))}</tbody></table></div>
          )}
        </Card>
        <Card className="self-start">
          <CardHeader title={<span className="flex items-center gap-2"><Plug className="h-4 w-4 text-accent" />Connect an agent</span>} subtitle="Python, no AgentTrace backend imports" />
          <div className="space-y-3 px-5 py-4 text-sm">
            <pre className="overflow-x-auto rounded-lg border border-line bg-bg p-3 font-mono text-[11px] leading-relaxed text-muted">{SNIPPET}</pre>
            <p className="text-xs text-muted">Install with <code className="font-mono">pip install -e sdk</code>. A runnable example lives in <code className="font-mono">examples/inventory_agent</code>.</p>
            <InfoNote>New agents start at <b>Observe</b>. Replay needs a trusted sandbox adapter (simulator, state snapshot, tool isolation); Optimize additionally needs typed configuration knobs and evaluation contracts. Both are installed in AgentTrace&apos;s code, never granted by the agent itself.</InfoNote>
          </div>
        </Card>
      </div>
    </div>
  );
}
