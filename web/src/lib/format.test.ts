import { describe, expect, it } from "vitest";

import { formatBps, formatCents, formatCount, label, shortId } from "./format";

describe("formatCents", () => {
  it("formats integer cents exactly", () => {
    expect(formatCents(0)).toBe("$0.00");
    expect(formatCents(5)).toBe("$0.05");
    expect(formatCents(1104888480)).toBe("$11,048,884.80");
    expect(formatCents(-26629700)).toBe("-$266,297.00");
    expect(formatCents(-1)).toBe("-$0.01");
  });

  it("uses the currency", () => {
    expect(formatCents(123456, "EUR")).toBe("€1,234.56");
    expect(formatCents(123456, "CHF")).toBe("1,234.56 CHF");
  });

  it("refuses non-integer amounts instead of rounding them", () => {
    expect(() => formatCents(10.5)).toThrow(RangeError);
    expect(() => formatCents(Number.MAX_SAFE_INTEGER + 2)).toThrow(RangeError);
  });
});

describe("other formats", () => {
  it("formats basis points with one truncated decimal", () => {
    expect(formatBps(7950)).toBe("79.5%");
    expect(formatBps(10000)).toBe("100.0%");
    expect(formatBps(-1234)).toBe("-12.3%");
  });

  it("groups counts and shortens IDs", () => {
    expect(formatCount(1973)).toBe("1,973");
    expect(shortId("019f2000-0000-7000-8000-000000001182")).toBe("019f2000…1182");
    expect(shortId("m_5d98")).toBe("m_5d98");
    expect(label("duplicate_charge")).toBe("Duplicate charge");
  });
});
