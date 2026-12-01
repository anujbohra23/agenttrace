"use client";

import Link from "next/link";
import { useState, type ReactNode } from "react";
import { AlertTriangle, Ban, Check, CheckCircle2, CircleDashed, CircleSlash, Copy, HelpCircle, Info, Loader2, ShieldAlert, ShieldCheck, ThumbsUp, XCircle } from "lucide-react";
import { KIND_TONE, statusKind, statusText, type StatusKind, type Tone } from "@/lib/status";
import { cn } from "@/lib/cn";
import { label } from "@/lib/format";
import { useAuth, type Scope } from "@/lib/auth";

export function Card({ className, children, ...rest }: { className?: string; children: ReactNode } & React.HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("rounded-xl border border-line bg-panel", className)} {...rest}>{children}</div>;
}

export function CardHeader({ title, subtitle, right, className }: { title: ReactNode; subtitle?: ReactNode; right?: ReactNode; className?: string }) {
  return (
    <div className={cn("flex flex-wrap items-start justify-between gap-x-4 gap-y-2 border-b border-line px-5 py-3.5", className)}>
      <div className="min-w-0">
        <h3 className="text-sm font-semibold text-fg">{title}</h3>
        {subtitle && <p className="mt-0.5 text-xs text-muted">{subtitle}</p>}
      </div>
      {right && <div className="flex max-w-full flex-wrap items-center gap-2">{right}</div>}
    </div>
  );
}

export function PageHeader({ title, description, right, eyebrow }: { title: string; description?: ReactNode; right?: ReactNode; eyebrow?: ReactNode }) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
      <div className="min-w-0 max-w-3xl">
        {eyebrow && <div className="mb-1 text-xs font-medium uppercase tracking-wider text-accent">{eyebrow}</div>}
        <h1 className="text-2xl font-semibold tracking-tight text-fg">{title}</h1>
        {description && <p className="mt-1.5 text-sm leading-relaxed text-muted">{description}</p>}
      </div>
      {right && <div className="flex items-center gap-2">{right}</div>}
    </div>
  );
}

const TONES: Record<Tone, string> = {
  neutral: "border-line-2 bg-panel-2 text-muted",
  ok: "border-ok/30 bg-ok/10 text-ok",
  bad: "border-bad/30 bg-bad/10 text-bad",
  warn: "border-warn/30 bg-warn/10 text-warn",
  info: "border-info/30 bg-info/10 text-info",
  accent: "border-accent/30 bg-accent/10 text-accent",
  violet: "border-accent-2/30 bg-accent-2/10 text-accent-2",
};

export function Badge({ tone = "neutral", children, className, title, ...rest }: { tone?: Tone; children: ReactNode; className?: string; title?: string } & Omit<React.HTMLAttributes<HTMLSpanElement>, "title" | "className">) {
  return (
    <span {...rest} title={title} className={cn("inline-flex items-center gap-1 whitespace-nowrap rounded-md border px-1.5 py-0.5 text-[11px] font-medium", TONES[tone], className)}>
      {children}
    </span>
  );
}

export type { Tone };

/** W0: the shared status vocabulary (lib/status.ts). Kept under this name for existing callers. */
export function statusTone(s: string | null | undefined): Tone {
  return KIND_TONE[statusKind(s)];
}

const KIND_ICON: Record<StatusKind, typeof CheckCircle2> = {
  draft: CircleDashed, approved: ThumbsUp, running: Loader2, completed: CheckCircle2, failed: XCircle,
  inconclusive: HelpCircle, ineligible: Ban, cancelled: CircleSlash, unknown: CircleDashed,
};

/** Any lifecycle or outcome status: the server's value as text, colour and icon from its kind. */
export function StatusBadge({ status, className, title }: { status: string | null | undefined; className?: string; title?: string }) {
  const kind = statusKind(status);
  const Icon = KIND_ICON[kind];
  return (
    <Badge tone={KIND_TONE[kind]} className={className} title={title}>
      <Icon className={cn("h-3 w-3", kind === "running" && "animate-spin")} aria-hidden />
      <span data-status-kind={kind}>{statusText(status)}</span>
    </Badge>
  );
}

