import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { CapabilityBadges } from "@/components/v3/Capability";
import { ResultBadge } from "@/components/v3/Findings";
import { EnforcementBadge, TelemetryBadge } from "@/components/v3/Integrity";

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

describe("EnforcementBadge (AD-16)", () => {
  it("shows enforcement only when the server verified it", () => {
    render(<EnforcementBadge enforcement="enforced" verified={true} basis="gateway_verified" />);
    expect(screen.getByText("policy enforced · verified")).toBeTruthy();
  });
  it("never presents a client claim as enforcement", () => {
    render(<EnforcementBadge enforcement="enforced" verified={false} basis="unverified_claim" />);
    expect(screen.queryByText("policy enforced · verified")).toBeNull();
    expect(screen.getByText("enforcement claimed · unverified").getAttribute("title")).toMatch(/did not verify/);
  });
  it("shows nothing when no enforcement was claimed", () => {
    const { container } = render(<EnforcementBadge enforcement="none" verified={null} basis="none" />);
    expect(container.textContent).toBe("");
  });
});

describe("TelemetryBadge (AD-16)", () => {
  it("flags incomplete telemetry with its reasons", () => {
    render(<TelemetryBadge status="incomplete" issues={[{ kind: "rejected_events", count: 2 }]} />);
    const b = screen.getByText("telemetry incomplete");
    expect(b.getAttribute("title")).toMatch(/rejected by ingestion \(2\)/);
    expect(b.getAttribute("title")).toMatch(/never prove/);
  });
  it("shows nothing for complete or legacy traces", () => {
    const { container } = render(<><TelemetryBadge status="complete" /><TelemetryBadge status={null} /></>);
    expect(container.textContent).toBe("");
  });
});
