// W0: application shell, navigation model, status vocabulary, theme and safe rendering of untrusted content.
import fs from "node:fs";
import path from "node:path";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthProvider, type Me } from "@/lib/auth";
import { breadcrumbs, documentTitle, LEGACY, PRIMARY_SECTIONS, resolve, ROUTES, SECTIONS, visibleSections } from "@/lib/nav";
import { statusKind, statusToneOf } from "@/lib/status";
import { applyTheme, parseTheme, readThemeCookie, themeAttribute } from "@/lib/theme";
import { ApprovalBadge, Preview, StatusBadge, UntrustedText } from "@/components/ui";

let pathname = "/";
vi.mock("next/navigation", () => ({
  usePathname: () => pathname, useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(""),
}));

const ROOT = path.resolve(__dirname, "../..");
const APP = path.join(ROOT, "app");

/** Route patterns of every page.tsx under app/ ("/runs/[traceId]"). */
function pageRoutes(dir = APP, prefix = ""): string[] {
  const out: string[] = [];
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    if (e.isDirectory() && e.name !== "api") out.push(...pageRoutes(path.join(dir, e.name), `${prefix}/${e.name}`));
    else if (e.name === "page.tsx") out.push(prefix || "/");
  }
  return out.sort();
}

function sourceFiles(dir: string): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const p = path.join(dir, e.name);
    return e.isDirectory() ? sourceFiles(p) : /\.(tsx?|mts)$/.test(e.name) ? [p] : [];
  });
}

function me(over: Partial<Me> = {}): Me {
  return { mode: "local", authenticated: true, role: null, workspace_id: "default", user: null,
    scopes: ["read", "operate", "approve"], can_admin: false, session: null, features: { demo_agents: true }, ...over };
}

describe("navigation model", () => {
  const pages = pageRoutes();

  it("covers every page in app/, and every route entry is a real page", () => {
    expect(pages.length).toBeGreaterThanOrEqual(35); // the 33 pre-W0 routes + /improve + /release
    expect(ROUTES.map((r) => r.pattern).sort()).toEqual(pages);
  });

  it("has no dead links: every nav item and legacy replacement is a page", () => {
    for (const s of SECTIONS) for (const i of s.items) expect(pages, i.href).toContain(i.href);
    for (const l of Object.values(LEGACY)) if (l.replacement) expect(pages).toContain(l.replacement.href);
    for (const href of Object.keys(LEGACY)) expect(SECTIONS.find((s) => s.id === "legacy")!.items.map((i) => i.href)).toContain(href);
  });

  it("has the seven primary sections in order, and every route belongs to one", () => {
    expect(PRIMARY_SECTIONS.map((s) => s.label)).toEqual(["Home", "Observe", "Evaluate", "Improve", "Release", "Configure", "Settings"]);
    for (const r of ROUTES.filter((x) => x.nav)) expect(resolve(r.pattern.replace(/\[[^\]]+\]/g, "abc")).section, r.pattern).not.toBeNull();
  });

  it("reaches every list page in one click and every legacy page in two", () => {
    const listPages = ROUTES.filter((r) => r.nav && !r.title).map((r) => r.pattern);
    const navHrefs = SECTIONS.flatMap((s) => s.items.map((i) => i.href));
    for (const p of listPages) expect(navHrefs, p).toContain(p);
  });

  it("resolves the most specific route, with breadcrumbs and titles", () => {
    expect(resolve("/agent-evaluations/verdicts/0123456789abcdef").route?.pattern).toBe("/agent-evaluations/verdicts/[id]");
    expect(resolve("/agent-evaluations/0123456789abcdef").route?.pattern).toBe("/agent-evaluations/[id]");
    expect(breadcrumbs("/agent-evaluations/experiments/75cb6e19fc0f4708b13101ab822e78eb")).toEqual([
      { label: "Improve" }, { label: "Improvements", href: "/improve" }, { label: "Experiment 75cb6e19" }]);
    expect(breadcrumbs("/runs")).toEqual([{ label: "Observe" }, { label: "Traces" }]);
    expect(breadcrumbs("/")).toEqual([]);
    expect(documentTitle("/release")).toBe("Release readiness · AgentTrace");
    expect(resolve("/no/such/page").route).toBeNull();
    expect(resolve("/evaluations/abc").legacy?.replacement?.href).toBe("/agent-evaluations");
    expect(resolve("/agent-evaluations").legacy).toBeNull();
  });

  it("hides demo-only and admin-only items without granting anything", () => {
    const all = visibleSections({ demo: true, admin: true }).flatMap((s) => s.items.map((i) => i.href));
    const plain = visibleSections({ demo: false, admin: false }).flatMap((s) => s.items.map((i) => i.href));
    expect(all).toContain("/admin");
    expect(plain).not.toContain("/admin");
    for (const h of ["/playground", "/evaluations", "/experiments", "/autopilot", "/optimize", "/configurations"]) expect(plain).not.toContain(h);
    expect(visibleSections({ demo: false, admin: false }).some((s) => s.id === "legacy")).toBe(false);
  });

  it("never links held-out datasets from the navigation", () => {
    for (const s of SECTIONS) for (const i of s.items) expect(i.href).not.toMatch(/held|holdout|dataset.*role/i);
  });
});

