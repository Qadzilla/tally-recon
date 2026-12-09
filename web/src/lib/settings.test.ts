import { describe, expect, it } from "vitest";

import type { Vendor } from "./api";
import { filterVendors, ruleKeyword } from "./settings";

function vendor(bank_name: string, category: string, nickname: string | null = null): Vendor {
  return {
    bank_name,
    nickname,
    category,
    category_source: category === "Uncategorized" ? "none" : "rule",
    rule: null,
    count: 1,
    spent_cents: 100,
    received_cents: 0,
    last_date: "2026-10-01",
  };
}

describe("ruleKeyword", () => {
  it("is the bank's name, lower case with single spaces", () => {
    expect(ruleKeyword({ bank_name: "Con  Ed Of Ny " })).toBe("con ed of ny");
  });
});

describe("filterVendors", () => {
  const vendors = [
    vendor("Con Ed Of Ny", "Utilities", "Electric"),
    vendor("Park Slope Vet Clinic", "Uncategorized"),
    vendor("Trader Joe's", "Groceries"),
  ];

  it("searches the bank's name and the nickname", () => {
    expect(filterVendors(vendors, "electric", false).map((v) => v.bank_name)).toEqual(["Con Ed Of Ny"]);
    expect(filterVendors(vendors, " JOE ", false).map((v) => v.bank_name)).toEqual(["Trader Joe's"]);
    expect(filterVendors(vendors, "", false)).toHaveLength(3);
  });

  it("can keep only the uncategorized", () => {
    expect(filterVendors(vendors, "", true).map((v) => v.bank_name)).toEqual(["Park Slope Vet Clinic"]);
    expect(filterVendors(vendors, "joe", true)).toEqual([]);
  });
});
