import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import DatasetsPage from "@/app/datasets/page";

let query = "id=d1";
vi.mock("next/navigation", () => ({
  usePathname: () => "/datasets", useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(query),
}));

const v1 = { id: "v1", dataset_id: "d1", version: 1, content_hash: "a".repeat(64), schema_version: "agenttrace.cases/v1",
  case_count: 2, size_bytes: 10, case_ids: ["c1", "c2"], note: null, created_by: "user:u", created_at: "2026-11-25T00:00:00Z" };
const ds = { id: "d1", name: "support", description: null, agent_id: "support_agent", source: "src-a", created_by: "user:u",
  created_at: "2026-11-25T00:00:00Z", version_count: 1, latest_version: v1 };

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

afterEach(() => { vi.restoreAllMocks(); query = "id=d1"; });

function route(upload: () => Response) {
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === "POST" && url.endsWith("/versions")) return upload();
    if (url.endsWith("/v3/datasets")) return json({ items: [ds] });
    if (url.endsWith("/versions")) return json({ items: [v1] });
    return json(ds);
  });
}

describe("datasets page", () => {
  it("lists datasets and says when an upload changed nothing", async () => {
    route(() => json({ ...v1, created: false }, 200));
    render(<DatasetsPage />);
    await waitFor(() => expect(screen.getByTestId("dataset-support").textContent).toMatch(/v1, 2 cases/));
    expect(screen.getByTestId("versions-table").textContent).toMatch(/aaaaaaaaaaaa/);
    fireEvent.change(screen.getByLabelText("Cases JSONL"), { target: { value: '{"id": "c1", "input": {}}' } });
    fireEvent.click(screen.getByRole("button", { name: /Upload/ }));
    await waitFor(() => expect(screen.getByTestId("upload-result").textContent).toMatch(/Identical to existing version v1; nothing changed/));
  });
  it("shows validation errors by line", async () => {
    route(() => json({ error: { code: "invalid_cases", message: "1 invalid case(s)",
      details: [{ line: 2, error: "tool mode 'live' is never allowed in an evaluation dataset" }] } }, 422));
    render(<DatasetsPage />);
    await waitFor(() => screen.getByLabelText("Cases JSONL"));
    fireEvent.change(screen.getByLabelText("Cases JSONL"), { target: { value: "x" } });
    fireEvent.click(screen.getByRole("button", { name: /Upload/ }));
    await waitFor(() => expect(screen.getByText(/line 2: tool mode 'live' is never allowed/)).toBeTruthy());
  });
});
