// W0: the application's information architecture, in one place.
//
// The sidebar, the mobile menu, breadcrumbs, document titles and legacy banners all derive from this file. Every
// page under app/ must appear in ROUTES (a unit test enforces it), so a new page cannot be added without a place in
// the navigation. Visibility here is usability only: the API authorizes every request itself.

import {
  Activity, Beaker, Bot, ClipboardCheck, Database, FlaskConical, GitBranch, History, KeyRound, LayoutDashboard, ListTree, type LucideIcon,
  Play, Plug, Rocket, Scale, ShieldCheck, Siren, Sparkles, Stethoscope, UserCog, Wand2, Workflow,
} from "lucide-react";

export type SectionId = "home" | "observe" | "evaluate" | "improve" | "release" | "configure" | "settings" | "legacy";

export interface NavItem {
  href: string;
  label: string;
  icon: LucideIcon;
  hint: string;
  /** S1.4: drives only the built-in demo agents; hidden when the deployment disables them. */
  demoOnly?: boolean;
  /** S1.3c: offered to administrators only (the API refuses everyone else anyway). */
  adminOnly?: boolean;
  /** P4-C: offered to members limited to their own sources (the API serves them only source-aware routes). */
  scoped?: boolean;
  /** P4-C: offered only to members limited to their own sources. */
  scopedOnly?: boolean;
}

export interface Section {
  id: SectionId;
  label: string;
  items: NavItem[];
}

/** The seven primary sections, then the legacy group (kept working, collapsed by default). */
export const SECTIONS: Section[] = [
  { id: "home", label: "Home", items: [
    { href: "/", label: "Overview", icon: LayoutDashboard, hint: "Health of all agent runs" },
  ] },
  { id: "observe", label: "Observe", items: [
    { href: "/runs", label: "Traces", icon: ListTree, hint: "Every recorded execution and its spans", scoped: true },
    { href: "/agents", label: "Agents", icon: Bot, hint: "Connected agents, sources and capabilities", scoped: true },
    { href: "/incidents", label: "Incidents", icon: Siren, hint: "Policy violations and handoff corruption" },
  ] },
  { id: "evaluate", label: "Evaluate", items: [
    { href: "/agent-evaluations", label: "Evaluations", icon: ClipboardCheck, hint: "Evaluations, scores and gate verdicts", scoped: true },
    { href: "/agent-evaluations/compare", label: "Compare", icon: Scale, hint: "Baseline versus candidate under a gate", scoped: true },
    { href: "/datasets", label: "Datasets", icon: Database, hint: "Versioned evaluation cases", scoped: true },
  ] },
  { id: "improve", label: "Improve", items: [
    { href: "/improve", label: "Improvements", icon: Workflow, hint: "Improvement experiments and optimization loops", scoped: true },
    { href: "/diagnoses", label: "Trace diagnoses", icon: Stethoscope, hint: "Why did a run fail?" },
    { href: "/optimize", label: "Optimize", icon: Sparkles, hint: "Optimizer for adapter-backed built-in agents", demoOnly: true },
  ] },
  { id: "release", label: "Release", items: [
    { href: "/release", label: "Release readiness", icon: Activity, hint: "Held-out validations and release proposals", scoped: true },
  ] },
  { id: "configure", label: "Configure", items: [
    { href: "/configurations/history", label: "Configuration history", icon: History, hint: "Configurations by content hash, with recorded lineage", scoped: true },
    { href: "/configurations", label: "Configurations", icon: GitBranch, hint: "Built-in agents: versions, promotions, rollback", demoOnly: true },
    { href: "/policies", label: "Policies", icon: ShieldCheck, hint: "Behavioural policies and the refund simulator" },
  ] },
  { id: "settings", label: "Settings", items: [
    { href: "/onboarding", label: "Get started", icon: Rocket, hint: "Connect an external agent, step by step", scoped: true },
    { href: "/settings/keys", label: "Your API keys", icon: KeyRound, hint: "SDK and runner keys for your sources", scoped: true, scopedOnly: true },
    { href: "/settings/integrations", label: "Integrations", icon: Plug, hint: "Python, LangGraph, HTTP and runner setup", scoped: true },
    { href: "/admin", label: "Administration", icon: UserCog, hint: "Members, invitations, API keys, audit", adminOnly: true },
  ] },
  { id: "legacy", label: "Legacy and built-in demos", items: [
    { href: "/playground", label: "Playground", icon: Play, hint: "Run the built-in research agent", demoOnly: true },
    { href: "/evaluations", label: "Evaluation runs (V1)", icon: Beaker, hint: "Score the research agent on a frozen dataset", demoOnly: true },
    { href: "/experiments", label: "Experiments (V1)", icon: FlaskConical, hint: "Paired comparisons of research-agent configurations", demoOnly: true },
    { href: "/autopilot", label: "Autopilot (V2)", icon: Wand2, hint: "The V2 research-agent optimizer", demoOnly: true },
  ] },
];

