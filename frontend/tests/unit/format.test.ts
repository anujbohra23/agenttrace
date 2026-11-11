import { describe, expect, it } from "vitest";
import { int, label, ms, pct, signed } from "@/lib/format";

describe("format", () => {
  it("formats durations across scales", () => {
    expect(ms(0.5)).toBe("0.50 ms");
    expect(ms(42)).toBe("42 ms");
    expect(ms(1500)).toBe("1.50 s");
    expect(ms(31_300)).toBe("31.3 s");
    expect(ms(null)).toBe("—");
  });
  it("keeps unknown distinct from zero", () => {
    expect(int(null)).toBe("unknown");
    expect(int(0)).toBe("0");
  });
  it("formats percentages and signed deltas", () => {
    expect(pct(0.3333, 1)).toBe("33.3%");
    expect(signed(0.042)).toBe("+0.042");
    expect(signed(-0.317)).toBe("−0.317");
    expect(signed(0)).toBe("±0.000");
  });
  it("labels taxonomy categories", () => {
    expect(label("rate_limited")).toBe("Rate limited (429)");
    expect(label("some_new_thing")).toBe("Some new thing");
  });
});