describe("status vocabulary", () => {
  it("maps the required states to distinct, consistent treatments", () => {
    expect(statusKind("CREATED")).toBe("draft");
    expect(statusKind("APPROVED")).toBe("approved");
    expect(statusKind("COMPLETED")).toBe("completed");
    expect(statusKind("FAILED")).toBe("failed");
    expect(statusKind("INCONCLUSIVE")).toBe("inconclusive");
    expect(statusKind("ineligible")).toBe("ineligible");
    expect(statusKind("blocked unsafe")).toBe("failed");
    expect(statusToneOf("SOMETHING_NEW")).toBe("neutral"); // unknown is never shown as success
    expect(statusToneOf(null)).toBe("neutral");
  });

  it("shows the server's value as text", () => {
    render(<StatusBadge status="TIMED_OUT" />);
    expect(screen.getByText("Timed out").getAttribute("data-status-kind")).toBe("failed");
  });
});

describe("approval provenance", () => {
  it("never presents a self-approval as independent", () => {
    const { container, rerender } = render(<ApprovalBadge approvedBy="key:p2-owner-dev" selfApproval basis="development exception" />);
    expect(container.querySelector("[data-approval]")?.getAttribute("data-approval")).toBe("self");
    expect(screen.getByText(/self-approved · development exception/)).toBeTruthy();
    rerender(<ApprovalBadge approvedBy="alice" selfApproval={false} />);
    expect(container.querySelector("[data-approval]")?.getAttribute("data-approval")).toBe("independent");
    rerender(<ApprovalBadge approvedBy={null} selfApproval={false} />);
    expect(screen.getByText("not approved")).toBeTruthy();
  });
});

describe("untrusted content", () => {
  const hostile = 'See https://evil.example/reset and <a href="https://evil.example">click</a><script>alert(1)</script><img src=x onerror=alert(1)>';

  it("renders as text: no links, no markup, no script", () => {
    for (const el of [<UntrustedText key="u" text={hostile} />, <Preview key="p" text={hostile} />]) {
      const { container, unmount } = render(el);
      expect(container.querySelector("a, script, img")).toBeNull();
      expect(container.textContent).toContain("https://evil.example/reset");
      unmount();
    }
  });

  it("is never injected as HTML anywhere in the application", () => {
    const files = [...sourceFiles(path.join(ROOT, "app")), ...sourceFiles(path.join(ROOT, "components")), ...sourceFiles(path.join(ROOT, "lib"))];
    for (const f of files) expect(fs.readFileSync(f, "utf8"), f).not.toMatch(/dangerouslySetInnerHTML|\.innerHTML\s*=/);
  });

  it("keeps the server-side API key out of browser code", () => {
    const client = [...sourceFiles(path.join(ROOT, "app")), ...sourceFiles(path.join(ROOT, "components")), ...sourceFiles(path.join(ROOT, "lib"))]
      .filter((f) => !f.includes(`${path.sep}lib${path.sep}server${path.sep}`) && !f.includes(`${path.sep}app${path.sep}api${path.sep}`));
    for (const f of client) {
      const src = fs.readFileSync(f, "utf8");
      expect(src, f).not.toMatch(/AGENTTRACE_WEB_API_KEY|localStorage\.setItem|sessionStorage\.setItem|NEXT_PUBLIC_[A-Z_]*KEY/);
    }
  });
});

