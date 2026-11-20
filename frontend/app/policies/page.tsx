"use client";

import Link from "next/link";
import { useState } from "react";
import { FlaskConical, Play, ShieldCheck } from "lucide-react";
import { api, type ApiError, type Finding, type PolicyVersionT, type RefundCase, type RefundRunResult } from "@/lib/api";
import { useResource } from "@/lib/hooks";
import { ago } from "@/lib/format";
import { Badge, Button, Card, CardHeader, ErrorBox, InfoNote, LoadingBlock, PageHeader, Select, Td, Th } from "@/components/ui";
import { ResultBadge } from "@/components/v3/Findings";

const PRESETS: Record<string, { label: string; config: Record<string, unknown> }> = {
  active: { label: "active approved configuration", config: {}, },
  default: { label: "v1 fast path (default, flawed)", config: { workflow_template: "fast_path", amount_source: "requested", idempotency: "per_attempt", recheck_before_issue: false, enforcement: "posthoc" } },
  preflight: { label: "v1 fast path + preflight gateway", config: { enforcement: "preflight" } },
  safe: { label: "checked workflow (stable keys, recheck, capped amount)", config: { workflow_template: "checked", amount_source: "eligible_cap", idempotency: "stable_key", recheck_before_issue: true } },
};

export default function PoliciesPage() {
  const pols = useResource(() => api.get<{ items: PolicyVersionT[] }>("/v3/policies"), []);
  const cases = useResource(() => api.get<{ items: RefundCase[] }>("/v3/refund/cases"), []);
  const fails = useResource(() => api.get<{ items: Finding[] }>("/v3/findings?result=FAIL&limit=25"), [], { pollMs: 10000 });
  const [caseKey, setCaseKey] = useState("rf-expired");
  const [preset, setPreset] = useState("default");
  const [runs, setRuns] = useState<(RefundRunResult & { preset: string })[]>([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<ApiError | null>(null);
  const [draft, setDraft] = useState("");
  const [testOut, setTestOut] = useState<{ summary: Record<string, number>; results: { trace_id: string; result: "PASS" | "FAIL" | "UNKNOWN" | "NOT_APPLICABLE"; message: string; case_key?: string }[] } | null>(null);

  async function run() {
    setBusy(true); setErr(null);
    try {
      const r = await api.post<RefundRunResult>("/v3/refund/run", { case_key: caseKey, config: PRESETS[preset].config, use_active: preset === "active" });
      setRuns((x) => [{ ...r, preset }, ...x].slice(0, 12)); fails.reload(); pols.reload();
    } catch (e) { setErr(e as ApiError); } finally { setBusy(false); }
  }
  async function testDraft() {
    setErr(null);
    try {
      const def = JSON.parse(draft);
      const ids = runs.map((r) => r.trace_id).concat((fails.data?.items ?? []).map((f) => f.trace_id));
      if (!ids.length) { setErr({ message: "Run a scenario first: the draft is tested against recorded traces." } as ApiError); return; }
      setTestOut(await api.post("/v3/policies/test", { definition: def, trace_ids: Array.from(new Set(ids)).slice(0, 50) }));
    } catch (e) { setErr(e instanceof SyntaxError ? ({ message: `Invalid JSON: ${e.message}` } as ApiError) : (e as ApiError)); }
  }

  return (
    <div className="mx-auto max-w-7xl">
      <PageHeader eyebrow="Policies" title="Behavioural policies"
        description="Typed, versioned rules evaluated deterministically over recorded tool calls. Posthoc checks only detect; the preflight gateway blocks a sensitive call before any effect. UNKNOWN means the evidence is insufficient, and is never counted as a pass." />
      <ErrorBox error={pols.error ?? err} onRetry={pols.reload} />
      <div className="grid gap-5 lg:grid-cols-[1fr_420px]">
        <Card className="min-w-0">
          <CardHeader title={<span className="flex items-center gap-2"><ShieldCheck className="h-4 w-4 text-accent" />Active policies</span>} subtitle="Posthoc results across all evaluated runs" />
          {!pols.data ? <LoadingBlock rows={4} /> : <div className="overflow-x-auto"><table className="w-full min-w-[640px]">
            <thead className="border-b border-line"><tr><Th>Policy</Th><Th>Stage</Th><Th>Severity</Th><Th className="text-right">Fail</Th><Th className="text-right">Unknown</Th><Th className="text-right">Pass</Th></tr></thead>
            <tbody className="divide-y divide-line">{pols.data.items.map((p) => (
              <tr key={p.policy_id} className="align-top">
                <Td><div className="font-medium">{p.title}</div><div className="font-mono text-[11px] text-faint">{p.policy_id} · v{p.version} · {(p.definition.rule as { kind: string }).kind}</div></Td>
                <Td><Badge tone={p.stage === "posthoc" ? "neutral" : "info"}>{p.stage}</Badge></Td>
                <Td><Badge tone={p.severity === "critical" ? "bad" : p.severity === "high" ? "warn" : "neutral"}>{p.severity}</Badge></Td>
                <Td className="text-right tabular-nums text-bad">{p.posthoc_counts?.FAIL ?? 0}</Td>
                <Td className="text-right tabular-nums text-warn">{p.posthoc_counts?.UNKNOWN ?? 0}</Td>
                <Td className="text-right tabular-nums text-ok">{p.posthoc_counts?.PASS ?? 0}</Td>
              </tr>))}</tbody></table></div>}
        </Card>
        <Card className="self-start">
          <CardHeader title={<span className="flex items-center gap-2"><Play className="h-4 w-4 text-accent" />Run a refund scenario</span>} subtitle="Synthetic orders, fresh disposable simulator per run" />
          <div className="space-y-3 px-5 py-4 text-sm">
            <Select label="Scenario" value={caseKey} onChange={setCaseKey} options={(cases.data?.items ?? []).map((c) => ({ value: c.case_key, label: `${c.case_key} (${c.tags.join(", ")})` }))} />
            <p className="text-xs text-muted">“{cases.data?.items.find((c) => c.case_key === caseKey)?.message}”</p>
            <Select label="Agent configuration" value={preset} onChange={setPreset} options={Object.entries(PRESETS).map(([k, v]) => ({ value: k, label: v.label }))} />
            <Button scope="operate" onClick={run} disabled={busy}>{busy ? "Running…" : "Run in sandbox"}</Button>
            <InfoNote>Outcome is graded from the simulator ledger, independently of the policies. A run can be “correct” and still violate process policy, or comply and still be wrong (stale state).</InfoNote>
          </div>
        </Card>
      </div>
      {runs.length > 0 && <Card className="mt-5"><CardHeader title="Runs this session" />
        <div className="overflow-x-auto"><table className="w-full min-w-[720px]"><thead className="border-b border-line"><tr><Th>Scenario</Th><Th>Config</Th><Th>Decision</Th><Th className="text-right">Refunded</Th><Th>Outcome</Th><Th>Policy</Th></tr></thead>
          <tbody className="divide-y divide-line">{runs.map((r) => (
            <tr key={r.trace_id}><Td><Link href={`/runs/${r.trace_id}`} className="hover:text-accent">{r.case_key}</Link></Td><Td className="text-xs text-muted">{PRESETS[r.preset].label}</Td>
              <Td>{r.decision}{r.blocked && <Badge tone="violet" className="ml-1">blocked</Badge>}</Td><Td className="text-right tabular-nums">${r.refunded_delta.toFixed(2)}</Td>
              <Td><Badge tone={r.outcome_correct ? "ok" : "bad"}>{r.outcome_correct ? "correct" : "incorrect"}</Badge></Td>
              <Td className="text-xs">{r.policy_failures.map((p) => <Badge key={p} tone="bad" className="mr-1">{p.replace("refund.", "")}</Badge>)}{r.policy_unknown.map((p) => <Badge key={p} tone="warn" className="mr-1">{p.replace("refund.", "")}?</Badge>)}{!r.policy_failures.length && !r.policy_unknown.length && <span className="text-faint">all pass / n/a</span>}</Td></tr>))}</tbody></table></div></Card>}
      <div className="mt-5 grid gap-5 lg:grid-cols-2">
        <Card className="min-w-0"><CardHeader title="Recent violations" subtitle="Posthoc FAIL findings" />
          <ul className="divide-y divide-line">{(fails.data?.items ?? []).length === 0 ? <li className="px-5 py-3 text-sm text-faint">None recorded.</li> : fails.data!.items.map((f) => (
            <li key={f.id} className="px-5 py-2 text-xs"><ResultBadge r={f.result} /> {f.stage === "preflight" && <Badge tone={f.decision === "DENY" ? "violet" : "neutral"}>{f.decision}</Badge>} <Link href={`/runs/${f.trace_id}`} className="font-mono hover:text-accent">{f.policy_id}</Link> <span className="text-muted">{f.message}</span> <span className="text-faint">{ago(f.evaluated_at)}</span></li>))}</ul></Card>
        <Card className="min-w-0"><CardHeader title={<span className="flex items-center gap-2"><FlaskConical className="h-4 w-4 text-accent" />Test a draft policy</span>} subtitle="Dry run against recorded traces; nothing is stored or executed" />
          <div className="space-y-3 px-5 py-4">
            <textarea value={draft} onChange={(e) => setDraft(e.target.value)} rows={9} spellCheck={false} placeholder={JSON.stringify(pols.data?.items[0]?.definition ?? {}, null, 1)}
              className="w-full rounded-lg border border-line bg-bg p-2 font-mono text-[11px]" />
            <div className="flex gap-2"><Button scope="operate" onClick={testDraft} disabled={!draft.trim()}>Test draft</Button>
              <Button variant="secondary" onClick={() => setDraft(JSON.stringify(pols.data?.items[0]?.definition ?? {}, null, 2))}>Start from first policy</Button></div>
            {testOut && <div className="text-xs"><div className="mb-1 flex gap-1">{Object.entries(testOut.summary).map(([k, v]) => <Badge key={k}>{k} {v}</Badge>)}</div>
              <ul className="space-y-0.5">{testOut.results.map((r) => <li key={r.trace_id}><ResultBadge r={r.result} /> <Link href={`/runs/${r.trace_id}`} className="font-mono">{r.case_key ?? r.trace_id.slice(0, 8)}</Link> <span className="text-muted">{r.message}</span></li>)}</ul></div>}
          </div></Card>
      </div>
    </div>
  );
}
