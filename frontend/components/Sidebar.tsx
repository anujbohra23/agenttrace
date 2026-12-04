"use client";

// W0: the application navigation, desktop sidebar and mobile menu, both rendered from lib/nav.ts.

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useId, useRef, useState } from "react";
import { Activity, ChevronRight, Menu, X } from "lucide-react";
import { api, type Ready } from "@/lib/api";
import { isScoped, modelFeatures, useAuth } from "@/lib/auth";
import { modelStatus, retrievalLabel } from "@/lib/systemStatus";
import { resolve, visibleSections, type Section } from "@/lib/nav";
import { DevModeBadge, UserMenu } from "@/components/auth/Session";
import ThemeToggle from "@/components/ThemeToggle";
import { useResource } from "@/lib/hooks";
import { cn } from "@/lib/cn";

function useSections(): Section[] {
  const { can, me } = useAuth();
  return visibleSections({ demo: me?.features?.demo_agents !== false, admin: can("admin"), scoped: isScoped(me) });
}

function useChromeHidden(): boolean {
  const path = usePathname();
  const { me } = useAuth();
  return path === "/signin" || (me?.mode === "oidc" && !me.authenticated); // nothing to navigate to before sign-in
}

function Dot({ ok, label, title }: { ok: boolean | undefined; label: string; title?: string }) {
  return (
    <div className="flex items-center gap-2 text-[11px] text-muted" title={title}>
      <span aria-hidden className={cn("h-1.5 w-1.5 rounded-full", ok === undefined ? "bg-faint" : ok ? "bg-ok" : "bg-bad")} />
      {label}
    </div>
  );
}

function Brand() {
  return (
    <Link href="/" className="flex items-center gap-2 rounded-lg px-2">
      <div className="grid h-8 w-8 place-items-center rounded-lg bg-gradient-to-br from-accent to-accent-2">
        <Activity className="h-4 w-4 text-on-accent" aria-hidden />
      </div>
      <div>
        <div className="text-sm font-semibold leading-tight">AgentTrace</div>
        <div className="text-[11px] leading-tight text-faint">observe · evaluate · improve</div>
      </div>
    </Link>
  );
}

