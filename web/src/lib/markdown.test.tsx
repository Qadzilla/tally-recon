import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { withCitations } from "./citations";
import { renderMarkdown } from "./markdown";

const BRIEF = `# Weekly brief: Acme Labs

Week of 2026-11-24 to 2026-11-30.

## Summary

- Cash on hand is $11,048,884.80.
- The largest payment was **$266,297.00**.

| Account | Balance |
| --- | --- |
| Operating | $10.00 |
| **Total** | **$10.00** |
`;

describe("renderMarkdown", () => {
  it("renders the subset the brief uses", () => {
    const { container } = render(<div>{renderMarkdown(BRIEF)}</div>);
    expect(container.querySelector("h1")?.textContent).toBe("Weekly brief: Acme Labs");
    expect(container.querySelector("h2")?.textContent).toBe("Summary");
    expect([...container.querySelectorAll("li")].map((li) => li.textContent)).toEqual([
      "Cash on hand is $11,048,884.80.",
      "The largest payment was $266,297.00.",
    ]);
    expect(container.querySelector("li strong")?.textContent).toBe("$266,297.00");
    expect([...container.querySelectorAll("th")].map((th) => th.textContent)).toEqual(["Account", "Balance"]);
    expect(container.querySelectorAll("tbody tr")).toHaveLength(2);
    expect(container.querySelector("p")?.textContent).toBe("Week of 2026-11-24 to 2026-11-30.");
  });

  it("never interprets HTML", () => {
    const { container } = render(<div>{renderMarkdown("<img src=x onerror=alert(1)>")}</div>);
    expect(container.querySelector("img")).toBeNull();
    expect(container.textContent).toContain("<img");
  });
});

describe("withCitations", () => {
  it("turns transaction, alert and match IDs into chips", () => {
    const text = "Paid [019f2000-0000-7000-8000-000000001182] see a_0123456789abcdef and m_fedcba9876543210.";
    const { container } = render(<p>{withCitations(text)}</p>);
    const chips = [...container.querySelectorAll(".cite")];
    expect(chips.map((c) => c.getAttribute("title"))).toEqual([
      "019f2000-0000-7000-8000-000000001182",
      "a_0123456789abcdef",
      "m_fedcba9876543210",
    ]);
    expect(container.textContent).toContain("Paid [019f2000]");
  });
});
