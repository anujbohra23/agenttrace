// P4-C: what a member limited to their own sources is offered. Usability only: the API enforces every rule.
import { describe, expect, it } from "vitest";
import { visibleSections } from "@/lib/nav";
import { isScoped, modelFeatures, type Me } from "@/lib/auth";
import { memberKeyProblem } from "@/lib/admin";

const hrefs = (v: Parameters<typeof visibleSections>[0]) => visibleSections(v).flatMap((s) => s.items.map((i) => i.href));

describe("source-scoped members", () => {
  it("are offered only source-aware pages, plus their own keys", () => {
    const scoped = hrefs({ demo: false, admin: false, scoped: true });
    expect(scoped).toContain("/settings/keys");
    expect(scoped).toEqual(expect.arrayContaining(["/runs", "/agent-evaluations", "/datasets", "/improve", "/release", "/onboarding"]));
    for (const hidden of ["/", "/incidents", "/policies", "/diagnoses", "/admin", "/optimize", "/playground"]) {
      expect(scoped).not.toContain(hidden);
    }
  });

  it("own-key management is not offered to everyone else", () => {
    expect(hrefs({ demo: true, admin: true })).not.toContain("/settings/keys");
    expect(hrefs({ demo: false, admin: false, scoped: false })).not.toContain("/settings/keys");
  });

  it("reads scope and model availability from /me, defaulting to the unscoped, model-enabled behaviour", () => {
    const base = { mode: "oidc", authenticated: true, role: "operator", workspace_id: "w", user: null, scopes: [],
      can_admin: false, session: null } as Me;
    expect(isScoped(base)).toBe(false);
    expect(isScoped({ ...base, sources: null })).toBe(false);
    expect(isScoped({ ...base, sources: ["pilot-a"] })).toBe(true);
    expect(modelFeatures(base)).toBe(true);
    expect(modelFeatures({ ...base, features: { demo_agents: false, model_features: false } })).toBe(false);
  });

  it("explains a key request the API would refuse", () => {
    const ok = { name: "k", type: "sdk" as const, sources: ["pilot-a"], expires_days: 30 };
    expect(memberKeyProblem(ok, ["pilot-a"])).toBeNull();
    expect(memberKeyProblem({ ...ok, sources: ["pilot-b"] }, ["pilot-a"])).toMatch(/Not one of your sources/);
    expect(memberKeyProblem({ ...ok, sources: [] }, ["pilot-a"])).toMatch(/at least one/);
    expect(memberKeyProblem({ ...ok, expires_days: 365 }, ["pilot-a"])).toMatch(/1 to 90/);
  });
});
