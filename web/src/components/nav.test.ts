import { describe, expect, it } from "vitest";

import { visibleLinks } from "./nav";

const labels = (h: Parameters<typeof visibleLinks>[0]) => visibleLinks(h).map((l) => l.label);

describe("visibleLinks", () => {
  it("hides reconciliation pages when there are no books to reconcile", () => {
    expect(labels({ workspace: true, report: false })).not.toContain("Reconciliation");
    expect(labels({ workspace: true, report: false })).not.toContain("Review");
    expect(labels({ workspace: true, report: false })).toContain("Settings");
  });

  it("shows everything with a report, and before health has loaded", () => {
    expect(labels({ workspace: true, report: true })).toContain("Review");
    expect(labels(null)).toContain("Reconciliation");
    // With no workspace at all the pages explain how to start one.
    expect(labels({ workspace: false, report: false })).toContain("Reconciliation");
  });
});