export const PRIMARY_SECTIONS = SECTIONS.filter((s) => s.id !== "legacy");

export interface Legacy {
  /** What the page is, in one sentence. */
  what: string;
  /** The current equivalent, when one exists. */
  replacement: { href: string; label: string } | null;
}

/** Legacy pages keep working at their URLs; each shows a banner naming its current equivalent. Keyed by nav href. */
export const LEGACY: Record<string, Legacy> = {
  "/playground": { what: "Runs the built-in research agent (a synthetic demo).",
    replacement: { href: "/onboarding", label: "Connect your own agent" } },
  "/evaluations": { what: "V1 evaluation runs of the built-in research agent.",
    replacement: { href: "/agent-evaluations", label: "Evaluations" } },
  "/experiments": { what: "V1 paired comparisons of research-agent configurations.",
    replacement: { href: "/improve", label: "Improvements" } },
  "/autopilot": { what: "The V2 Autopilot optimizer for the built-in research agent.",
    replacement: { href: "/improve", label: "Improvements" } },
};

export interface RouteDef {
  /** Next.js route pattern, as the app/ directory spells it. */
  pattern: string;
  /** The nav item this page belongs to (drives the active state and breadcrumbs). Null: no navigation chrome. */
  nav: string | null;
  /** Page title for detail pages; list pages use their nav label. `{id}` is replaced by the shortened id. */
  title?: string;
}

/** Every page in app/, most specific first. */
export const ROUTES: RouteDef[] = [
  { pattern: "/signin", nav: null, title: "Sign in" },
  { pattern: "/", nav: "/" },
  { pattern: "/runs", nav: "/runs" },
  { pattern: "/runs/[traceId]", nav: "/runs", title: "Trace {id}" },
  { pattern: "/agents", nav: "/agents" },
  { pattern: "/agents/[id]", nav: "/agents", title: "Agent {id}" },
  { pattern: "/incidents", nav: "/incidents" },
  { pattern: "/agent-evaluations", nav: "/agent-evaluations" },
  { pattern: "/agent-evaluations/compare", nav: "/agent-evaluations/compare" },
  { pattern: "/agent-evaluations/verdicts/[id]", nav: "/agent-evaluations", title: "Verdict {id}" },
  { pattern: "/agent-evaluations/diagnoses/[id]", nav: "/improve", title: "Diagnosis {id}" },
  { pattern: "/agent-evaluations/proposals/[id]", nav: "/improve", title: "Proposals {id}" },
  { pattern: "/agent-evaluations/experiments/[id]", nav: "/improve", title: "Experiment {id}" },
  { pattern: "/agent-evaluations/loops/[id]", nav: "/improve", title: "Loop {id}" },
  { pattern: "/agent-evaluations/validations/[id]", nav: "/release", title: "Held-out validation {id}" },
  { pattern: "/agent-evaluations/releases/[id]", nav: "/release", title: "Release proposal {id}" },
  { pattern: "/agent-evaluations/released/[id]", nav: "/release", title: "Released configuration {id}" },
  { pattern: "/agent-evaluations/[id]", nav: "/agent-evaluations", title: "Evaluation {id}" },
  { pattern: "/datasets", nav: "/datasets" },
  { pattern: "/improve", nav: "/improve" },
  { pattern: "/diagnoses", nav: "/diagnoses" },
  { pattern: "/diagnoses/[id]", nav: "/diagnoses", title: "Diagnosis {id}" },
  { pattern: "/optimize", nav: "/optimize" },
  { pattern: "/release", nav: "/release" },
  { pattern: "/configurations", nav: "/configurations" },
  { pattern: "/configurations/history", nav: "/configurations/history" },
  { pattern: "/policies", nav: "/policies" },
  { pattern: "/onboarding", nav: "/onboarding" },
  { pattern: "/settings/integrations", nav: "/settings/integrations" },
  { pattern: "/settings/keys", nav: "/settings/keys" },
  { pattern: "/admin", nav: "/admin" },
  { pattern: "/playground", nav: "/playground" },
  { pattern: "/evaluations", nav: "/evaluations" },
  { pattern: "/evaluations/[runId]", nav: "/evaluations", title: "Evaluation run {id}" },
  { pattern: "/experiments", nav: "/experiments" },
  { pattern: "/experiments/[id]", nav: "/experiments", title: "Experiment {id}" },
  { pattern: "/autopilot", nav: "/autopilot" },
  { pattern: "/autopilot/jobs/[id]", nav: "/autopilot", title: "Autopilot job {id}" },
  { pattern: "/autopilot/replays/[id]", nav: "/autopilot", title: "Replay {id}" },
];

