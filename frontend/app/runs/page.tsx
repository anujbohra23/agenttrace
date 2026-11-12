"use client";

import { useEffect, useState } from "react";
import { ListTree, Search } from "lucide-react";
import { api, type AgentReg, type Page, type TraceSummary } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { Button, ButtonLink, Card, Empty, ErrorBox, LoadingBlock, PageHeader, Select } from "@/components/ui";
import TraceTable from "@/components/TraceTable";

const LIMIT = 25;

export default function RunsPage() {
  const [q, setQ] = useState("");
  const [debounced, setDebounced] = useState("");
  const [agent, setAgent] = useState("research_agent");
  const [status, setStatus] = useState("");
  const [issues, setIssues] = useState("");
  const [origin, setOrigin] = useState("");
  const [offset, setOffset] = useState(0);
  useEffect(() => { const t = setTimeout(() => { setDebounced(q); setOffset(0); }, 300); return () => clearTimeout(t); }, [q]);

  const params = new URLSearchParams({ limit: String(LIMIT), offset: String(offset) });
  if (agent) params.set("agent_id", agent);
  if (status) params.set("status", status);
  if (debounced) params.set("q", debounced);
  if (issues) params.set("has_errors", "true");
  if (origin === "synthetic") params.set("synthetic", "true");
  if (origin === "organic") params.set("synthetic", "false");
  const qs = params.toString();
  const { data, error, loading, reload } = useResource(() => api.get<Page<TraceSummary>>(`/traces?${qs}`), [qs], { pollMs: 5000 });
  const agents = useResource(() => api.get<{ items: AgentReg[] }>("/v3/agents"), []);
  const total = data?.total ?? 0;

  return (
    <div className="mx-auto max-w-7xl">
      <PageHeader eyebrow="Run explorer" title="Every recorded execution"
        description="Each row is one trace: the full record of an agent run, persisted in PostgreSQL. Filter by agent, status or text and open a trace to see every span." />
      <Card className="mb-4 p-3">
        <div className="grid gap-3 md:grid-cols-[1fr_repeat(4,180px)]">
          <label className="relative block">
            <span className="sr-only">Search</span>
            <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-faint" />
            <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search question, answer or trace id…"
              className="h-9 w-full rounded-lg border border-line-2 bg-panel-2 pl-8 pr-3 text-sm outline-none placeholder:text-faint focus:border-accent" />
          </label>
          <Select value={agent} onChange={(v) => { setAgent(v); setOffset(0); }} options={[
            ...(agents.data?.items ?? [{ agent_id: "research_agent", display_name: "Research Agent" } as AgentReg]).map((a) => ({ value: a.agent_id, label: a.display_name })),
            { value: "", label: "All agents" }]} />
          <Select value={status} onChange={(v) => { setStatus(v); setOffset(0); }} options={[
            { value: "", label: "Any status" }, { value: "COMPLETED", label: "Completed" }, { value: "FAILED", label: "Failed" },
            { value: "TIMED_OUT", label: "Timed out" }, { value: "RUNNING", label: "Running" }]} />
          <Select value={issues} onChange={(v) => { setIssues(v); setOffset(0); }} options={[
            { value: "", label: "All runs" }, { value: "1", label: "With errors / issues" }]} />
          <Select value={origin} onChange={(v) => { setOrigin(v); setOffset(0); }} options={[
            { value: "", label: "Organic + synthetic" }, { value: "organic", label: "Organic only" }, { value: "synthetic", label: "Synthetic faults only" }]} />
        </div>
      </Card>
      <ErrorBox error={error} onRetry={reload} title="Could not load traces" />
      <Card>
        {loading && !data ? <LoadingBlock rows={6} /> : data && data.items.length === 0 ? (
          <Empty title="No traces match these filters" icon={<ListTree className="h-6 w-6" />} action={<ButtonLink href="/playground" variant="primary">Run the agent</ButtonLink>}>
            Try clearing the filters, or start a new execution.
          </Empty>
        ) : data && <TraceTable traces={data.items} />}
        {data && total > 0 && (
          <div className="flex items-center justify-between border-t border-line px-4 py-2.5 text-xs text-muted">
            <span>{offset + 1}–{Math.min(offset + LIMIT, total)} of {total}</span>
            <div className="flex gap-2">
              <Button size="sm" variant="secondary" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - LIMIT))}>Previous</Button>
              <Button size="sm" variant="secondary" disabled={offset + LIMIT >= total} onClick={() => setOffset(offset + LIMIT)}>Next</Button>
            </div>
          </div>
        )}
      </Card>
    </div>
  );
}
