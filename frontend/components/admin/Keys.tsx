"use client";

// S1.3c: API keys. Listing shows bindings, scopes, expiry (non-expiring keys are flagged), last use and state. Create
// and rotate return the secret once (SecretOnce); the backend applies the S1.2 validation and requires a recent
// sign-in (the re-authentication prompt appears automatically, from lib/api.ts).

import { useMemo, useState } from "react";
import { AlertTriangle } from "lucide-react";
import { Badge, Button, Card, CardHeader, ErrorBox, Skeleton } from "@/components/ui";
import { SecretOnce } from "@/components/admin/SecretOnce";
import { ApiError } from "@/lib/api";
import { adminApi, KEY_TYPE_SCOPES, splitNames, type ApiKeyInfo, type KeyWithSecret, type NewKey } from "@/lib/admin";
import { ago } from "@/lib/format";
import { useResource } from "@/lib/hooks";

type CreatableType = NewKey["type"];

export function buildNewKey(f: { name: string; type: CreatableType; sources: string; agents: string; scopes: string[];
                                 days: number; noExpiry: boolean; reason: string }): NewKey {
  return {
    name: f.name.trim(), type: f.type, sources: f.type === "service" ? [] : splitNames(f.sources),
    agents: f.type === "service" || !f.agents.trim() ? null : splitNames(f.agents), scopes: f.scopes,
    expires_days: f.noExpiry ? null : f.days, no_expiry_reason: f.noExpiry ? f.reason.trim() : null,
  };
}

export function createProblem(k: NewKey): string | null {
  if (!k.name) return "Give the key a name.";
  if (k.type !== "service" && k.sources.length === 0) return "Bind the key to at least one source.";
  if (k.scopes.length === 0) return "Choose at least one scope.";
  if (k.no_expiry_reason !== null && !k.no_expiry_reason) return "A key that never expires needs a recorded reason.";
  if (k.expires_days !== null && (k.expires_days < 1 || k.expires_days > 3650)) return "Expiry must be 1 to 3650 days.";
  return null;
}

export function KeyCreateForm({ onCreated, knownSources }: { onCreated: (r: KeyWithSecret) => void; knownSources: string[] }) {
  const [name, setName] = useState("");
  const [type, setType] = useState<CreatableType>("sdk");
  const [sources, setSources] = useState("");
  const [agents, setAgents] = useState("");
  const [scopes, setScopes] = useState<string[]>(KEY_TYPE_SCOPES.sdk.defaults);
  const [days, setDays] = useState(90);
  const [noExpiry, setNoExpiry] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  const draft = buildNewKey({ name, type, sources, agents, scopes, days, noExpiry, reason });
  const problem = createProblem(draft);
  const spec = KEY_TYPE_SCOPES[type];
  async function submit() {
    setBusy(true);
    setError(null);
    try {
      onCreated(await adminApi.createKey(draft));
      setName(""); setSources(""); setAgents(""); setNoExpiry(false); setReason("");
    } catch (e) {
      setError(e instanceof ApiError ? e : new ApiError(0, String(e)));
    } finally {
      setBusy(false);
    }
  }
  const input = "mt-1 block h-9 rounded-md border border-line-2 bg-bg px-2 text-sm";
  return (
    <Card>
      <CardHeader title="Create an API key" subtitle={spec.note} />
      <form className="space-y-3 px-4 pb-4" data-testid="key-create" onSubmit={(e) => { e.preventDefault(); if (!problem) void submit(); }}>
        <div className="flex flex-wrap gap-3">
          <label className="text-xs text-muted">Name<input aria-label="Key name" value={name} onChange={(e) => setName(e.target.value)} className={`${input} w-56`} /></label>
          <label className="text-xs text-muted">Type<select aria-label="Key type" value={type} className={input}
            onChange={(e) => { const t = e.target.value as CreatableType; setType(t); setScopes(KEY_TYPE_SCOPES[t].defaults); }}>
            <option value="sdk">sdk</option><option value="runner">runner</option><option value="service">service</option></select></label>
          {type !== "service" && <>
            <label className="text-xs text-muted">Sources (comma-separated)<input aria-label="Key sources" list="known-sources" value={sources}
              onChange={(e) => setSources(e.target.value)} className={`${input} w-72`} placeholder="orders-prod" /></label>
            <datalist id="known-sources">{knownSources.map((s) => <option key={s} value={s} />)}</datalist>
            <label className="text-xs text-muted">Agents (optional)<input aria-label="Key agents" value={agents}
              onChange={(e) => setAgents(e.target.value)} className={`${input} w-56`} placeholder="any agent" /></label>
          </>}
        </div>
        <fieldset className="flex flex-wrap items-center gap-4 text-sm">
          <legend className="mb-1 text-xs text-muted">Scopes (limited by the key type)</legend>
          {spec.scopes.map((s) => (
            <label key={s} className="flex items-center gap-1.5">
              <input type="checkbox" checked={scopes.includes(s)}
                     onChange={(e) => setScopes(e.target.checked ? [...scopes, s] : scopes.filter((x) => x !== s))} />{s}
            </label>))}
        </fieldset>
        <div className="flex flex-wrap items-end gap-3">
          {!noExpiry && <label className="text-xs text-muted">Expires after (days)<input aria-label="Key expiry days" type="number" min={1} max={3650}
            value={days} onChange={(e) => setDays(Number(e.target.value))} className={`${input} w-28`} /></label>}
          <label className="flex items-center gap-1.5 text-sm"><input type="checkbox" checked={noExpiry} onChange={(e) => setNoExpiry(e.target.checked)} />Never expires</label>
          {noExpiry && <label className="text-xs text-warn">Reason (recorded and shown on the key)<input aria-label="No expiry reason" value={reason}
            onChange={(e) => setReason(e.target.value)} className={`${input} w-80 border-warn/40`} /></label>}
        </div>
        {noExpiry && <p className="flex items-center gap-1.5 text-xs text-warn"><AlertTriangle className="h-3.5 w-3.5" />
          A non-expiring key stays valid until someone revokes it. Prefer an expiry and rotation.</p>}
        <div className="flex items-center gap-3">
          <Button type="submit" disabled={!!problem || busy}>{busy ? "Creating…" : "Create key"}</Button>
          {problem && name && <span className="text-xs text-faint">{problem}</span>}
        </div>
        {error && <ErrorBox error={error} title="Key not created" />}
      </form>
    </Card>
  );
}