/** W0: who authorized something. A self-approval under the development exception is never shown as independent. */
export function ApprovalBadge({ approvedBy, selfApproval, basis }: { approvedBy: string | null | undefined; selfApproval: boolean; basis?: string }) {
  if (!approvedBy) return <Badge tone="neutral"><CircleDashed className="h-3 w-3" aria-hidden />not approved</Badge>;
  return selfApproval
    ? <Badge tone="warn" title={basis ?? "Approved by its own creator under the development exception"} data-approval="self">
        <ShieldAlert className="h-3 w-3" aria-hidden />self-approved · development exception</Badge>
    : <Badge tone="ok" title={basis ?? "Approved by a principal other than the creator"} data-approval="independent">
        <ShieldCheck className="h-3 w-3" aria-hidden />independent approval</Badge>;
}

/** W0: text that came from an agent, a trace or a retrieved document. Rendered as plain text only: React escapes it,
 *  nothing is parsed as HTML and URLs inside it are never turned into links. */
export function UntrustedText({ text, label: l = "Untrusted content", maxH = "max-h-64" }: { text: string | null | undefined; label?: string; maxH?: string }) {
  if (text === null || text === undefined || text === "") return null;
  return (
    <figure data-untrusted="true">
      <figcaption className="mb-1 text-[11px] font-medium uppercase tracking-wide text-faint">{l} · shown as text; links are not clickable</figcaption>
      <pre className={cn("prose-preview overflow-auto rounded-lg border border-line bg-bg px-3 py-2 font-mono text-[11.5px] leading-relaxed text-muted", maxH)}>{text}</pre>
    </figure>
  );
}

export function OutcomeBadge({ passed, correctness }: { passed: boolean | null | undefined; correctness?: string | null }) {
  if (passed === null || passed === undefined) return <Badge title="No acceptance criteria / relevance judgements for this case">Not scored</Badge>;
  return <Badge tone={passed ? "ok" : "bad"}>{passed ? <Check className="h-3 w-3" /> : <XCircle className="h-3 w-3" />}{correctness ? label(correctness) : passed ? "Pass" : "Fail"}</Badge>;
}

export function SyntheticBadge({ fault }: { fault: string | null | undefined }) {
  if (!fault) return null;
  return <Badge tone="violet" title="This run used a deterministic, synthetic failure injection">Synthetic · {label(fault)}</Badge>;
}

/** `scope` (S1.3b): disable the button, with the reason as its tooltip, when the signed-in user's role lacks that scope.
 *  Usability only: the API authorizes every action itself. */
export function Button({ children, onClick, disabled, variant = "primary", size = "md", type = "button", className, title, scope }: {
  children: ReactNode; onClick?: () => void; disabled?: boolean; variant?: "primary" | "secondary" | "ghost" | "danger";
  size?: "sm" | "md"; type?: "button" | "submit"; className?: string; title?: string; scope?: Scope;
}) {
  const auth = useAuth();
  const denied = scope ? auth.reason(scope) : undefined;
  if (denied) {
    disabled = true;
    title = denied;
  }
  const v = {
    primary: "bg-accent text-on-accent hover:bg-accent/90 border-transparent",
    secondary: "bg-panel-2 text-fg hover:bg-line border-line-2",
    ghost: "bg-transparent text-muted hover:text-fg hover:bg-panel-2 border-transparent",
    danger: "bg-bad/15 text-bad hover:bg-bad/25 border-bad/30",
  }[variant];
  return (
    <button type={type} onClick={onClick} disabled={disabled} title={title} aria-disabled={disabled || undefined}
      data-denied={denied ? "true" : undefined}
      className={cn("inline-flex items-center justify-center gap-1.5 rounded-lg border font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50",
        size === "sm" ? "h-7 px-2.5 text-xs" : "h-9 px-3.5 text-sm", v, className)}>
      {children}
    </button>
  );
}