describe("theme", () => {
  afterEach(() => { document.documentElement.removeAttribute("data-theme"); document.cookie = "agenttrace-theme=; Max-Age=0; Path=/"; });

  it("defaults to dark and lets system follow the OS", () => {
    expect(parseTheme(undefined)).toBe("dark");
    expect(parseTheme("bogus")).toBe("dark");
    expect(themeAttribute("light")).toBe("light");
    expect(themeAttribute("system")).toBeUndefined();
  });

  it("applies immediately and remembers the choice in a cookie", () => {
    applyTheme("light");
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    expect(readThemeCookie(document.cookie)).toBe("light");
    applyTheme("system");
    expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
    expect(readThemeCookie(document.cookie)).toBe("system");
  });

  it("meets WCAG AA text contrast in both themes", () => {
    const css = fs.readFileSync(path.join(APP, "globals.css"), "utf8");
    const block = (sel: RegExp) => Object.fromEntries([...(sel.exec(css)?.[1] ?? "").matchAll(/--color-([\w-]+):\s*(#[0-9a-f]{6})/gi)].map((m) => [m[1], m[2]]));
    const lum = (hex: string) => {
      const c = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255).map((x) => (x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4));
      return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
    };
    const ratio = (a: string, b: string) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
    const themes = { dark: block(/@theme\s*{([^}]*)}/), light: block(/:root\[data-theme="light"\]\s*{([^}]*)}/) };
    for (const [name, t] of Object.entries(themes)) {
      for (const fg of ["fg", "muted", "faint", "accent", "ok", "bad", "warn", "info", "accent-2"]) {
        for (const bg of ["bg", "panel", "panel-2"]) expect(ratio(t[fg], t[bg]), `${name}: ${fg} on ${bg}`).toBeGreaterThanOrEqual(4.5);
      }
      expect(ratio(t["on-accent"], t.accent), `${name}: on-accent`).toBeGreaterThanOrEqual(4.5);
    }
  });
});

describe("sidebar and mobile navigation", () => {
  beforeEach(() => { vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ checks: {} }), { status: 200 }))); });
  afterEach(() => { vi.unstubAllGlobals(); });

  async function renderNav(p: string, identity: Me) {
    pathname = p;
    const { default: Sidebar, MobileNav } = await import("@/components/Sidebar");
    const view = render(<AuthProvider initial={identity}><Sidebar /><MobileNav /></AuthProvider>);
    await act(async () => { await Promise.resolve(); }); // let the system-status request settle
    return view;
  }

  it("groups links by section and marks the current one", async () => {
    await renderNav("/agent-evaluations/experiments/75cb6e19fc0f4708b13101ab822e78eb", me());
    const nav = screen.getAllByRole("navigation", { name: "Main" })[0];
    const current = within(nav).getByRole("link", { current: "page" });
    expect(current.textContent).toBe("Improvements");
    for (const label of ["Home", "Observe", "Evaluate", "Improve", "Release", "Configure", "Settings"]) expect(within(nav).getByText(label)).toBeTruthy();
    expect(within(nav).queryByRole("link", { name: "Administration" })).toBeNull(); // local mode: no admin UI
    expect(within(nav).queryByRole("link", { name: "Playground" })).toBeNull(); // legacy group collapsed
    fireEvent.click(within(nav).getByRole("button", { name: /Legacy/ }));
    expect(within(nav).getByRole("link", { name: "Playground" })).toBeTruthy();
  });

  it("opens the legacy group when the current page is legacy", async () => {
    await renderNav("/autopilot/jobs/abc", me());
    const nav = screen.getAllByRole("navigation", { name: "Main" })[0];
    expect(within(nav).getByRole("link", { current: "page" }).textContent).toBe("Autopilot (V2)");
  });

  it("offers administration only to administrators", async () => {
    await renderNav("/", me({ mode: "oidc", can_admin: true, scopes: ["read", "admin"], role: "admin", user: { id: "u", email: null, name: "A" } }));
    expect(within(screen.getAllByRole("navigation", { name: "Main" })[0]).getByRole("link", { name: "Administration" })).toBeTruthy();
  });

  it("mobile menu opens as a dialog, closes on Escape and returns focus", async () => {
    await renderNav("/runs", me());
    const toggle = screen.getByRole("button", { name: "Open navigation" });
    fireEvent.click(toggle);
    const dialog = screen.getByRole("dialog", { name: "Navigation" });
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(document.activeElement?.getAttribute("aria-label")).toBe("Close navigation");
    expect(within(dialog).getByRole("link", { current: "page" }).textContent).toBe("Traces");
    act(() => { fireEvent.keyDown(document, { key: "Escape" }); });
    expect(screen.queryByRole("dialog", { name: "Navigation" })).toBeNull();
    expect(document.activeElement).toBe(toggle);
  });

  it("renders no navigation on the sign-in page", async () => {
    const { container } = await renderNav("/signin", me({ mode: "oidc", authenticated: false, scopes: [] }));
    expect(container.querySelector("nav")).toBeNull();
  });
});
