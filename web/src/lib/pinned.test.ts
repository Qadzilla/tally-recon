import { describe, expect, it } from "vitest";

import { isPinned, withoutCitations } from "./pinned";

describe("withoutCitations", () => {
  it("drops the trailing list of cited IDs", () => {
    expect(withoutCitations("You spent $12.00 on Lyft. [tx-1, tx-2]")).toBe("You spent $12.00 on Lyft.");
  });

  it("leaves an answer without citations alone", () => {
    expect(withoutCitations("Runway is 20.3 months.")).toBe("Runway is 20.3 months.");
  });
});

describe("isPinned", () => {
  it("ignores case and extra spaces, as the server does", () => {
    expect(isPinned(["How much cash do I have?"], "  how much  cash do i have? ")).toBe(true);
    expect(isPinned(["How much cash do I have?"], "What is my runway?")).toBe(false);
  });
});
