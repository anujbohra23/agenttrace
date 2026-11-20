import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuditLog } from "@/components/admin/Audit";
import { buildNewKey, createProblem, KeyCreateForm, KeyRow, Keys } from "@/components/admin/Keys";
import { Members } from "@/components/admin/People";
import { SecretOnce } from "@/components/admin/SecretOnce";
import { adminApi, type ApiKeyInfo } from "@/lib/admin";
import { AuthProvider, type Me } from "@/lib/auth";

vi.mock("next/navigation", () => ({
  usePathname: () => "/admin", useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  useSearchParams: () => new URLSearchParams("tab=keys"),
}));

const SECRET = "atk_" + "S".repeat(43);
const ADMIN: Me = { mode: "oidc", authenticated: true, role: "admin", workspace_id: "acme",
  user: { id: "u-root", email: "root@example.com", name: "Root" }, scopes: ["admin", "approve", "operate", "read"],
  can_admin: true, session: null };

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

function key(over: Partial<ApiKeyInfo> = {}): ApiKeyInfo {
  return { id: "k1", name: "orders", prefix: "atk_abcdefgh", type: "sdk", scopes: ["ingest", "read_own"],
    sources: ["orders-prod"], agents: null, bound: true, expires_at: "2027-02-18T00:00:00Z", non_expiring: false,
    expiry_override: null, last_used_at: null, created_by: "user:u-root", created_at: "2026-11-20T00:00:00Z",
    rotated_from: null, revoked_at: null, state: "active", ...over };
}

afterEach(() => { vi.restoreAllMocks(); });

