"use client";

// W1: Observe → Traces. Every filter is applied by the API (GET /api/traces) and kept in the URL, so a filtered view
// can be shared and survives back/forward. Counts and pages come from the server; nothing is filtered client-side.

import { Suspense, useEffect, useMemo, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { ListTree, Lock, Search, X } from "lucide-react";
import { api, ApiError, type AgentReg, type Page, type TraceSummary } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { apiQuery, DEFAULT_FILTERS, filtersFromSearch, filtersToSearch, PAGE_SIZES, SINCE_OPTIONS, type TraceFilters } from "@/lib/traces";
import { Button, ButtonLink, Card, Empty, ErrorBox, LoadingBlock, PageHeader, Select } from "@/components/ui";
import TraceTable from "@/components/TraceTable";

function TraceExplorer() {
  const router = useRouter();
  const pathname = usePathname();
  const sp = useSearchParams();
  const f = useMemo(() => filtersFromSearch(new URLSearchParams(sp.toString())), [sp]);
  const [q, setQ] = useState(f.q);
  useEffect(() => { setQ(f.q); }, [f.q]);

  const set = (patch: Partial<TraceFilters>) => {
    const next = { ...f, page: 0, ...patch };
    const qs = filtersToSearch(next);
    router.replace(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
  };
  useEffect(() => {
    if (q === f.q) return;
    const t = setTimeout(() => set({ q: q.trim() }), 300);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [q]);

  const query = apiQuery(f);
  const { data, error, loading, reload } = useResource(() => api.get<Page<TraceSummary>>(`/traces?${query}`), [query],
    { pollMs: f.page === 0 ? 5000 : undefined });
  const agents = useResource(() => api.get<{ items: AgentReg[] }>("/v3/agents"), []);
  const total = data?.total ?? 0;
  const first = f.page * f.size;
  const filtered = filtersToSearch({ ...f, page: 0, size: DEFAULT_FILTERS.size }) !== "";
  const refused = error instanceof ApiError && (error.status === 401 || error.status === 403);

  return (
    <div className="mx-auto max-w-7xl">
      <PageHeader title="Traces" description="Every recorded execution, newest first. Filters are applied by the server; open a trace to see its spans, guardrail decisions and evaluation evidence." />
      <Card className="mb-4 p-3">
        <form role="search" aria-label="Filter traces" onSubmit={(e) => { e.preventDefault(); set({ q: q.trim() }); }}
          className="grid gap-3 sm:grid-cols-2 lg:grid-cols-[minmax(220px,1fr)_repeat(5,minmax(0,170px))]">
          <label className="relative block self-end sm:col-span-2 lg:col-span-1">
            <span className="sr-only">Search traces</span>
            <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-faint" aria-hidden />
            <input value={q} onChange={(e) => setQ(e.target.value)} maxLength={200} placeholder="Search question, answer or trace id…"
              className="h-9 w-full rounded-lg border border-line-2 bg-panel-2 pl-8 pr-3 text-sm outline-none placeholder:text-faint focus:border-accent" />
          </label>
          <Select label="Agent" value={f.agent} onChange={(v) => set({ agent: v })} options={[
            { value: "", label: "All agents" },
            ...(agents.data?.items ?? []).map((a) => ({ value: a.agent_id, label: a.display_name })),
            ...(f.agent && !agents.data?.items.some((a) => a.agent_id === f.agent) ? [{ value: f.agent, label: f.agent }] : [])]} />
          <Select label="Status" value={f.status} onChange={(v) => set({ status: v })} options={[
            { value: "", label: "Any status" }, { value: "COMPLETED", label: "Completed" }, { value: "FAILED", label: "Failed" },
            { value: "TIMED_OUT", label: "Timed out" }, { value: "RUNNING", label: "Running" }]} />
          <Select label="Started" value={f.since} onChange={(v) => set({ since: v })} options={SINCE_OPTIONS.map((o) => ({ ...o }))} />
          <Select label="Problems" value={f.issues ? "1" : ""} onChange={(v) => set({ issues: v === "1" })} options={[
            { value: "", label: "All runs" }, { value: "1", label: "With errors or issues" }]} />
          <Select label="Origin" value={f.origin} onChange={(v) => set({ origin: v })} options={[
            { value: "", label: "Organic + synthetic" }, { value: "organic", label: "Organic only" }, { value: "synthetic", label: "Synthetic faults only" }]} />
        </form>
        {filtered && (
          <div className="mt-2 flex justify-end">
            <Button size="sm" variant="ghost" onClick={() => { setQ(""); router.replace(pathname, { scroll: false }); }}><X className="h-3.5 w-3.5" />Clear filters</Button>
          </div>
        )}
      </Card>
      {refused ? (
        <Card><Empty title="You can't view traces" icon={<Lock className="h-6 w-6" />}>
          {error.message} The API decides who may read traces; ask an administrator for the read role.</Empty></Card>
      ) : (
        <>
          <ErrorBox error={error} onRetry={reload} title="Could not load traces" />
          <Card>
            {loading && !data ? <LoadingBlock rows={6} label="Loading traces" /> : data && data.items.length === 0 ? (
              filtered ? <Empty title="No traces match these filters" icon={<ListTree className="h-6 w-6" />}>Clear or widen the filters.</Empty>
                : <Empty title="No traces recorded yet" icon={<ListTree className="h-6 w-6" />} action={<ButtonLink href="/onboarding" variant="primary">Connect an agent</ButtonLink>}>
                    Traces appear here when an agent sends them through the SDK or the runner.</Empty>
            ) : data && <TraceTable traces={data.items} />}
            {data && total > 0 && (
              <nav aria-label="Pagination" className="flex flex-wrap items-center justify-between gap-2 border-t border-line px-4 py-2.5 text-xs text-muted">
                <span aria-live="polite">{first + 1}–{Math.min(first + f.size, total)} of {total}{f.page === 0 ? " · refreshes every 5 s" : ""}</span>
                <div className="flex items-center gap-2">
                  <label className="flex items-center gap-1.5">Per page
                    <select value={f.size} onChange={(e) => set({ size: Number(e.target.value) })} aria-label="Traces per page"
                      className="h-7 rounded-md border border-line-2 bg-panel-2 px-1.5 text-xs text-fg">
                      {PAGE_SIZES.map((n) => <option key={n} value={n}>{n}</option>)}
                    </select>
                  </label>
                  <Button size="sm" variant="secondary" disabled={f.page === 0} onClick={() => set({ page: f.page - 1 })}>Previous</Button>
                  <Button size="sm" variant="secondary" disabled={first + f.size >= total} onClick={() => set({ page: f.page + 1 })}>Next</Button>
                </div>
              </nav>
            )}
          </Card>
        </>
      )}
    </div>
  );
}

export default function RunsPage() {
  return <Suspense fallback={<LoadingBlock rows={6} label="Loading traces" />}><TraceExplorer /></Suspense>;
}
