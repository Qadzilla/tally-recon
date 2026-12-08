import { mkdirSync } from "node:fs";
import { join } from "node:path";

import { expect, test } from "@playwright/test";

// Screenshots for the README and docs are written by this run, so they always show the
// current dashboard on the demo data.
const SHOTS = join(__dirname, "..", "..", "docs", "screenshots");
mkdirSync(SHOTS, { recursive: true });

test.describe.configure({ mode: "serial" });

test("reconciliation landing page shows balanced sources and unmatched items", async ({ page }) => {
  await page.goto("/");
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
