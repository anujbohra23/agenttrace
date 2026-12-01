"use client";

// W0: per-page chrome derived from lib/nav.ts: breadcrumbs, the document title and the legacy banner.

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect } from "react";
import { ArrowRight, ChevronRight, History } from "lucide-react";
import { breadcrumbs, documentTitle, resolve, type Legacy } from "@/lib/nav";

export function Breadcrumbs({ path }: { path: string }) {
  const crumbs = breadcrumbs(path);
  if (crumbs.length === 0) return null;
  return (
    <nav aria-label="Breadcrumb" className="mb-3 text-xs text-faint">
      <ol className="flex flex-wrap items-center gap-1">
        {crumbs.map((c, i) => {
          const last = i === crumbs.length - 1;
          return (
            <li key={i} className="flex items-center gap-1">
              {c.href && !last ? <Link href={c.href} className="hover:text-fg hover:underline">{c.label}</Link>
                : <span aria-current={last ? "page" : undefined} className={last ? "text-muted" : undefined}>{c.label}</span>}
              {!last && <ChevronRight className="h-3 w-3" aria-hidden />}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

export function LegacyBanner({ legacy }: { legacy: Legacy }) {
  return (
    <div role="note" data-testid="legacy-banner"
      className="mb-5 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border border-line-2 bg-panel-2 px-3.5 py-2.5 text-xs text-muted">
      <History className="h-3.5 w-3.5 shrink-0 text-faint" aria-hidden />
      <span><span className="font-medium text-fg">Legacy page.</span> {legacy.what} It keeps working at this address.</span>
      {legacy.replacement && (
        <Link href={legacy.replacement.href} className="inline-flex items-center gap-1 font-medium text-accent hover:underline">
          Current equivalent: {legacy.replacement.label}<ArrowRight className="h-3 w-3" aria-hidden />
        </Link>
      )}
    </div>
  );
}

/** Rendered once in the root layout, above every page. */
export default function AppChrome() {
  const path = usePathname();
  useEffect(() => { document.title = documentTitle(path); }, [path]);
  if (path === "/signin") return null;
  const legacy = resolve(path).legacy;
  return (
    <>
      <Breadcrumbs path={path} />
      {legacy && <LegacyBanner legacy={legacy} />}
    </>
  );
}