export function ButtonLink({ href, children, variant = "secondary", size = "md" }: { href: string; children: ReactNode; variant?: "primary" | "secondary" | "ghost"; size?: "sm" | "md" }) {
  const v = { primary: "bg-accent text-on-accent hover:bg-accent/90 border-transparent", secondary: "bg-panel-2 text-fg hover:bg-line border-line-2", ghost: "text-muted hover:text-fg border-transparent" }[variant];
  return <Link href={href} className={cn("inline-flex items-center gap-1.5 rounded-lg border font-medium transition-colors", size === "sm" ? "h-7 px-2.5 text-xs" : "h-9 px-3.5 text-sm", v)}>{children}</Link>;
}

export function Stat({ label: l, value, hint, tone, icon }: { label: string; value: ReactNode; hint?: ReactNode; tone?: "ok" | "bad" | "warn"; icon?: ReactNode }) {
  return (
    <Card className="px-4 py-3.5">
      <div className="flex items-center gap-1.5 text-xs font-medium text-muted">{icon}{l}</div>
      <div className={cn("mt-1.5 text-2xl font-semibold tabular-nums tracking-tight", tone === "ok" && "text-ok", tone === "bad" && "text-bad", tone === "warn" && "text-warn")}>{value}</div>
      {hint && <div className="mt-0.5 text-xs text-faint">{hint}</div>}
    </Card>
  );
}

export function Empty({ title, children, action, icon }: { title: string; children?: ReactNode; action?: ReactNode; icon?: ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 px-6 py-12 text-center">
      {icon && <div className="text-faint">{icon}</div>}
      <div className="text-sm font-medium text-fg">{title}</div>
      {children && <div className="max-w-md text-sm text-muted">{children}</div>}
      {action && <div className="mt-2">{action}</div>}
    </div>
  );
}

export function ErrorBox({ error, onRetry, title = "Something went wrong" }: { error: { message: string; status?: number } | null; onRetry?: () => void; title?: string }) {
  if (!error) return null;
  return (
    <div role="alert" className="flex items-start gap-3 rounded-xl border border-bad/30 bg-bad/5 px-4 py-3 text-sm">
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-bad" />
      <div className="min-w-0 flex-1">
        <div className="font-medium text-bad">{title}</div>
        <div className="mt-0.5 text-muted">{error.message}</div>
      </div>
      {onRetry && <Button size="sm" variant="secondary" onClick={onRetry}>Retry</Button>}
    </div>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cn("animate-pulse rounded-md bg-panel-2", className)} />;
}

export function LoadingBlock({ rows = 3, label: l = "Loading…" }: { rows?: number; label?: string }) {
  return (
    <div className="space-y-2 p-5" aria-busy="true" aria-label={l}>
      {Array.from({ length: rows }).map((_, i) => <Skeleton key={i} className="h-9 w-full" />)}
    </div>
  );
}

export function IdChip({ id, n = 8, title }: { id: string | null | undefined; n?: number; title?: string }) {
  const [copied, setCopied] = useState(false);
  if (!id) return <span className="text-faint">—</span>;
  return (
    <button type="button" title={title ?? `Copy ${id}`} aria-label={`Copy id ${id}`}
      onClick={(e) => { e.preventDefault(); e.stopPropagation(); navigator.clipboard?.writeText(id); setCopied(true); setTimeout(() => setCopied(false), 1200); }}
      className="inline-flex items-center gap-1 rounded px-1 font-mono text-[11px] text-faint hover:bg-panel-2 hover:text-muted">
      {id.slice(0, n)}{copied ? <Check className="h-3 w-3 text-ok" /> : <Copy className="h-3 w-3 opacity-60" />}
    </button>
  );
}

