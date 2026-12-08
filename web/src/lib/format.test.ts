import { describe, expect, it } from "vitest";

import { formatBps, formatCount, formatMoney, label, shortId } from "./format";

describe("formatMoney", () => {
  it("formats integer cents exactly", () => {
    expect(formatMoney(0)).toBe("$0.00");
    expect(formatMoney(5)).toBe("$0.05");
    expect(formatMoney(1104888480)).toBe("$11,048,884.80");
    expect(formatMoney(-26629700)).toBe("-$266,297.00");
    expect(formatMoney(-1)).toBe("-$0.01");
  });

  it("uses the currency", () => {
    expect(formatMoney(123456, "EUR")).toBe("€1,234.56");
    expect(formatMoney(123456, "CHF")).toBe("1,234.56 CHF");
  });

  it("uses each currency's number of decimal places", () => {
    expect(formatMoney(123456, "JPY")).toBe("¥123,456");
    expect(formatMoney(-123456, "KWD")).toBe("-123.456 KWD");
    expect(formatMoney(5, "BHD")).toBe("0.005 BHD");
    expect(formatMoney(1500000, "KRW")).toBe("1,500,000 KRW");
    expect(formatMoney(-1, "USD")).toBe("-$0.01");
  });

  it("refuses non-integer amounts instead of rounding them", () => {
    expect(() => formatMoney(10.5)).toThrow(RangeError);
    expect(() => formatMoney(Number.MAX_SAFE_INTEGER + 2)).toThrow(RangeError);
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
