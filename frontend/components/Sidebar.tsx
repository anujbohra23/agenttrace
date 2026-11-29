"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Activity, Beaker, Bot, ClipboardCheck, Database, FlaskConical, GitBranch, LayoutDashboard, ListTree, Play, Rocket, ShieldCheck, Siren, Sparkles, Stethoscope, UserCog, Wand2 } from "lucide-react";
import { api, type Ready } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { DevModeBadge, UserMenu } from "@/components/auth/Session";
import { useResource } from "@/lib/hooks";
import { cn } from "@/lib/cn";

const NAV = [
  { href: "/", label: "Overview", icon: LayoutDashboard, hint: "Health of all agent runs" },
  { href: "/onboarding", label: "Get started", icon: Rocket, hint: "Connect an external agent, step by step" },
  { href: "/agents", label: "Agents", icon: Bot, hint: "Connected agents and their capabilities" },
  { href: "/policies", label: "Policies", icon: ShieldCheck, hint: "Behavioural policies and refund simulator" },
  { href: "/incidents", label: "Incidents", icon: Siren, hint: "Policy violations and handoff corruption" },
  { href: "/optimize", label: "Optimize", icon: Sparkles, hint: "Generic optimizer for adapter-backed agents" },
  { href: "/playground", label: "Playground", icon: Play, hint: "Run the research agent" },
  { href: "/runs", label: "Run explorer", icon: ListTree, hint: "Every recorded trace" },
  { href: "/datasets", label: "Datasets", icon: Database, hint: "Versioned evaluation cases for external agents" },
  { href: "/agent-evaluations", label: "Agent evaluations", icon: ClipboardCheck, hint: "Evaluations, scores and gate verdicts for external agents" },
  { href: "/evaluations", label: "Evaluations", icon: Beaker, hint: "Score runs on a frozen dataset" },
  { href: "/experiments", label: "Experiments", icon: FlaskConical, hint: "A/B compare configurations" },
  { href: "/diagnoses", label: "Diagnoses", icon: Stethoscope, hint: "Why did a run fail?" },
  { href: "/autopilot", label: "Autopilot", icon: Wand2, hint: "Investigate, improve, verify, approve" },
  { href: "/configurations", label: "Configurations", icon: GitBranch, hint: "Versions, promotions, rollback" },
];
// S1.3c: shown to administrators only (the API refuses everyone else anyway)
const ADMIN_NAV = { href: "/admin", label: "Administration", icon: UserCog, hint: "Members, invitations, API keys, audit" };

// S1.4: screens that only drive the built-in demo agents (synthetic data); hidden when the deployment disables them
const DEMO_ONLY = new Set(["/playground", "/evaluations", "/experiments", "/autopilot", "/optimize", "/configurations"]);

function useNav() {
  const { can, me } = useAuth();
  const demo = me?.features?.demo_agents !== false;
  const nav = demo ? NAV : NAV.filter((n) => !DEMO_ONLY.has(n.href));
  return can("admin") ? [...nav, ADMIN_NAV] : nav;
}

function Dot({ ok, label }: { ok: boolean | undefined; label: string }) {
  return (
    <div className="flex items-center gap-2 text-[11px] text-muted">
      <span className={cn("h-1.5 w-1.5 rounded-full", ok === undefined ? "bg-faint" : ok ? "bg-ok" : "bg-bad")} />
      {label}
    </div>
  );
}

export function MobileNav() {
  const path = usePathname();
  const { me } = useAuth();
  const nav = useNav();
  if (path === "/signin" || (me?.mode === "oidc" && !me.authenticated)) return null;
  return (
    <nav aria-label="Main" className="sticky top-0 z-10 flex gap-1 overflow-x-auto border-b border-line bg-panel/95 px-3 py-2 backdrop-blur md:hidden">
      {nav.map(({ href, label, icon: Icon }) => {
        const active = href === "/" ? path === "/" : path.startsWith(href);
        return <Link key={href} href={href} className={cn("flex shrink-0 items-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs", active ? "bg-panel-2 text-fg" : "text-muted")}><Icon className="h-3.5 w-3.5" />{label}</Link>;
      })}
    </nav>
  );
}

export default function Sidebar() {
  const path = usePathname();
  const { me } = useAuth();
  const signedOut = me?.mode === "oidc" && !me.authenticated;
  if (path === "/signin" || signedOut) return null; // nothing to navigate to before sign-in
  return <SidebarNav path={path} />;
}

function SidebarNav({ path }: { path: string }) {
  const nav = useNav();
  const ready = useResource(() => api.get<Ready>("/ready"), [], { pollMs: 15000 });
  const c = ready.data?.checks;
  return (
    <aside className="sticky top-0 hidden h-screen w-60 shrink-0 flex-col border-r border-line bg-panel/60 px-3 py-4 md:flex">
      <Link href="/" className="mb-6 flex items-center gap-2 px-2">
        <div className="grid h-8 w-8 place-items-center rounded-lg bg-gradient-to-br from-accent to-accent-2"><Activity className="h-4 w-4 text-[#0b0d12]" /></div>
        <div>
          <div className="text-sm font-semibold leading-tight">AgentTrace</div>
          <div className="text-[11px] leading-tight text-faint">observe · evaluate · diagnose</div>
        </div>
      </Link>
      <nav className="flex flex-col gap-0.5" aria-label="Main">
        {nav.map(({ href, label, icon: Icon, hint }) => {
          const active = href === "/" ? path === "/" : path.startsWith(href);
          return (
            <Link key={href} href={href} title={hint}
              className={cn("group flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-sm transition-colors",
                active ? "bg-panel-2 text-fg" : "text-muted hover:bg-panel-2/60 hover:text-fg")}>
              <Icon className={cn("h-4 w-4", active ? "text-accent" : "text-faint group-hover:text-muted")} />
              <span>{label}</span>
            </Link>
          );
        })}
      </nav>
      <div className="mt-auto space-y-2">
        <DevModeBadge />
        <UserMenu />
      </div>
      <div className="mt-2 space-y-1.5 rounded-lg border border-line bg-bg/50 px-3 py-2.5">
        <div className="mb-1 text-[11px] font-medium uppercase tracking-wide text-faint">System</div>
        {ready.error ? <Dot ok={false} label="API unreachable" /> : <>
          <Dot ok={c?.database.ok} label="PostgreSQL" />
          <Dot ok={c?.llm_provider.ok} label={c?.llm_provider.ok ? `Ollama · ${c.llm_provider.default_model ?? ""}` : "Ollama offline"} />
          <Dot ok={c?.retrieval_models.ok} label={`Retrieval models · ${c?.retrieval_models.state ?? "…"}`} />
          <Dot ok={c?.worker.ok} label="Background worker" />
        </>}
      </div>
    </aside>
  );
}
