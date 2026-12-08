import { describe, expect, it } from "vitest";

import { dayLabel, monthLabel, formatBps, formatCount, formatMoney, formatPct, label, ordinal, parseMoney, shortId, toMajorText } from "./format";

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

describe("parseMoney", () => {
  it("reads whole and decimal amounts into minor units", () => {
    expect(parseMoney("2500")).toBe(250000);
    expect(parseMoney("2,500.5")).toBe(250050);
    expect(parseMoney(" $12,345.67 ")).toBe(1234567);
    expect(parseMoney("0.01")).toBe(1);
    expect(parseMoney("1000", "JPY")).toBe(1000);
  });

  it("refuses anything ambiguous, negative or zero", () => {
    for (const bad of ["", "abc", "-5", "0", "0.00", "1.234", "1,23", "12,34.00", "1.2.3", "5e3", "1,000,00"]) {
      expect(parseMoney(bad), bad).toBeNull();
    }
    expect(parseMoney("1.5", "JPY")).toBeNull();
  });
});

describe("formatPct and ordinal", () => {
  it("truncates basis points to whole percent", () => {
    expect(formatPct(8299)).toBe("82%");
    expect(formatPct(10000)).toBe("100%");
    expect(formatPct(-250)).toBe("-2%");
  });

  it("writes day-of-month ordinals", () => {
    expect([1, 2, 3, 4, 11, 12, 13, 21, 22, 23, 31].map(ordinal)).toEqual(
      ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "23rd", "31st"],
    );
  });
});

describe("toMajorText", () => {
  it("round-trips with parseMoney", () => {
    expect(toMajorText(250000)).toBe("2500");
    expect(toMajorText(250050)).toBe("2500.50");
    expect(toMajorText(1000, "JPY")).toBe("1000");
    for (const cents of [1, 99, 100, 123456789]) expect(parseMoney(toMajorText(cents))).toBe(cents);
  });
});

describe("monthLabel and dayLabel", () => {
  it("formats calendar months and days without shifting time zones", () => {
    expect(monthLabel("2026-11")).toBe("Nov 2026");
    expect(monthLabel("2026-01", "long")).toBe("January 2026");
    expect(dayLabel("2026-12-01")).toBe("Dec 1");
    expect(dayLabel("not a date")).toBe("not a date");
  });
});