/** The grouped links. The legacy group is collapsed unless the current page is in it. */
export function NavLinks({ sections, path, onNavigate }: { sections: Section[]; path: string; onNavigate?: () => void }) {
  const current = resolve(path).item?.href ?? null;
  const inLegacy = sections.some((s) => s.id === "legacy" && s.items.some((i) => i.href === current));
  const [legacyOpen, setLegacyOpen] = useState(inLegacy);
  useEffect(() => { if (inLegacy) setLegacyOpen(true); }, [inLegacy]);
  const baseId = useId();
  return (
    <div className="flex flex-col gap-4">
      {sections.map((s) => {
        const legacy = s.id === "legacy";
        const open = !legacy || legacyOpen;
        const headingId = `${baseId}-${s.id}`;
        return (
          <div key={s.id} role="group" aria-labelledby={headingId}>
            {legacy ? (
              <button type="button" id={headingId} aria-expanded={open} aria-controls={`${headingId}-list`}
                onClick={() => setLegacyOpen((o) => !o)}
                className="mb-1 flex w-full items-center gap-1 rounded-md px-2.5 text-left text-[11px] font-medium uppercase tracking-wide text-faint hover:text-muted">
                <ChevronRight aria-hidden className={cn("h-3 w-3 transition-transform", open && "rotate-90")} />{s.label}
              </button>
            ) : (
              <div id={headingId} className="mb-1 px-2.5 text-[11px] font-medium uppercase tracking-wide text-faint">{s.label}</div>
            )}
            {open && (
              <ul id={`${headingId}-list`} className="flex flex-col gap-0.5">
                {s.items.map(({ href, label, icon: Icon, hint }) => {
                  const active = href === current;
                  return (
                    <li key={href}>
                      <Link href={href} title={hint} aria-current={active ? "page" : undefined} onClick={onNavigate}
                        className={cn("group flex items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-sm transition-colors",
                          active ? "bg-panel-2 font-medium text-fg" : "text-muted hover:bg-panel-2/60 hover:text-fg")}>
                        <Icon aria-hidden className={cn("h-4 w-4", active ? "text-accent" : "text-faint group-hover:text-muted")} />
                        <span>{label}</span>
                      </Link>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        );
      })}
    </div>
  );
}

function SystemStatus() {
  const ready = useResource(() => api.get<Ready>("/ready"), [], { pollMs: 15000 });
  const { me } = useAuth();
  const c = ready.data?.checks;
  const model = modelStatus(ready.data, modelFeatures(me));
  return (
    <div className="space-y-1.5 rounded-lg border border-line bg-bg/50 px-3 py-2.5" aria-label="System status">
      <div className="mb-1 text-[11px] font-medium uppercase tracking-wide text-faint">System</div>
      {ready.error ? <Dot ok={false} label="API unreachable" /> : <>
        <Dot ok={c?.database?.ok} label="PostgreSQL" />
        <Dot ok={model.ok} label={model.label} title={model.title} />
        <Dot ok={c?.retrieval_models?.ok} label={retrievalLabel(ready.data)} />
        <Dot ok={c?.worker?.ok} label="Background worker" />
      </>}
    </div>
  );
}

/** Mobile: a top bar with a menu button that opens the same navigation as a modal drawer. */
export function MobileNav() {
  const path = usePathname();
  const sections = useSections();
  const hidden = useChromeHidden();
  const [open, setOpen] = useState(false);
  const toggleRef = useRef<HTMLButtonElement>(null);
  const closeRef = useRef<HTMLButtonElement>(null);
  const title = resolve(path).title;

  useEffect(() => { setOpen(false); }, [path]);
  useEffect(() => {
    if (!open) return;
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") { setOpen(false); toggleRef.current?.focus(); }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open]);

  if (hidden) return null;
  const close = () => { setOpen(false); toggleRef.current?.focus(); };
  return (
    <div className="md:hidden">
      <div className="sticky top-0 z-20 flex h-12 items-center gap-2 border-b border-line bg-panel/95 px-3 backdrop-blur">
        <button ref={toggleRef} type="button" aria-label="Open navigation" aria-expanded={open} aria-controls="mobile-nav"
          onClick={() => setOpen(true)} className="grid h-9 w-9 place-items-center rounded-lg text-muted hover:bg-panel-2 hover:text-fg">
          <Menu className="h-5 w-5" aria-hidden />
        </button>
        <div className="min-w-0 truncate text-sm font-medium">{title}</div>
      </div>
      {open && (
        <div className="fixed inset-0 z-40 flex" role="dialog" aria-modal="true" aria-label="Navigation" id="mobile-nav">
          <div className="flex h-full w-72 max-w-[85vw] flex-col gap-4 overflow-y-auto border-r border-line bg-panel px-3 py-4">
            <div className="flex items-center justify-between">
              <Brand />
              <button ref={closeRef} type="button" aria-label="Close navigation" onClick={close}
                className="grid h-9 w-9 place-items-center rounded-lg text-muted hover:bg-panel-2 hover:text-fg">
                <X className="h-5 w-5" aria-hidden />
              </button>
            </div>
            <nav aria-label="Main"><NavLinks sections={sections} path={path} onNavigate={() => setOpen(false)} /></nav>
            <div className="mt-auto space-y-2"><ThemeToggle /><DevModeBadge /><UserMenu /></div>
          </div>
          <button type="button" aria-label="Close navigation" tabIndex={-1} onClick={close} className="flex-1 bg-black/50" />
        </div>
      )}
    </div>
  );
}

export default function Sidebar() {
  const path = usePathname();
  const sections = useSections();
  const hidden = useChromeHidden();
  if (hidden) return null;
  return (
    <aside className="sticky top-0 hidden h-screen w-60 shrink-0 flex-col gap-4 overflow-y-auto border-r border-line bg-panel/60 px-3 py-4 md:flex">
      <Brand />
      <nav aria-label="Main"><NavLinks sections={sections} path={path} /></nav>
      <div className="mt-auto space-y-2">
        <ThemeToggle />
        <DevModeBadge />
        <UserMenu />
        <SystemStatus />
      </div>
    </aside>
  );
}