const ITEMS: Map<string, { item: NavItem; section: Section }> = new Map(
  SECTIONS.flatMap((section) => section.items.map((item) => [item.href, { item, section }] as const)));

function toRegex(pattern: string): RegExp {
  if (pattern === "/") return /^\/$/;
  const body = pattern.split("/").filter(Boolean)
    .map((seg) => (seg.startsWith("[") ? "([^/]+)" : seg.replace(/[.*+?^${}()|[\]\\-]/g, "\\$&"))).join("/");
  return new RegExp(`^/${body}/?$`);
}

const COMPILED = ROUTES.map((r) => ({ route: r, re: toRegex(r.pattern) }));

export interface Resolved {
  route: RouteDef | null;
  item: NavItem | null;
  section: Section | null;
  /** The dynamic segment (an id), when the route has one. */
  param: string | null;
  legacy: Legacy | null;
  title: string;
}

/** Where a path sits in the application. Unknown paths resolve to no route (the not-found page). */
export function resolve(pathname: string): Resolved {
  const path = pathname.split(/[?#]/)[0] || "/";
  for (const { route, re } of COMPILED) {
    const m = re.exec(path);
    if (!m) continue;
    const param = m[1] ? decodeURIComponent(m[1]) : null;
    const hit = route.nav ? ITEMS.get(route.nav) ?? null : null;
    const title = route.title ? route.title.replace("{id}", shortId(param)) : hit?.item.label ?? "AgentTrace";
    return { route, item: hit?.item ?? null, section: hit?.section ?? null, param, title,
      legacy: route.nav ? LEGACY[route.nav] ?? null : null };
  }
  return { route: null, item: null, section: null, param: null, legacy: null, title: "Not found" };
}

export function shortId(id: string | null): string {
  if (!id) return "";
  return id.length > 12 ? id.slice(0, 8) : id;
}

export interface Crumb { label: string; href?: string }

/** Section › list page › detail page. The current page is the last crumb and has no link. */
export function breadcrumbs(pathname: string): Crumb[] {
  const r = resolve(pathname);
  if (!r.route || !r.item || !r.section || r.item.href === "/") return [];
  const crumbs: Crumb[] = [{ label: r.section.label }];
  if (r.route.title) crumbs.push({ label: r.item.label, href: r.item.href }, { label: r.title });
  else crumbs.push({ label: r.item.label });
  return crumbs;
}

export function documentTitle(pathname: string): string {
  const t = resolve(pathname).title;
  return t === "AgentTrace" ? t : `${t} · AgentTrace`;
}

export interface Visibility { demo: boolean; admin: boolean; scoped?: boolean }

/** The sections and items this deployment and principal are offered (never a grant: the API still decides). */
export function visibleSections(v: Visibility): Section[] {
  const offered = (i: NavItem) => (v.demo || !i.demoOnly) && (v.admin || !i.adminOnly)
    && (v.scoped ? !!i.scoped : !i.scopedOnly);
  return SECTIONS.map((s) => ({ ...s, items: s.items.filter(offered) })).filter((s) => s.items.length > 0);
}
