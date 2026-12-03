// S1.3c: typed client for the S1.3a administration API (/api/admin, oidc mode, admins only).
// All rules (freshness, last admin, key validation, audit) live in the backend; nothing here re-implements them.

import { api } from "@/lib/api";

export const ROLES = ["viewer", "operator", "approver", "admin"] as const;
export type Role = (typeof ROLES)[number];

export interface Member {
  user_id: string; email: string | null; name: string | null; role: Role; disabled: boolean;
  disabled_at: string | null; disabled_by: string | null; last_login_at: string | null; member_since: string;
  added_by: string; role_updated_at: string | null; role_updated_by: string | null;
  /** P4-C: the sources a non-admin member is limited to (null: the whole workspace). */
  sources?: string[] | null;
}

export interface Invitation {
  id: string; email: string; role: Role; state: "pending" | "accepted" | "expired" | "revoked";
  created_by: string; created_at: string; expires_at: string; accepted_by: string | null; accepted_at: string | null;
  revoked_at: string | null; revoked_by: string | null; sources?: string[] | null;
}

export type KeyType = "sdk" | "runner" | "service" | "legacy";

export interface ApiKeyInfo {
  id: string; name: string; prefix: string | null; type: KeyType; scopes: string[]; sources: string[] | null;
  agents: string[] | null; bound: boolean; expires_at: string | null; non_expiring: boolean;
  expiry_override: string | null; last_used_at: string | null; created_by: string | null; created_at: string;
  rotated_from: string | null; revoked_at: string | null; state: "active" | "expired" | "revoked";
}

/** The only response that ever carries a key's secret: shown once, never stored. */
export interface KeyWithSecret { key: ApiKeyInfo; secret: string; secret_notice: string }

export interface AuditEvent {
  id: string; at: string; actor: string; action: string; outcome: "ok" | "refused"; target_type: string | null;
  target_id: string | null; details: Record<string, unknown>;
}
export interface AuditPage { items: AuditEvent[]; next_cursor: string | null }
export interface DenialCount {
  actor: string; code: string; window_start: string; count: number; first_at: string; last_at: string;
  last_path: string | null;
}
export interface KnownSource { source: string; traces: number; active_keys: number }

export const AUDIT_ACTIONS = ["key.created", "key.rotated", "key.revoked", "invitation.created", "invitation.revoked",
  "invitation.accepted", "member.role_changed", "user.disabled", "user.enabled", "admin.access_denied",
  "member.sources_changed", "member_key.created", "member_key.rotated", "member_key.revoked"] as const;

/** Scopes each key type may hold (S1.2 ceilings). In oidc mode keys never approve, so `approve` is not offered. */
export const KEY_TYPE_SCOPES: Record<Exclude<KeyType, "legacy">, { scopes: string[]; defaults: string[]; note: string }> = {
  sdk: { scopes: ["ingest", "read_own"], defaults: ["ingest", "read_own"], note: "An instrumented agent: sends telemetry for its sources and reads back only its own traces." },
  runner: { scopes: ["ingest", "read_own", "evaluate"], defaults: ["ingest", "read_own", "evaluate"], note: "An evaluation runner: like sdk, bound to the sources of the entrypoints it runs." },
  service: { scopes: ["read", "operate"], defaults: ["read"], note: "A service integration (dashboards, automation). Never ingests; cannot approve." },
};

export interface NewKey {
  name: string; type: Exclude<KeyType, "legacy">; sources: string[]; agents: string[] | null; scopes: string[];
  expires_days: number | null; no_expiry_reason: string | null;
}

export function splitNames(value: string): string[] {
  return value.split(/[\s,]+/).map((s) => s.trim()).filter(Boolean);
}