function Expiry({ k }: { k: ApiKeyInfo }) {
  if (k.non_expiring) {
    return <Badge tone="warn" title={k.expiry_override ?? "legacy key"}>NON-EXPIRING{k.expiry_override ? `: ${k.expiry_override}` : " (legacy)"}</Badge>;
  }
  const d = new Date(k.expires_at!);
  const soon = d.getTime() - Date.now() < 14 * 86400_000;
  return <span className={soon && k.state === "active" ? "text-warn" : "text-muted"}>{d.toLocaleDateString()}</span>;
}

export function KeyRow({ k, busy, onRotate, onRevoke }: { k: ApiKeyInfo; busy: boolean; onRotate: (hours: number) => void; onRevoke: () => void }) {
  const [hours, setHours] = useState(24);
  const active = k.state === "active";
  return (
    <tr className="border-t border-line align-top" data-testid={`key-${k.name}`}>
      <td className="py-2 pr-3"><div className="font-medium">{k.name}</div><div className="font-mono text-[11px] text-faint">{k.prefix ?? "—"}…</div></td>
      <td className="py-2 pr-3"><Badge>{k.type}</Badge></td>
      <td className="py-2 pr-3 text-xs">{k.scopes.join(", ")}</td>
      <td className="py-2 pr-3 text-xs">
        {k.sources ? k.sources.map((s) => <Badge key={s} tone="info" className="mr-1">{s}</Badge>)
          : k.type === "service" ? <span className="text-faint">none (never ingests)</span> : <Badge tone="warn">UNBOUND</Badge>}
        <div className="mt-1 text-faint">agents: {k.agents ? k.agents.join(", ") : "any"}</div>
      </td>
      <td className="py-2 pr-3 text-xs"><Expiry k={k} /></td>
      <td className="py-2 pr-3 text-xs text-muted">{k.last_used_at ? ago(k.last_used_at) : "never"}</td>
      <td className="py-2 pr-3"><Badge tone={active ? "ok" : "bad"}>{k.state}</Badge></td>
      <td className="py-2 text-right">
        {active && k.type !== "legacy" && <span className="inline-flex items-center gap-1">
          <input aria-label={`Grace hours for ${k.name}`} type="number" min={0} max={168} value={hours} onChange={(e) => setHours(Number(e.target.value))}
                 className="h-7 w-14 rounded-md border border-line-2 bg-bg px-1 text-xs" title="hours the old secret keeps working" />
          <Button size="sm" variant="secondary" disabled={busy} onClick={() => onRotate(hours)}>Rotate</Button></span>}
        {active && <Button size="sm" variant="danger" className="ml-1" disabled={busy}
                           onClick={() => { if (window.confirm(`Revoke ${k.name}? Clients using it stop working immediately.`)) onRevoke(); }}>Revoke</Button>}
      </td>
    </tr>
  );
}

export function Keys() {
  const list = useResource(() => adminApi.keys(), []);
  const sources = useResource(() => adminApi.sources(), []);
  const [shown, setShown] = useState<{ secret: string; name: string } | null>(null); // never persisted anywhere
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const known = useMemo(() => (sources.data?.items ?? []).map((s) => s.source), [sources.data]);
  async function act(id: string, fn: () => Promise<unknown>) {
    setBusy(id);
    setError(null);
    try { await fn(); list.reload(); } catch (e) { setError(e instanceof ApiError ? e : new ApiError(0, String(e))); } finally { setBusy(null); }
  }
  const reveal = (r: KeyWithSecret) => { setShown({ secret: r.secret, name: r.key.name }); list.reload(); };
  return (
    <div className="space-y-4">
      <KeyCreateForm onCreated={reveal} knownSources={known} />
      <Card>
        <CardHeader title="API keys" subtitle="Secrets are never shown again after creation. Expired and revoked keys stay listed for audit." />
        <div className="overflow-x-auto px-4 pb-4">
          {error && <div className="mb-3"><ErrorBox error={error} title="Not changed" /></div>}
          {list.error ? <ErrorBox error={list.error} onRetry={list.reload} /> : !list.data ? <Skeleton className="h-24" /> : (
            <table className="w-full text-sm">
              <thead><tr className="text-left text-xs text-faint"><th className="py-2">Name</th><th>Type</th><th>Scopes</th><th>Bound to</th><th>Expires</th><th>Last used</th><th>State</th><th /></tr></thead>
              <tbody>{list.data.items.map((k) => (
                <KeyRow key={k.id} k={k} busy={busy === k.id}
                  onRotate={(h) => act(k.id, async () => reveal(await adminApi.rotateKey(k.id, h)))}
                  onRevoke={() => act(k.id, () => adminApi.revokeKey(k.id))} />))}
              </tbody>
            </table>)}
        </div>
      </Card>
      {shown && <SecretOnce secret={shown.secret} keyName={shown.name} onClose={() => setShown(null)} />}
    </div>
  );
}
