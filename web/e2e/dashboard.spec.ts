import { mkdirSync } from "node:fs";
import { join } from "node:path";

import { expect, test } from "@playwright/test";

// Screenshots for the README and docs are written by this run, so they always show the
// current dashboard on the demo data.
const SHOTS = join(__dirname, "..", "..", "docs", "screenshots");
const API = process.env.TALLY_E2E_API!;
mkdirSync(SHOTS, { recursive: true });

test.describe.configure({ mode: "serial" });

test("today shows what needs you and what is new, and remembers what you have seen", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Today", level: 1 })).toBeVisible();
  const reviewTotal = (await (await page.request.get(`${API}/v1/review`)).json()).total as number;
  const needs = page.getByTestId("needs-you");
  await expect(needs).toContainText(`${reviewTotal}matches to review`);
  const since = page.getByTestId("since");
  // A fresh browser has no watermark yet, so this is a first visit.
  await expect(since.getByRole("heading", { name: /The last seven days \(\d+\)/ })).toBeVisible();
  await expect(since.locator("tbody tr").first()).toBeVisible();
  const pinned = (await (await page.request.get(`${API}/v1/pinned`)).json()).data.questions as { question: string }[];
  await expect(page.getByTestId("pinned").locator("li")).toHaveCount(pinned.length);
  await page.screenshot({ path: join(SHOTS, "today.png"), animations: "disabled" });
  await since.getByRole("button", { name: "Mark all as seen" }).click();
  await expect(since.getByText("You're up to date.")).toBeVisible();
  await page.reload();
  await expect(page.getByTestId("since").getByText("You're up to date.")).toBeVisible();
  await page.locator("body").press("r");
  await expect(page).toHaveURL(/\/review$/);
});

test("reconciliation page shows balanced sources and unmatched items", async ({ page }) => {
  await page.goto("/reconciliation");
  await expect(page.getByRole("heading", { name: "Reconciliation", level: 1 })).toBeVisible();
  await expect(page.getByText("totals balance")).toBeVisible();
  for (const source of ["gl", "bills", "receipts"]) {
    await expect(page.getByTestId(`source-${source}`)).toBeVisible();
  }
  await expect(page.getByTestId("source-gl").getByText("balanced")).toBeVisible();
  await expect(page.getByRole("heading", { name: /Bank transactions with no book record/ })).toBeVisible();
  const rows = page.locator("section").first().locator("tbody tr");
  await expect(rows.first()).toBeVisible();
  await page.screenshot({ path: join(SHOTS, "reconciliation.png"), animations: "disabled" });
  const before = await rows.count();
  await page.getByRole("button", { name: "Load more" }).first().click();
  await expect.poll(async () => rows.count()).toBeGreaterThan(before);
});

test("review queue: accepting a match removes it and re-runs the reconciliation", async ({ page }) => {
  await page.goto("/review");
  const total = page.getByTestId("review-total");
  await expect(total).toHaveText(/\d+ waiting for review/);
  const start = Number((await total.textContent())?.split(" ")[0]);
  const first = page.getByTestId("review-item").first();
  const matchId = await first.getAttribute("data-match-id");
  await page.screenshot({ path: join(SHOTS, "review.png"), animations: "disabled" });
  await first.getByPlaceholder("Note (optional)").fill("checked against the invoice");
  await first.getByRole("button", { name: "Accept" }).click();
  await expect(page.getByRole("status").filter({ hasText: `Accepted ${matchId}` })).toBeVisible();
  await expect(total).toHaveText(`${start - 1} waiting for review`);
  await expect(page.locator(`[data-match-id="${matchId}"]`)).toHaveCount(0);
});

test("review queue works from the keyboard", async ({ page }) => {
  await page.goto("/review");
  const items = page.getByTestId("review-item");
  await expect(items.nth(1)).toBeVisible();
  const second = await items.nth(1).getAttribute("data-match-id");
  await page.keyboard.press("j");
  await expect(page.locator(`[data-match-id="${second}"]`)).toHaveClass(/selected/);
  await page.keyboard.press("n");
  await expect(page.getByLabel(`Note for ${second}`)).toBeFocused();
  await page.keyboard.type("matched by keyboard");
  await page.keyboard.press("Escape");
  await page.keyboard.press("a");
  await expect(page.getByRole("status").filter({ hasText: `Accepted ${second}` })).toBeVisible();
  await expect(page.locator(`[data-match-id="${second}"]`)).toHaveCount(0);
  const decisions = (await (await page.request.get(`${API}/v1/decisions`)).json()).data as { match_id: string; note: string }[];
  expect(decisions.find((d) => d.match_id === second)?.note).toBe("matched by keyboard");
});

