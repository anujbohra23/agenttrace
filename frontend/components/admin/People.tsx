"use client";

// S1.3c: members (role changes, disable/enable) and invitations. Every rule is the backend's: fresh authentication,
// self-protection, the last active admin, explicit admin confirmation. A refusal is shown as the API explains it.

import { useState } from "react";
import { Badge, Button, Card, CardHeader, ErrorBox, Skeleton } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { adminApi, ROLES, splitNames, type Invitation, type Member, type Role } from "@/lib/admin";
import { useAuth } from "@/lib/auth";
import { ago } from "@/lib/format";
import { useResource } from "@/lib/hooks";

function useAction() {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  async function run(id: string, fn: () => Promise<unknown>, after: () => void) {
    setBusy(id);
    setError(null);
    try {
      await fn();
      after();
    } catch (e) {
      setError(e instanceof ApiError ? e : new ApiError(0, String(e)));
    } finally {
      setBusy(null);
    }
  }
  return { busy, error, run };
}

function MemberRow({ m, self, busy, onRole, onToggle }: {
  m: Member; self: boolean; busy: boolean; onRole: (r: Role) => void; onToggle: () => void;
}) {
  const [role, setRole] = useState<Role>(m.role);
  const changed = role !== m.role;
  return (
    <tr className="border-t border-line" data-testid={`member-${m.email}`}>
      <td className="py-2 pr-3">
        <div className="font-medium">{m.name || m.email}{self && <span className="ml-1.5 text-xs text-faint">(you)</span>}</div>
        <div className="text-xs text-faint">{m.email}</div>
      </td>
      <td className="py-2 pr-3">
        <select aria-label={`Role for ${m.email}`} value={role} disabled={self || busy || m.disabled}
                onChange={(e) => setRole(e.target.value as Role)}
                className="h-8 rounded-md border border-line-2 bg-bg px-2 text-sm">
          {ROLES.map((r) => <option key={r} value={r}>{r}</option>)}
        </select>
        {changed && <Button size="sm" className="ml-2" disabled={busy}
                            onClick={() => { if (role !== "admin" || window.confirm(`Make ${m.email} an administrator?`)) onRole(role); }}>
          Save</Button>}
      </td>
      <td className="py-2 pr-3 text-xs">{m.role === "admin" ? <span className="text-faint">whole workspace</span>
        : m.sources?.length ? m.sources.map((s) => <Badge key={s} tone="info" className="mr-1">{s}</Badge>)
        : <span className="text-faint">whole workspace</span>}</td>
      <td className="py-2 pr-3">{m.disabled ? <Badge tone="bad">disabled</Badge> : <Badge tone="ok">active</Badge>}</td>
      <td className="py-2 pr-3 text-xs text-muted">{m.last_login_at ? ago(m.last_login_at) : "never"}</td>
      <td className="py-2 text-right">
        {!self && <Button size="sm" variant={m.disabled ? "secondary" : "danger"} disabled={busy}
                          onClick={() => { if (m.disabled || window.confirm(`Disable ${m.email}? All their sessions end now.`)) onToggle(); }}>
          {m.disabled ? "Enable" : "Disable"}</Button>}
      </td>
    </tr>
  );
}

