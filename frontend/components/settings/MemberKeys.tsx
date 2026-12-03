"use client";

// P4-C: a member limited to their own sources creates, rotates and revokes SDK and runner keys for those sources.
// The backend enforces every rule (sources subset, sdk/runner only, expiry 1-90 days, recent sign-in, audit); this form
// only explains them before the request. The secret is shown once (SecretOnce) and never kept.

import { useState } from "react";
import { Button, Card, CardHeader, ErrorBox, Skeleton } from "@/components/ui";
import { KeyRow } from "@/components/admin/Keys";
import { SecretOnce } from "@/components/admin/SecretOnce";
import { ApiError } from "@/lib/api";
import { memberApi, memberKeyProblem, MEMBER_KEY_MAX_DAYS, KEY_TYPE_SCOPES, type KeyWithSecret, type NewMemberKey } from "@/lib/admin";
import { useAuth } from "@/lib/auth";
import { useResource } from "@/lib/hooks";

export function MemberKeys() {
  const { me } = useAuth();
  const assigned = me?.sources ?? [];
  const list = useResource(() => memberApi.keys(), []);
  const [name, setName] = useState("");
  const [type, setType] = useState<NewMemberKey["type"]>("sdk");
  const [chosen, setChosen] = useState<string[]>(assigned.length === 1 ? assigned : []);
  const [days, setDays] = useState(30);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const [shown, setShown] = useState<{ secret: string; name: string } | null>(null); // never persisted anywhere
  const draft: NewMemberKey = { name: name.trim(), type, sources: chosen, expires_days: days };
  const problem = memberKeyProblem(draft, assigned);

  async function act(id: string, fn: () => Promise<unknown>) {
    setBusy(id);
    setError(null);
    try { await fn(); list.reload(); } catch (e) { setError(e instanceof ApiError ? e : new ApiError(0, String(e))); } finally { setBusy(null); }
  }
  const reveal = (r: KeyWithSecret) => setShown({ secret: r.secret, name: r.key.name });
  const input = "mt-1 block h-9 rounded-md border border-line-2 bg-bg px-2 text-sm";

  if (!me?.sources) {
    return <Card><CardHeader title="Not available" subtitle="Your account is not limited to particular sources. Administrators manage keys under Administration → API keys." /></Card>;
  }
  return (
    <div className="space-y-4">
      <Card>
        <CardHeader title="Create a key" subtitle={`${KEY_TYPE_SCOPES[type].note} Keys expire after at most ${MEMBER_KEY_MAX_DAYS} days; creating one needs a recent sign-in.`} />
        <form className="space-y-3 px-4 pb-4" data-testid="member-key-create"
              onSubmit={(e) => { e.preventDefault(); if (!problem) void act("create", async () => { reveal(await memberApi.createKey(draft)); setName(""); }); }}>
          <div className="flex flex-wrap gap-3">
            <label className="text-xs text-muted">Name<input aria-label="Key name" value={name} onChange={(e) => setName(e.target.value)} className={`${input} w-56`} placeholder="my-agent-laptop" /></label>
            <label className="text-xs text-muted">Type<select aria-label="Key type" value={type} className={input}
              onChange={(e) => setType(e.target.value as NewMemberKey["type"])}>
              <option value="sdk">sdk (an instrumented agent)</option><option value="runner">runner (evaluations)</option></select></label>
            <label className="text-xs text-muted">Expires after (days)<input aria-label="Key expiry days" type="number" min={1} max={MEMBER_KEY_MAX_DAYS}
              value={days} onChange={(e) => setDays(Number(e.target.value))} className={`${input} w-28`} /></label>
          </div>
          <fieldset className="flex flex-wrap items-center gap-4 text-sm">
            <legend className="mb-1 text-xs text-muted">Sources (yours: assigned by an administrator)</legend>
            {assigned.map((s) => (
              <label key={s} className="flex items-center gap-1.5 font-mono text-xs">
                <input type="checkbox" checked={chosen.includes(s)}
                       onChange={(e) => setChosen(e.target.checked ? [...chosen, s] : chosen.filter((x) => x !== s))} />{s}
              </label>))}
          </fieldset>
          <div className="flex items-center gap-3">
            <Button type="submit" disabled={!!problem || busy === "create"}>{busy === "create" ? "Creating…" : "Create key"}</Button>
            {problem && name && <span className="text-xs text-faint">{problem}</span>}
          </div>
        </form>
      </Card>
      <Card>
        <CardHeader title="Your keys" subtitle="Keys bound only to your sources. Secrets are never shown again after creation; revoked and expired keys stay listed." />
        <div className="overflow-x-auto px-4 pb-4">
          {error && <div className="mb-3"><ErrorBox error={error} title="Not changed" /></div>}
          {list.error ? <ErrorBox error={list.error} onRetry={list.reload} /> : !list.data ? <Skeleton className="h-24" /> : list.data.items.length === 0
            ? <p className="text-sm text-muted">No keys yet. Create one above, then follow Get started to connect your agent.</p> : (
            <table className="w-full text-sm">
              <thead><tr className="text-left text-xs text-faint"><th className="py-2">Name</th><th>Type</th><th>Scopes</th><th>Bound to</th><th>Expires</th><th>Last used</th><th>State</th><th /></tr></thead>
              <tbody>{list.data.items.map((k) => (
                <KeyRow key={k.id} k={k} busy={busy === k.id}
                  onRotate={(h) => act(k.id, async () => reveal(await memberApi.rotateKey(k.id, h)))}
                  onRevoke={() => act(k.id, () => memberApi.revokeKey(k.id))} />))}
              </tbody>
            </table>)}
        </div>
      </Card>
      {shown && <SecretOnce secret={shown.secret} keyName={shown.name} onClose={() => setShown(null)} />}
    </div>
  );
}