test("alerts can be filtered by severity", async ({ page }) => {
  await page.goto("/alerts");
  await expect(page.getByTestId("alert-item").first()).toBeVisible();
  await page.getByLabel("Severity").selectOption("high");
  await expect(page.getByTestId("alerts-total")).toBeVisible();
  const items = page.getByTestId("alert-item");
  await expect(items.first()).toBeVisible();
  for (const badge of await items.locator(".badge").allTextContents()) {
    expect(badge).toBe("high");
  }
  await page.screenshot({ path: join(SHOTS, "alerts.png"), animations: "disabled" });
});

test("subscriptions lists monthly charges with their yearly cost and history", async ({ page }) => {
  await page.goto("/subscriptions");
  await expect(page.getByRole("heading", { name: "Subscriptions", level: 1 })).toBeVisible();
  const facts = (await (await page.request.get(`${API}/v1/subscriptions`)).json()).data;
  const list = page.getByTestId("subscriptions");
  await expect(list.getByRole("heading", { name: `All subscriptions (${facts.active_count})` })).toBeVisible();
  const top = facts.subscriptions[0];
  const toggle = list.getByRole("button", { name: top.vendor, exact: true });
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await page.screenshot({ path: join(SHOTS, "subscriptions.png"), animations: "disabled" });
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await expect(list.getByText("Monthly charges")).toBeVisible();
  await expect(list.getByText(top.history.at(-1).transaction_ids[0])).toBeVisible();
  await list.getByLabel("Show").selectOption("fixed");
  const fixed = facts.subscriptions.filter((s: { kind: string }) => s.kind === "fixed").length;
  await expect(list.getByRole("heading", { name: `All subscriptions (${fixed})` })).toBeVisible();
});

test("budgets track the month and a limit can be set, changed and removed", async ({ page }) => {
  await page.goto("/budgets");
  await expect(page.getByRole("heading", { name: "Budgets", level: 1 })).toBeVisible();
  const before = (await (await page.request.get(`${API}/v1/budgets`)).json()).data;
  await expect(page.getByTestId("budgets").getByRole("heading", { name: `Your budgets (${before.budgets.length})` })).toBeVisible();
  await page.screenshot({ path: join(SHOTS, "budgets.png"), animations: "disabled" });

  // Set a limit on the first category without one, typing it the way a person would.
  const category = before.unbudgeted[0].category as string;
  const unbudgeted = page.getByTestId("unbudgeted");
  await unbudgeted.getByRole("row", { name: new RegExp(category) }).getByRole("button", { name: /^Set / }).click();
  const input = page.getByLabel(`Monthly limit for ${category}`);
  await expect(input).toBeFocused();
  await input.fill("12,34");
  await expect(page.getByRole("button", { name: "Save" })).toBeDisabled();
  await input.fill("$1,234,567.89");
  await page.getByRole("button", { name: "Save" }).click();
  const row = page.getByTestId(`budget-${category}`);
  await expect(row).toContainText("of $1,234,567.89");
  const saved = (await (await page.request.get(`${API}/v1/budgets`)).json()).data;
  expect(saved.budgets.find((b: { category: string }) => b.category === category).limit_cents).toBe(123456789);

  // Change it, then remove it.
  await row.getByRole("button", { name: "Edit limit" }).click();
  await page.getByLabel(`Monthly limit for ${category}`).fill("2000");
  await page.keyboard.press("Enter");
  await expect(row).toContainText("of $2,000.00");
  await row.getByRole("button", { name: "Edit limit" }).click();
  await row.getByRole("button", { name: "Remove" }).click();
  await expect(page.getByTestId(`budget-${category}`)).toHaveCount(0);
  await expect(unbudgeted.getByRole("row", { name: new RegExp(category) })).toBeVisible();

  // Earlier months are complete: no pace marker.
  await page.getByRole("button", { name: "Previous month" }).click();
  await expect(page.getByText("a full month")).toBeVisible();
  await expect(page.locator(".budget-pace")).toHaveCount(0);
});

test("weekly brief renders computed figures", async ({ page }) => {
  await page.goto("/brief");
  const brief = page.getByTestId("brief");
  await expect(brief.getByRole("heading", { level: 1 })).toContainText("Weekly brief");
  await expect(brief.getByText(/Cash on hand is \$[\d,]+\.\d\d/)).toBeVisible();
  await expect(brief.getByRole("heading", { name: "Method" })).toBeVisible();
  await page.screenshot({ path: join(SHOTS, "brief.png"), animations: "disabled" });
});