export const adminApi = {
  members: () => api.get<{ items: Member[] }>("/admin/members"),
  changeRole: (userId: string, role: Role, expected: Role) =>
    api.patch<Member>(`/admin/members/${encodeURIComponent(userId)}`, { role, expected_role: expected }),
  disable: (userId: string) => api.post(`/admin/members/${encodeURIComponent(userId)}/disable`, {}),
  enable: (userId: string) => api.post(`/admin/members/${encodeURIComponent(userId)}/enable`, {}),
  invitations: () => api.get<{ items: Invitation[] }>("/admin/invitations"),
  invite: (email: string, role: Role, days: number, confirmAdmin: boolean, sources: string[] | null = null) =>
    api.post<Invitation>("/admin/invitations", { email, role, days, confirm_admin: confirmAdmin,
      ...(sources && sources.length ? { sources } : {}) }),
  setSources: (userId: string, sources: string[]) =>
    api.put<Member>(`/admin/members/${encodeURIComponent(userId)}/sources`, { sources }),
  revokeInvitation: (id: string) => api.post(`/admin/invitations/${encodeURIComponent(id)}/revoke`, {}),
  keys: () => api.get<{ items: ApiKeyInfo[] }>("/admin/keys"),
  createKey: (k: NewKey) => api.post<KeyWithSecret>("/admin/keys", {
    name: k.name, type: k.type, sources: k.sources, agents: k.agents, scopes: k.scopes,
    expires_days: k.no_expiry_reason ? null : k.expires_days, no_expiry_reason: k.no_expiry_reason }),
  rotateKey: (id: string, graceHours: number) =>
    api.post<KeyWithSecret>(`/admin/keys/${encodeURIComponent(id)}/rotate`, { grace_hours: graceHours }),
  revokeKey: (id: string) => api.post(`/admin/keys/${encodeURIComponent(id)}/revoke`, {}),
  sources: () => api.get<{ items: KnownSource[] }>("/admin/sources"),
  audit: (params: { action?: string; outcome?: string; cursor?: string | null; limit?: number }) => {
    const q = new URLSearchParams();
    if (params.action) q.set("action", params.action);
    if (params.outcome) q.set("outcome", params.outcome);
    if (params.cursor) q.set("cursor", params.cursor);
    q.set("limit", String(params.limit ?? 50));
    return api.get<AuditPage>(`/admin/audit?${q.toString()}`);
  },
  denials: () => api.get<{ items: DenialCount[]; recorded_in_full_per_window: number }>("/admin/audit/denials"),
};

/** P4-C: SDK and runner keys a member limited to their own sources manages for those sources (/api/v3/member). */
export interface NewMemberKey { name: string; type: "sdk" | "runner"; sources: string[]; expires_days: number }

export const MEMBER_KEY_MAX_DAYS = 90;

export function memberKeyProblem(k: NewMemberKey, assigned: string[]): string | null {
  if (!k.name) return "Give the key a name.";
  if (k.sources.length === 0) return "Choose at least one of your sources.";
  const outside = k.sources.filter((s) => !assigned.includes(s));
  if (outside.length) return `Not one of your sources: ${outside.join(", ")}.`;
  if (!(k.expires_days >= 1 && k.expires_days <= MEMBER_KEY_MAX_DAYS)) return `Expiry must be 1 to ${MEMBER_KEY_MAX_DAYS} days.`;
  return null;
}

export const memberApi = {
  sources: () => api.get<{ sources: string[] | null; scoped: boolean }>("/v3/member/sources"),
  keys: () => api.get<{ items: ApiKeyInfo[] }>("/v3/member/keys"),
  createKey: (k: NewMemberKey) => api.post<KeyWithSecret>("/v3/member/keys", k),
  rotateKey: (id: string, graceHours: number) =>
    api.post<KeyWithSecret>(`/v3/member/keys/${encodeURIComponent(id)}/rotate`, { grace_hours: graceHours }),
  revokeKey: (id: string) => api.post(`/v3/member/keys/${encodeURIComponent(id)}/revoke`, {}),
};
