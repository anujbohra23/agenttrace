"use client";

// S1.3c: the administrative audit log (newest first, stable (at, id) cursor from the API) and refused-access counts.

import { useCallback, useEffect, useState } from "react";
import { Badge, Button, Card, CardHeader, ErrorBox, Skeleton } from "@/components/ui";
import { ApiError } from "@/lib/api";
import { adminApi, AUDIT_ACTIONS, type AuditEvent } from "@/lib/admin";
import { useResource } from "@/lib/hooks";

export function AuditLog({ pageSize = 50 }: { pageSize?: number }) {
  const [action, setAction] = useState("");
  const [outcome, setOutcome] = useState("");
  const [items, setItems] = useState<AuditEvent[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);

  const load = useCallback(async (from: string | null, replace: boolean) => {
    setLoading(true);
    setError(null);
    try {
      const page = await adminApi.audit({ action: action || undefined, outcome: outcome || undefined, cursor: from, limit: pageSize });
      setItems((prev) => (replace ? page.items : [...prev, ...page.items]));
      setCursor(page.next_cursor);
      setDone(page.next_cursor === null);
    } catch (e) {
      setError(e instanceof ApiError ? e : new ApiError(0, String(e)));
    } finally {
      setLoading(false);
    }
  }, [action, outcome, pageSize]);

  useEffect(() => { void load(null, true); }, [load]);

  const sel = "h-8 rounded-md border border-line-2 bg-bg px-2 text-sm";
  return (
    <Card>
      <CardHeader title="Audit log" subtitle="Every administrative change and every refused attempt. Append-only."
        right={<div className="flex gap-2">
          <select aria-label="Filter action" value={action} onChange={(e) => setAction(e.target.value)} className={sel}>
            <option value="">all actions</option>{AUDIT_ACTIONS.map((a) => <option key={a}>{a}</option>)}</select>
          <select aria-label="Filter outcome" value={outcome} onChange={(e) => setOutcome(e.target.value)} className={sel}>
            <option value="">all outcomes</option><option value="ok">ok</option><option value="refused">refused</option></select>
        </div>} />
      <div className="overflow-x-auto px-4 pb-4">
        {error && <ErrorBox error={error} onRetry={() => load(cursor, false)} />}
        <table className="w-full text-sm" data-testid="audit-table">
          <thead><tr className="text-left text-xs text-faint"><th className="py-2">When</th><th>Actor</th><th>Action</th><th>Outcome</th><th>Target</th><th>Details</th></tr></thead>
          <tbody>{items.map((e) => (
            <tr key={e.id} className="border-t border-line align-top" data-testid="audit-row">
              <td className="py-1.5 pr-3 text-xs text-muted">{new Date(e.at).toLocaleString()}</td>
              <td className="pr-3 font-mono text-[11px]">{e.actor}</td>
              <td className="pr-3">{e.action}</td>
              <td className="pr-3"><Badge tone={e.outcome === "ok" ? "ok" : "bad"}>{e.outcome}</Badge></td>
              <td className="pr-3 font-mono text-[11px] text-muted">{e.target_type ? `${e.target_type}:${e.target_id ?? ""}` : "—"}</td>
              <td className="max-w-md truncate font-mono text-[11px] text-faint" title={JSON.stringify(e.details)}>{JSON.stringify(e.details)}</td>
            </tr>))}
          </tbody>
        </table>
        {loading && <Skeleton className="mt-2 h-8" />}
        <div className="mt-3 flex items-center gap-3">
          {!done && <Button size="sm" variant="secondary" disabled={loading || !cursor} onClick={() => load(cursor, false)}>Load more</Button>}
          <span className="text-xs text-faint">{items.length} event{items.length === 1 ? "" : "s"}{done ? " (all)" : ""}</span>
        </div>
      </div>
    </Card>
  );
}

export function Denials() {
  const d = useResource(() => adminApi.denials(), []);
  if (d.error) return <ErrorBox error={d.error} onRetry={d.reload} />;
  if (!d.data) return <Skeleton className="h-24" />;
  return (
    <Card>
      <CardHeader title="Refused access" subtitle={`Exact counts per actor, reason and 10-minute window. The first ${d.data.recorded_in_full_per_window} per window are also in the audit log in full; none are dropped.`} />
      <div className="px-4 pb-4">
        {d.data.items.length === 0 ? <p className="text-sm text-muted">No refused administrative access recorded.</p> : (
          <table className="w-full text-sm" data-testid="denials-table">
            <thead><tr className="text-left text-xs text-faint"><th className="py-2">Window</th><th>Actor</th><th>Reason</th><th>Count</th><th>Last path</th></tr></thead>
            <tbody>{d.data.items.map((r) => (
              <tr key={`${r.actor}|${r.code}|${r.window_start}`} className="border-t border-line">
                <td className="py-1.5 text-xs text-muted">{new Date(r.window_start).toLocaleString()}</td>
                <td className="font-mono text-[11px]">{r.actor}</td><td>{r.code}</td>
                <td className={r.count > d.data!.recorded_in_full_per_window ? "font-semibold text-warn" : ""}>{r.count}</td>
                <td className="font-mono text-[11px] text-faint">{r.last_path}</td>
              </tr>))}
            </tbody>
          </table>)}
      </div>
    </Card>
  );
}