test("ask answers with citations and refuses advice", async ({ page }) => {
  await page.goto("/ask");
  await page.getByLabel("Question").fill("How much did we spend on Notion in October 2026?");
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  const answer = page.getByTestId("answer");
  await expect(answer).toContainText("on Notion from 2026-10-01 to 2026-10-31");
  await expect(answer.locator(".cite").first()).toBeVisible();
  await page.screenshot({ path: join(SHOTS, "ask.png"), animations: "disabled" });
  await page.getByRole("button", { name: "Should we cut our ad spend?" }).click();
  await expect(answer).toContainText("I can't answer that from the data");
  await expect(answer).toHaveClass(/refused/);
});

test("an answer pinned from Ask shows on Today and can be unpinned in Settings", async ({ page }) => {
  const question = "How much did we spend on AWS last month?";
  await page.goto("/ask");
  await page.getByLabel("Question").fill(question);
  await page.getByRole("button", { name: "Ask", exact: true }).click();
  const answer = page.getByTestId("answer");
  await expect(answer).toContainText("on Amazon Web Services");
  await answer.getByRole("button", { name: "Pin to Today" }).click();
  await expect(answer.getByText("Pinned to Today")).toBeVisible();

  await page.goto("/");
  const card = page.getByTestId("pinned").locator("li", { hasText: question });
  await expect(card).toContainText("You spent");
  await expect(card).not.toContainText("[");
  await expect(card).toContainText(/cites \d+ transaction/);

  await page.goto("/settings");
  await page.getByRole("button", { name: `Unpin ${question}` }).click();
  await expect(page.getByTestId("pinned-settings")).not.toContainText(question);
  await page.goto("/");
  await expect(page.getByTestId("pinned")).not.toContainText(question);
});

test("settings: categories, a vendor rule and a nickname, then undone", async ({ page }) => {
  await page.goto("/settings");
  await expect(page.getByRole("heading", { name: "Settings", level: 1 })).toBeVisible();
  await expect(page.getByTestId("data-chip")).toHaveText("Sample data");
  await expect(page.getByTestId("footer-source")).toHaveText(/Showing sandbox and synthetic data/);
  const data = page.getByTestId("data-source");
  await expect(data).toContainText("Sample data (Rho sandbox and synthetic books)");
  // The demo's data comes from Rho's sandbox, so statements go in a folder of their own.
  await expect(page.getByTestId("import-form")).toHaveCount(0);
  await expect(page.getByRole("radio", { name: /^Business/ })).toHaveAttribute("aria-checked", "true");
  // The picture starts at the profile, and never shows this machine's folder names.
  await page.getByTestId("profile").evaluate((el) => window.scrollTo(0, el.getBoundingClientRect().top + window.scrollY - 72));
  await page.screenshot({ path: join(SHOTS, "settings.png"), animations: "disabled", mask: [data.locator("code")] });

  // A category of your own...
  await page.getByLabel("New category").fill("Team events");
  await page.getByRole("button", { name: "Add category" }).click();
  await expect(page.getByRole("button", { name: "Remove Team events" })).toBeVisible();

  // ...a vendor filed under it, which adds a rule on the bank's name for the vendor...
  const vendors = page.getByTestId("vendors");
  const row = vendors.getByTestId("vendor-row").filter({ has: page.locator("select") }).first();
  const select = row.locator("select");
  const name = ((await select.getAttribute("aria-label")) ?? "").replace(/^Category for /, "");
  await select.selectOption("Team events");
  await expect(row).toContainText("your rule");
  const rules = page.getByTestId("rules");
  await expect(rules.getByRole("cell", { name: "Team events" })).toBeVisible();
  await expect(page.getByTestId("categories")).toContainText("Team events");

  // ...which keeps the category from being removed while the rule uses it.
  await page.getByRole("button", { name: "Remove Team events" }).click();
  await expect(page.getByTestId("not-saved")).toContainText("change or delete it first");

  // A nickname changes only how the vendor is shown.
  await row.getByRole("button", { name: `Rename ${name}` }).click();
  await page.getByLabel(`Name for ${name}`).fill("Our favourite vendor");
  await page.keyboard.press("Enter");
  await expect(vendors.getByText("Our favourite vendor")).toBeVisible();
  await expect(vendors.getByText(`bank: ${name}`)).toBeVisible();

  // Undo all of it, so the demo is as it was.
  await vendors.getByRole("button", { name: "Rename Our favourite vendor" }).click();
  await page.getByRole("button", { name: "Use bank name" }).click();
  await rules.getByRole("button", { name: "Delete" }).click();
  await expect(rules.getByText("No rules of your own yet.")).toBeVisible();
  await page.getByRole("button", { name: "Remove Team events" }).click();
  await expect(page.getByRole("button", { name: "Remove Team events" })).toHaveCount(0);
  const after = (await (await page.request.get(`${API}/v1/settings`)).json()).data;
  expect([after.categories, after.rules, after.nicknames]).toEqual([[], [], 0]);
});