describe("one-time secret", () => {
  it("shows the secret, never writes it to browser storage, and is gone once closed", async () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    vi.spyOn(adminApi, "keys").mockResolvedValue({ items: [] });
    vi.spyOn(adminApi, "sources").mockResolvedValue({ items: [] });
    vi.spyOn(adminApi, "createKey").mockResolvedValue({ key: key(), secret: SECRET, secret_notice: "shown once" });
    const log = vi.spyOn(console, "log");
    const { container } = render(<AuthProvider initial={ADMIN}><Keys /></AuthProvider>);
    fireEvent.change(screen.getByLabelText("Key name"), { target: { value: "orders" } });
    fireEvent.change(screen.getByLabelText("Key sources"), { target: { value: "orders-prod" } });
    fireEvent.click(screen.getByRole("button", { name: "Create key" }));
    await waitFor(() => expect(screen.getByTestId("secret-value").textContent).toBe(SECRET));
    fireEvent.click(screen.getByRole("button", { name: "Copy secret" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(SECRET));
    const done = screen.getByRole("button", { name: "Done" });
    expect((done as HTMLButtonElement).disabled).toBe(true); // must confirm it was stored
    fireEvent.click(screen.getByLabelText(/I have stored this secret/));
    fireEvent.click(done);
    expect(screen.queryByTestId("secret-once")).toBeNull();
    expect(container.innerHTML).not.toContain(SECRET);
    expect(document.body.innerHTML).not.toContain(SECRET);
    for (const call of setItem.mock.calls) expect(String(call[1])).not.toContain(SECRET);
    for (const call of log.mock.calls) expect(String(call)).not.toContain(SECRET);
    expect(window.location.href).not.toContain(SECRET);
  });
  it("renders standalone with the key name", () => {
    render(<SecretOnce secret={SECRET} keyName="ci" onClose={() => {}} />);
    expect(screen.getByText(/Store the secret for “ci” now/)).toBeTruthy();
  });
});

describe("key creation form", () => {
  const base = { name: "k", type: "sdk" as const, sources: "a, b", agents: "", scopes: ["ingest", "read_own"], days: 90, noExpiry: false, reason: "" };
  it("builds exactly what the API expects", () => {
    expect(buildNewKey(base)).toEqual({ name: "k", type: "sdk", sources: ["a", "b"], agents: null, scopes: ["ingest", "read_own"], expires_days: 90, no_expiry_reason: null });
    expect(buildNewKey({ ...base, type: "service", scopes: ["read"] }).sources).toEqual([]);
    expect(buildNewKey({ ...base, noExpiry: true, reason: " pilot " })).toMatchObject({ expires_days: null, no_expiry_reason: "pilot" });
  });
  it("explains what is missing (the backend validates again)", () => {
    expect(createProblem(buildNewKey({ ...base, sources: "" }))).toMatch(/at least one source/);
    expect(createProblem(buildNewKey({ ...base, noExpiry: true, reason: " " }))).toMatch(/needs a recorded reason/);
    expect(createProblem(buildNewKey({ ...base, scopes: [] }))).toMatch(/scope/);
    expect(createProblem(buildNewKey(base))).toBeNull();
  });
  it("offers only the scopes a key type can hold, never approve", () => {
    render(<KeyCreateForm onCreated={() => {}} knownSources={[]} />);
    expect(screen.getByLabelText("ingest")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Key type"), { target: { value: "service" } });
    expect(screen.queryByLabelText("ingest")).toBeNull();
    expect(screen.getByLabelText("read")).toBeTruthy();
    expect(screen.queryByLabelText("approve")).toBeNull();
    expect(screen.queryByLabelText("Key sources")).toBeNull();
  });
});

describe("key listing", () => {
  it("flags non-expiring, unbound and revoked keys", () => {
    render(<table><tbody>
      <KeyRow k={key({ name: "pilot", non_expiring: true, expires_at: null, expiry_override: "pilot runner" })} busy={false} onRotate={() => {}} onRevoke={() => {}} />
      <KeyRow k={key({ name: "old", type: "legacy", sources: null, bound: false, non_expiring: true, expires_at: null })} busy={false} onRotate={() => {}} onRevoke={() => {}} />
      <KeyRow k={key({ name: "gone", state: "revoked" })} busy={false} onRotate={() => {}} onRevoke={() => {}} />
    </tbody></table>);
    expect(screen.getByTestId("key-pilot").textContent).toMatch(/NON-EXPIRING: pilot runner/);
    expect(screen.getByTestId("key-old").textContent).toMatch(/UNBOUND/);
    expect(screen.getByTestId("key-old").textContent).toMatch(/NON-EXPIRING \(legacy\)/);
    expect(screen.getByTestId("key-gone").querySelector("button")).toBeNull(); // no actions on revoked keys
  });
});

describe("members", () => {
  it("never offers self-changes and sends the expected role with a change", async () => {
    vi.spyOn(adminApi, "members").mockResolvedValue({ items: [
      { user_id: "u-root", email: "root@example.com", name: "Root", role: "admin", disabled: false, disabled_at: null, disabled_by: null,
        last_login_at: null, member_since: "", added_by: "", role_updated_at: null, role_updated_by: null },
      { user_id: "u-ops", email: "ops@example.com", name: null, role: "operator", disabled: false, disabled_at: null, disabled_by: null,
        last_login_at: null, member_since: "", added_by: "", role_updated_at: null, role_updated_by: null }] });
    const change = vi.spyOn(adminApi, "changeRole").mockResolvedValue({} as never);
    render(<AuthProvider initial={ADMIN}><Members /></AuthProvider>);
    await waitFor(() => screen.getByTestId("member-root@example.com"));
    expect((screen.getByLabelText("Role for root@example.com") as HTMLSelectElement).disabled).toBe(true);
    expect(screen.getByTestId("member-root@example.com").textContent).not.toMatch(/Disable/);
    fireEvent.change(screen.getByLabelText("Role for ops@example.com"), { target: { value: "viewer" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(change).toHaveBeenCalledWith("u-ops", "viewer", "operator"));
  });
});

describe("audit log", () => {
  it("pages with the API's opaque cursor until it ends", async () => {
    const ev = (id: string) => ({ id, at: "2026-11-20T12:00:00Z", actor: "cli:t", action: "user.enabled", outcome: "ok", target_type: null, target_id: null, details: {} });
    const fetchMock = vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(json({ items: [ev("a"), ev("b")], next_cursor: "CUR1" }))
      .mockResolvedValueOnce(json({ items: [ev("c")], next_cursor: null }));
    render(<AuditLog pageSize={2} />);
    await waitFor(() => expect(screen.getAllByTestId("audit-row")).toHaveLength(2));
    fireEvent.click(screen.getByRole("button", { name: "Load more" }));
    await waitFor(() => expect(screen.getAllByTestId("audit-row")).toHaveLength(3));
    expect(String(fetchMock.mock.calls[1][0])).toContain("cursor=CUR1");
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
    expect(screen.getByText("3 events (all)")).toBeTruthy();
  });
});
