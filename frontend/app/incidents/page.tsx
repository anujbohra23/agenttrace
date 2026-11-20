"use client";

import Link from "next/link";
import { useState } from "react";
import { GitFork, Siren } from "lucide-react";
import { api, type ApiError, type IncidentT, type Localization } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { ago } from "@/lib/format";
import { Badge, Button, Card, CardHeader, Empty, ErrorBox, InfoNote, LoadingBlock, PageHeader, Select, Tabs } from "@/components/ui";

type WfCase = { case_key: string; company: string; year: number; tags: string[]; injected: boolean };
type WfRun = { trace_id: string; case_key: string; correct: boolean; output: { answer: string } | null; policy_failures: string[];
  localization: Pick<Localization, "status" | "root"> };
const PRESETS: Record<string, { label: string; config: Record<string, unknown> }> = {
  active: { label: "active approved configuration", config: {} },
  default: { label: "v1 defaults (loose period, no units)", config: { period_match: "loose", unit_mode: "omit", prefer_latest_source: false, unit_handling: "assume_same", abstain_on_missing_units: false } },
  units: { label: "strict period + units, analyst assumes same units", config: { period_match: "strict", unit_mode: "attach" } },
  safe: { label: "strict, units, latest source, normalise, abstain", config: { period_match: "strict", unit_mode: "attach", prefer_latest_source: true, unit_handling: "normalize", abstain_on_missing_units: true } },
};

export default function IncidentsPage() {
  const [status, setStatus] = useState<"open" | "acknowledged" | "resolved">("open");
  const inc = useResource(() => api.get<{ items: IncidentT[]; counts: Record<string, number> }>(`/v3/incidents?status=${status}`), [status], { pollMs: 10000 });
  const cases = useResource(() => api.get<{ items: WfCase[] }>("/v3/workflow/cases"), []);
  const [caseKey, setCaseKey] = useState("fw-kestrel");
  const [preset, setPreset] = useState("default");
  const [runs, setRuns] = useState<(WfRun & { preset: string })[]>([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<ApiError | null>(null);

  async function run() {
    setBusy(true); setErr(null);
    try { const r = await api.post<WfRun>("/v3/workflow/run", { case_key: caseKey, config: PRESETS[preset].config, use_active: preset === "active" }); setRuns((x) => [{ ...r, preset }, ...x].slice(0, 10)); inc.reload(); }
    catch (e) { setErr(e as ApiError); } finally { setBusy(false); }
  }
  async function move(id: string, to: string) {
    try { await api.post(`/v3/incidents/${id}/status`, { status: to }); inc.reload(); } catch (e) { setErr(e as ApiError); }
  }

  return (
    <div className="mx-auto max-w-7xl">
      <PageHeader eyebrow="Incidents" title="Reliability incidents"
        description="Opened automatically from deterministic evidence: critical policy violations and handoff corruption localized by lineage checks. Each incident states its basis; AI diagnoses are kept separate and labelled as hypotheses." />
      <ErrorBox error={inc.error ?? err} onRetry={inc.reload} />
      <div className="grid gap-5 lg:grid-cols-[1fr_400px]">
        <Card className="min-w-0">
          <CardHeader title={<span className="flex items-center gap-2"><Siren className="h-4 w-4 text-bad" />Incidents</span>}
            right={<Tabs value={status} onChange={setStatus} tabs={(["open", "acknowledged", "resolved"] as const).map((s) => ({ value: s, label: `${s} ${inc.data?.counts?.[s] ?? 0}` }))} />} />
          {!inc.data ? <LoadingBlock rows={4} /> : inc.data.items.length === 0 ? <Empty title={`No ${status} incidents`} /> : (
            <ul className="divide-y divide-line">{inc.data.items.map((i) => (
              <li key={i.id} className="px-5 py-3 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone={i.severity === "critical" ? "bad" : i.severity === "high" ? "warn" : "neutral"}>{i.severity}</Badge>
                  <Badge tone={i.kind === "policy_violation" ? "accent" : "violet"}>{i.kind.replace("_", " ")}</Badge>
                  <Link href={`/runs/${i.trace_id}${i.root_cause?.span_id ? `?span=${i.root_cause.span_id as string}` : ""}`} className="font-medium hover:text-accent">{i.title}</Link>
                  <span className="text-xs text-faint">{i.agent_id} · {ago(i.created_at)}</span>
                </div>
                <p className="mt-1 text-xs text-muted">{i.summary}</p>
                <div className="mt-1.5 flex items-center gap-2 text-[11px] text-faint">basis: {i.basis.replace("_", " ")}
                  {i.status !== "acknowledged" && i.status !== "resolved" && <Button scope="operate" size="sm" variant="secondary" onClick={() => move(i.id, "acknowledged")}>Acknowledge</Button>}
                  {i.status !== "resolved" && <Button scope="operate" size="sm" variant="secondary" onClick={() => move(i.id, "resolved")}>Resolve</Button>}
                  {i.status === "resolved" && <Button scope="operate" size="sm" variant="secondary" onClick={() => move(i.id, "open")}>Reopen</Button>}</div>
              </li>))}</ul>)}
        </Card>
        <Card className="self-start">
          <CardHeader title={<span className="flex items-center gap-2"><GitFork className="h-4 w-4 text-accent" />Run the multi-agent workflow</span>} subtitle="Researcher → Analyst → Writer on a synthetic corpus" />
          <div className="space-y-3 px-5 py-4 text-sm">
            <Select label="Case" value={caseKey} onChange={setCaseKey} options={(cases.data?.items ?? []).map((c) => ({ value: c.case_key, label: `${c.case_key}${c.injected ? " (injected fault)" : ""}` }))} />
            <Select label="Configuration" value={preset} onChange={setPreset} options={Object.entries(PRESETS).map(([k, v]) => ({ value: k, label: v.label }))} />
            <Button scope="operate" onClick={run} disabled={busy}>{busy ? "Running…" : "Run"}</Button>
            <InfoNote>Fictional companies and numbers. Injected faults are applied as if the named agent produced the bad value; the localizer never reads the injection.</InfoNote>
            {runs.map((r) => (
              <div key={r.trace_id} className="rounded-lg border border-line p-2 text-xs">
                <div className="flex items-center gap-1.5"><Badge tone={r.correct ? "ok" : "bad"}>{r.correct ? "correct" : "incorrect"}</Badge>
                  <Link href={`/runs/${r.trace_id}`} className="font-mono hover:text-accent">{r.case_key}</Link><span className="text-faint">{r.preset}</span></div>
                <div className="mt-1 text-muted">{r.output?.answer}</div>
                {r.localization.root && <div className="mt-1"><Badge tone={r.localization.status === "corruption_found" ? "bad" : "warn"}>{r.localization.status}</Badge> {r.localization.root.agent}.{r.localization.root.field}</div>}
              </div>))}
          </div>
        </Card>
      </div>
    </div>
  );
}
