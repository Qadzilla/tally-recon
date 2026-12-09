import type { Vendor } from "./api";

// The keyword a vendor's own rule uses: its name as the bank gives it.
export function ruleKeyword(v: Pick<Vendor, "bank_name">): string {
  return v.bank_name.toLowerCase().replace(/\s+/g, " ").trim();
}

export function filterVendors(vendors: Vendor[], query: string, uncategorizedOnly: boolean): Vendor[] {
  const q = query.trim().toLowerCase();
  return vendors.filter(
    (v) =>
      (!uncategorizedOnly || v.category === "Uncategorized") &&
      (!q || v.bank_name.toLowerCase().includes(q) || (v.nickname ?? "").toLowerCase().includes(q)),
  );
}