export function Members() {
  const { me } = useAuth();
  const list = useResource(() => adminApi.members(), []);
  const act = useAction();
  if (list.error) return <ErrorBox error={list.error} onRetry={list.reload} />;
  if (!list.data) return <Skeleton className="h-40" />;
  return (
    <Card>
      <CardHeader title="Members" subtitle="Roles take effect on the member's next request. Disabling ends all their sessions." />
      <div className="px-4 pb-4">
        {act.error && <div className="mb-3"><ErrorBox error={act.error} title="Not changed" /></div>}
        <table className="w-full text-sm">
          <thead><tr className="text-left text-xs text-faint"><th className="py-2">Member</th><th>Role</th><th>Sources</th><th>State</th><th>Last sign-in</th><th /></tr></thead>
          <tbody>
            {list.data.items.map((m) => (
              <MemberRow key={m.user_id} m={m} self={m.user_id === me?.user?.id} busy={act.busy === m.user_id}
                onRole={(r) => act.run(m.user_id, () => adminApi.changeRole(m.user_id, r, m.role), list.reload)}
                onToggle={() => act.run(m.user_id, () => (m.disabled ? adminApi.enable(m.user_id) : adminApi.disable(m.user_id)), list.reload)} />
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

const STATE_TONE: Record<Invitation["state"], "ok" | "warn" | "neutral" | "bad"> = {
  pending: "warn", accepted: "ok", expired: "neutral", revoked: "bad",
};

export function Invitations() {
  const list = useResource(() => adminApi.invitations(), []);
  const act = useAction();
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("viewer");
  const [days, setDays] = useState(7);
  const [confirmAdmin, setConfirmAdmin] = useState(false);
  const [sources, setSources] = useState("");
  const canSubmit = email.includes("@") && (role !== "admin" || confirmAdmin);
  return (
    <div className="space-y-4">
      <Card>
        <CardHeader title="Invite someone" subtitle="The first sign-in with this verified email gets the role. No email is sent: share the sign-in link." />
        <form className="flex flex-wrap items-end gap-3 px-4 pb-4" onSubmit={(e) => {
          e.preventDefault();
          void act.run("invite", () => adminApi.invite(email.trim(), role, days, role === "admin" && confirmAdmin,
                                                       role === "admin" ? null : splitNames(sources)),
                       () => { setEmail(""); setSources(""); setConfirmAdmin(false); list.reload(); });
        }}>
          <label className="text-xs text-muted">Email<input aria-label="Invite email" type="email" value={email} required
            onChange={(e) => setEmail(e.target.value)} className="mt-1 block h-9 w-64 rounded-md border border-line-2 bg-bg px-2 text-sm" /></label>
          <label className="text-xs text-muted">Role<select aria-label="Invite role" value={role} onChange={(e) => { setRole(e.target.value as Role); setConfirmAdmin(false); }}
            className="mt-1 block h-9 rounded-md border border-line-2 bg-bg px-2 text-sm">{ROLES.map((r) => <option key={r}>{r}</option>)}</select></label>
          <label className="text-xs text-muted">Valid for (days)<input aria-label="Invite days" type="number" min={1} max={30} value={days}
            onChange={(e) => setDays(Number(e.target.value))} className="mt-1 block h-9 w-24 rounded-md border border-line-2 bg-bg px-2 text-sm" /></label>
          {role !== "admin" && <label className="text-xs text-muted" title="With member isolation by source (the pilot), required: the member sees only these sources' records">
            Sources (comma-separated)<input aria-label="Invite sources" value={sources} placeholder="pilot-alex"
            onChange={(e) => setSources(e.target.value)} className="mt-1 block h-9 w-56 rounded-md border border-line-2 bg-bg px-2 text-sm" /></label>}
          {role === "admin" && (
            <label className="flex items-center gap-2 rounded-md border border-warn/30 bg-warn/10 px-2 py-1.5 text-xs text-warn">
              <input type="checkbox" checked={confirmAdmin} onChange={(e) => setConfirmAdmin(e.target.checked)} />
              I confirm this person will become an administrator (requires a recent sign-in)
            </label>)}
          <Button type="submit" disabled={!canSubmit || act.busy === "invite"}>Invite</Button>
        </form>
        {act.error && <div className="px-4 pb-4"><ErrorBox error={act.error} title="Not changed" /></div>}
      </Card>
      <Card>
        <CardHeader title="Invitations" />
        <div className="px-4 pb-4">
          {!list.data ? <Skeleton className="h-24" /> : (
            <table className="w-full text-sm">
              <thead><tr className="text-left text-xs text-faint"><th className="py-2">Email</th><th>Role</th><th>Sources</th><th>State</th><th>Expires</th><th /></tr></thead>
              <tbody>{list.data.items.map((i) => (
                <tr key={i.id} className="border-t border-line" data-testid={`invitation-${i.email}`}>
                  <td className="py-2">{i.email}</td><td>{i.role}</td>
                  <td className="text-xs">{i.sources?.length ? i.sources.join(", ") : <span className="text-faint">—</span>}</td>
                  <td><Badge tone={STATE_TONE[i.state]}>{i.state}</Badge></td>
                  <td className="text-xs text-muted">{new Date(i.expires_at).toLocaleDateString()}</td>
                  <td className="text-right">{i.state === "pending" && <Button size="sm" variant="secondary" disabled={act.busy === i.id}
                    onClick={() => act.run(i.id, () => adminApi.revokeInvitation(i.id), list.reload)}>Revoke</Button>}</td>
                </tr>))}
              </tbody>
            </table>)}
        </div>
      </Card>
    </div>
  );
}
