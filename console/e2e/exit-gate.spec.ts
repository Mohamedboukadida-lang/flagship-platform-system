import AxeBuilder from "@axe-core/playwright";
import { expect, type Page, test } from "@playwright/test";
import path from "node:path";

import { REAL_MODELS, signIn, watchErrors } from "./helpers";

// The M3 exit gate (spec section 17): log in, upload, ask, click a citation. With the model
// stub, the answer is the first sentence of the first source; with real models, any answer
// that cites the uploaded document.
const FIXTURE = path.join(import.meta.dirname, "fixtures", "expense-policy.md");
const FIRST_SENTENCE = "Meal receipts must be submitted within 14 days of the trip.";
const WAIT = REAL_MODELS ? 600_000 : 30_000;

async function expectNoAxeViolations(page: Page): Promise<void> {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  const found = results.violations.map(
    (v) => `${v.id} (${v.impact ?? "?"}): ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`,
  );
  expect(found).toEqual([]);
}

test("log in, upload, ask, open the cited passage", async ({ page }) => {
  const errors = await watchErrors(page);

  await test.step("sign in", async () => {
    await page.goto("/documents");
    await signIn(page, "alice");
    await expect(page.getByRole("heading", { name: "Documents", level: 1 })).toBeVisible();
  });

  await test.step("upload a document and wait until it is ready", async () => {
    const name = `E2E ${String(Date.now())}`;
    const form = page.getByRole("form", { name: "New collection" });
    await form.getByLabel("Name").fill(name);
    await form.getByRole("button", { name: "Create collection" }).click();
    await expect(page.getByRole("heading", { name, level: 2 })).toBeVisible();
    await page.getByLabel("Add files").setInputFiles(FIXTURE);
    await expect(page.getByText("expense-policy.md: Uploaded")).toBeVisible();
    const row = page.getByRole("row", { name: /expense-policy/ });
    await expect(row.getByText("Ready", { exact: true })).toBeVisible({ timeout: WAIT });
  });

  await test.step("the documents page passes axe", async () => {
    await expectNoAxeViolations(page);
  });

  const answer = page.getByRole("article", { name: "Answer" });
  await test.step("ask and get a cited answer", async () => {
    await page.getByRole("link", { name: "Chat", exact: true }).click();
    await page.getByLabel("Message", { exact: true }).fill("When must meal receipts be submitted?");
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/chat\/[0-9a-f-]{36}$/);
    await expect(page.getByRole("button", { name: "Helpful", exact: true })).toBeVisible({
      timeout: WAIT,
    });
    if (!REAL_MODELS) {
      await expect(answer.locator("p").first()).toHaveText(`${FIRST_SENTENCE}1`);
    }
  });

  await test.step("open the cited passage, then close it with Escape", async () => {
    const marker = answer.getByRole("button", { name: /^Source 1: expense-policy$/ }).first();
    await marker.click();
    const passage = page.getByRole("dialog");
    await expect(passage.locator("blockquote")).toContainText("14 days");
    await expect(passage).toBeFocused();
    await expectNoAxeViolations(page);
    await page.keyboard.press("Escape");
    await expect(passage).toBeHidden();
    await expect(marker).toBeFocused();
  });

  await test.step("the chat page passes axe", async () => {
    await expectNoAxeViolations(page);
  });

  expect(errors).toEqual([]);
});
