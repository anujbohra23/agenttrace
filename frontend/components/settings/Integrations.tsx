"use client";

// W5: Settings → Integrations. How to connect each kind of agent, which keys it needs and what they may do, the names
// a developer configures (never secret values), troubleshooting, and the connection state for an agent and source as
// the server reports it. Nothing here runs code or holds a credential.

import Link from "next/link";
import { useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { CheckCircle2, CircleDashed, Plug } from "lucide-react";
import { ApiError } from "@/lib/api";
import { ID_RE, onboardingApi, type OnboardingStatus } from "@/lib/onboarding";
import { connectionState, GUIDES, KEY_BINDING, SETTINGS, TROUBLESHOOTING, type Guide } from "@/lib/integrations";
import { Badge, Button, Card, CardHeader, ErrorBox, InfoNote, Tabs, Td, Th } from "@/components/ui";

function Code({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="relative">
      <pre className="prose-preview overflow-x-auto rounded-lg border border-line bg-bg p-3 pr-16 font-mono text-xs" aria-label={label}>{text}</pre>
      <button type="button" className="absolute right-2 top-2 rounded border border-line px-1.5 text-[11px] text-muted hover:text-fg"
        onClick={async () => { try { await navigator.clipboard.writeText(text); setCopied(true); } catch { setCopied(false); } }}>
        {copied ? "copied" : "copy"}</button>
    </div>
  );
}

function ConnectionCheck() {
  const sp = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const [agent, setAgent] = useState(sp.get("agent") ?? "");
  const [source, setSource] = useState(sp.get("source") ?? "");
  const [status, setStatus] = useState<OnboardingStatus | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const valid = ID_RE.test(agent) && ID_RE.test(source);
  const conn = connectionState(status);
  const check = async () => {
    if (!valid) return;
    setBusy(true); setError(null);
    try {
      setStatus(await onboardingApi.status(agent, source));
      router.replace(`${pathname}?agent=${encodeURIComponent(agent)}&source=${encodeURIComponent(source)}`, { scroll: false });
    } catch (e) { setError(e as ApiError); setStatus(null); } finally { setBusy(false); }
  };
  return (
    <Card data-testid="connection-check">
      <CardHeader title="Connection status" subtitle="What the server has received for an agent and source. Shown only after you check; never assumed." />
      <div className="space-y-3 px-4 pb-4 text-sm">
        <form className="flex flex-wrap items-end gap-3" onSubmit={(e) => { e.preventDefault(); void check(); }}>
          <label className="text-xs">Agent id<input aria-label="Agent id" value={agent} onChange={(e) => setAgent(e.target.value.trim())} placeholder="support-triage"
            className="mt-1 block w-48 rounded-lg border border-line-2 bg-panel-2 px-2 py-1.5 font-mono text-xs" /></label>
          <label className="text-xs">Source<input aria-label="Source" value={source} onChange={(e) => setSource(e.target.value.trim())} placeholder="support-prod"
            className="mt-1 block w-48 rounded-lg border border-line-2 bg-panel-2 px-2 py-1.5 font-mono text-xs" /></label>
          <Button type="submit" size="sm" disabled={!valid || busy}>Check</Button>
        </form>
        {(agent || source) && !valid && <p className="text-xs text-bad">Use lowercase letters, digits and . _ : - (up to 64 characters).</p>}
        {error && <ErrorBox error={error} title={error.status === 403 ? "You can't check this source" : "Status not available"} />}
        {conn && status && (
          <div className="space-y-1" data-testid="connection-state" data-state={conn.state}>
            <p className="flex items-center gap-2">{conn.state === "confirmed" ? <CheckCircle2 className="h-4 w-4 text-ok" aria-hidden /> : <CircleDashed className="h-4 w-4 text-faint" aria-hidden />}
              <span className={conn.state === "confirmed" ? "text-ok" : "text-muted"}>{conn.label}</span><Badge>server-confirmed</Badge></p>
            {status.traces.last && <p className="text-xs">Last trace: <Link className="text-accent hover:underline" href={`/runs/${status.traces.last.id}`}>{status.traces.last.id.slice(0, 12)}</Link> ({status.traces.last.status.toLowerCase()})</p>}
            <p className="text-xs text-muted">{status.datasets.length} dataset(s) · {status.evaluations.length} evaluation(s) for this source ·{" "}
              <Link className="text-accent hover:underline" href={`/onboarding?agent=${encodeURIComponent(agent)}&source=${encodeURIComponent(source)}`}>continue in Get started</Link></p>
          </div>)}
      </div>
    </Card>
  );
}

function GuideCard({ g }: { g: Guide }) {
  return (
    <div className="space-y-3" data-testid={`guide-${g.key}`}>
      <p className="text-sm"><span className="text-muted">Records: </span>{g.records}.</p>
      <p className="text-xs text-muted">Key: <b className="text-fg">{g.keyType}</b> · Example: <code>{g.example}</code></p>
      <Code label={`${g.title} install`} text={g.install} />
      <Code label={`${g.title} snippet`} text={g.snippet} />
    </div>
  );
}

export function Integrations() {
  const [tab, setTab] = useState<Guide["key"]>("python");
  const g = GUIDES.find((x) => x.key === tab)!;
  return (
    <div className="space-y-5">
      <InfoNote>Your agent keeps running in your environment: it sends telemetry with the SDK, and your own runner runs evaluations.
        AgentTrace never runs, hosts or proxies your code, and it never shows an existing key.</InfoNote>
      <ConnectionCheck />
      <Card>
        <CardHeader title={<span className="inline-flex items-center gap-2"><Plug className="h-4 w-4 text-faint" aria-hidden />Integration guides</span>}
          subtitle="Snippets use the SDK's real API; complete examples are in examples/onboarding"
          right={<Tabs value={tab} onChange={setTab} tabs={GUIDES.map((x) => ({ value: x.key, label: x.title }))} />} />
        <div className="px-4 pb-4"><GuideCard g={g} /></div>
      </Card>
      <div className="grid gap-5 lg:grid-cols-2">
        <Card>
          <CardHeader title="Keys and what they may do" subtitle="Both are bound to one source (and its agents); secrets are shown once, at creation" />
          <div className="overflow-x-auto"><table className="w-full text-xs" data-testid="key-binding">
            <thead><tr><Th>Key</Th><Th>Used by</Th><Th>Can</Th><Th>Cannot</Th></tr></thead>
            <tbody className="divide-y divide-line">{KEY_BINDING.map((k) => <tr key={k.type}><Td className="font-mono">{k.type}</Td><Td>{k.usedBy}</Td><Td>{k.can}</Td><Td className="text-muted">{k.cannot}</Td></tr>)}</tbody>
          </table></div>
          <p className="px-4 py-2 text-xs text-muted">Create keys in <Link className="text-accent hover:underline" href="/admin?tab=keys">Administration → API keys</Link> (signed-in deployments) or with <code>python -m app.keys create</code> on the AgentTrace host.</p>
        </Card>
        <Card>
          <CardHeader title="Settings you configure" subtitle="Names only; values that are secrets live in private files" />
          <div className="overflow-x-auto"><table className="w-full text-xs">
            <thead><tr><Th>Name</Th><Th>Where</Th><Th>Meaning</Th></tr></thead>
            <tbody className="divide-y divide-line">{SETTINGS.map((s) => <tr key={s.name}><Td className="font-mono">{s.name}</Td><Td>{s.where}</Td><Td className="text-muted">{s.meaning}</Td></tr>)}</tbody>
          </table></div>
        </Card>
      </div>
      <Card>
        <CardHeader title="Troubleshooting" />
        <div className="overflow-x-auto"><table className="w-full text-xs" data-testid="troubleshooting">
          <thead><tr><Th>Symptom</Th><Th>Cause and fix</Th></tr></thead>
          <tbody className="divide-y divide-line">{TROUBLESHOOTING.map((t) => <tr key={t.symptom}><Td className="font-mono">{t.symptom}</Td><Td className="text-muted">{t.cause}</Td></tr>)}</tbody>
        </table></div>
      </Card>
      <Card>
        <CardHeader title="After you connect" />
        <ul className="grid gap-2 px-4 pb-4 text-sm sm:grid-cols-2 lg:grid-cols-4">
          <li><Link className="text-accent hover:underline" href="/runs">Traces</Link><div className="text-xs text-muted">inspect what each run did</div></li>
          <li><Link className="text-accent hover:underline" href="/agent-evaluations">Evaluations</Link><div className="text-xs text-muted">scores and gate verdicts</div></li>
          <li><Link className="text-accent hover:underline" href="/improve">Improvements</Link><div className="text-xs text-muted">diagnoses, proposals, experiments</div></li>
          <li><Link className="text-accent hover:underline" href="/release">Release readiness</Link><div className="text-xs text-muted">held-out validation and reviewed releases</div></li>
        </ul>
      </Card>
    </div>
  );
}
