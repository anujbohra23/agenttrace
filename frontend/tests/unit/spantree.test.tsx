import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import SpanTree, { buildTree } from "@/components/SpanTree";
import type { Span } from "@/lib/api";

const span = (id: string, parent: string | null, name: string, kind: string, offset: number, dur: number, status = "OK"): Span => ({
  span_id: id, parent_span_id: parent, trace_id: "t", name, kind, status: status as Span["status"], sequence: offset,
  started_at: "", ended_at: null, duration_ms: dur, offset_ms: offset, input_preview: null, output_preview: null, attributes: {},
  tool_name: null, model_name: null, input_tokens: null, output_tokens: null, error_category: status === "ERROR" ? "tool_timeout" : null,
  error_message: null,
});

const SPANS = [
  span("a", null, "agent.research_agent", "agent", 0, 100),
  span("n2", "a", "node.search", "node", 50, 40, "ERROR"),
  span("n1", "a", "node.plan", "node", 1, 40),
  span("t1", "n2", "tool.search_documents", "tool", 55, 30, "ERROR"),
  span("orphan", "missing-parent", "orphan.span", "custom", 90, 1),
];

describe("buildTree", () => {
  it("nests children under parents, orders by start, and promotes orphans to roots", () => {
    const tree = buildTree(SPANS);
    expect(tree.map((n) => n.span.span_id)).toEqual(["a", "orphan"]);
    expect(tree[0].children.map((n) => n.span.name)).toEqual(["node.plan", "node.search"]);
    expect(tree[0].children[1].children[0].span.span_id).toBe("t1");
  });
});

describe("SpanTree", () => {
  it("renders rows, marks errors, selects and collapses", () => {
    const onSelect = vi.fn();
    render(<SpanTree spans={SPANS} totalMs={100} selected={null} onSelect={onSelect} />);
    expect(screen.getByText("tool.search_documents")).toBeTruthy();
    expect(screen.getAllByLabelText("error")).toHaveLength(2);
    fireEvent.click(screen.getByText("node.plan"));
    expect(onSelect).toHaveBeenCalledWith("n1");
    fireEvent.click(screen.getAllByLabelText("Collapse")[0]);
    expect(screen.queryByText("node.plan")).toBeNull();
  });
});
