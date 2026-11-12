import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { CapabilityBadges } from "@/components/v3/Capability";
import { ResultBadge } from "@/components/v3/Findings";

describe("CapabilityBadges", () => {
  it("strikes through capabilities the agent declared but the server did not grant", () => {
    render(<CapabilityBadges level="OBSERVE" declared={["OBSERVE", "REPLAY", "OPTIMIZE"]} />);
    expect(screen.getByText("observe").className).not.toMatch(/line-through/);
    expect(screen.getByText("replay").className).toMatch(/line-through/);
    expect(screen.getByText("optimize").getAttribute("title")).toMatch(/not granted/);
  });
  it("shows granted levels cumulatively", () => {
    render(<CapabilityBadges level="OPTIMIZE" declared={["OBSERVE", "REPLAY", "OPTIMIZE"]} />);
    for (const c of ["observe", "replay", "optimize"]) expect(screen.getByText(c).className).not.toMatch(/line-through/);
  });
});

describe("ResultBadge", () => {
  it("explains UNKNOWN as insufficient evidence, never a pass", () => {
    render(<ResultBadge r="UNKNOWN" />);
    expect(screen.getByText("UNKNOWN").getAttribute("title")).toMatch(/Never counted as a pass/);
  });
});