export function InfoNote({ children, tone = "info" }: { children: ReactNode; tone?: "info" | "warn" | "violet" }) {
  const cls = { info: "border-info/25 bg-info/5", warn: "border-warn/25 bg-warn/5", violet: "border-accent-2/25 bg-accent-2/5" }[tone];
  const ic = { info: "text-info", warn: "text-warn", violet: "text-accent-2" }[tone];
  return (
    <div className={cn("flex items-start gap-2.5 rounded-lg border px-3.5 py-2.5 text-xs leading-relaxed text-muted", cls)}>
      <Info className={cn("mt-0.5 h-3.5 w-3.5 shrink-0", ic)} />
      <div>{children}</div>
    </div>
  );
}

export function KV({ items, className }: { items: [ReactNode, ReactNode][]; className?: string }) {
  return (
    <dl className={cn("grid grid-cols-[auto_1fr] gap-x-6 gap-y-1.5 text-sm", className)}>
      {items.map(([k, v], i) => (
        <div key={i} className="contents">
          <dt className="text-muted">{k}</dt>
          <dd className="min-w-0 truncate text-right text-fg tabular-nums sm:text-left">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Preview({ text, label: l, maxH = "max-h-64" }: { text: string | null | undefined; label?: string; maxH?: string }) {
  if (!text) return null;
  let pretty = text;
  try { if (/^[[{]/.test(text.trim())) pretty = JSON.stringify(JSON.parse(text), null, 2); } catch { /* not JSON */ }
  return (
    <div>
      {l && <div className="mb-1 text-[11px] font-medium uppercase tracking-wide text-faint">{l}</div>}
      <pre className={cn("prose-preview overflow-auto rounded-lg border border-line bg-bg px-3 py-2 font-mono text-[11.5px] leading-relaxed text-muted", maxH)}>{pretty}</pre>
    </div>
  );
}

export function Tabs<T extends string>({ value, onChange, tabs }: { value: T; onChange: (v: T) => void; tabs: { value: T; label: ReactNode }[] }) {
  return (
    <div role="tablist" className="inline-flex rounded-lg border border-line bg-panel p-0.5">
      {tabs.map((t) => (
        <button key={t.value} role="tab" aria-selected={value === t.value} onClick={() => onChange(t.value)}
          className={cn("rounded-md px-3 py-1 text-xs font-medium transition-colors", value === t.value ? "bg-panel-2 text-fg" : "text-muted hover:text-fg")}>
          {t.label}
        </button>
      ))}
    </div>
  );
}

export function Select({ value, onChange, options, label: l, className, id }: { value: string; onChange: (v: string) => void; options: { value: string; label: string }[]; label?: string; className?: string; id?: string }) {
  return (
    <label className={cn("block", className)}>
      {l && <span className="mb-1 block text-xs font-medium text-muted">{l}</span>}
      <select id={id} value={value} onChange={(e) => onChange(e.target.value)}
        className="h-9 w-full rounded-lg border border-line-2 bg-panel-2 px-2.5 text-sm text-fg outline-none focus:border-accent">
        {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    </label>
  );
}

export function Progress({ value, total }: { value: number; total: number }) {
  const p = total ? Math.min(100, (value / total) * 100) : 0;
  return (
    <div className="flex items-center gap-2" aria-label={`${value} of ${total}`}>
      <div className="h-1.5 w-24 overflow-hidden rounded-full bg-panel-2"><div className="h-full rounded-full bg-accent transition-all" style={{ width: `${p}%` }} /></div>
      <span className="text-xs tabular-nums text-muted">{value}/{total}</span>
    </div>
  );
}

export function Th({ children, className }: { children?: ReactNode; className?: string }) {
  return <th className={cn("whitespace-nowrap px-4 py-2.5 text-left text-[11px] font-medium uppercase tracking-wide text-faint", className)}>{children}</th>;
}
export function Td({ children, className, colSpan }: { children?: ReactNode; className?: string; colSpan?: number }) {
  return <td colSpan={colSpan} className={cn("px-4 py-2.5 align-middle text-sm", className)}>{children}</td>;
}
