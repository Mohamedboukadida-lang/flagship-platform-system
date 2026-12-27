import { expect, type Page } from "@playwright/test";

export const PASSWORD = process.env.E2E_PASSWORD ?? "";
export const REAL_MODELS = process.env.E2E_MODELS === "ollama";

/** Collects console errors, CSP and Trusted Types violations included, from the first load. */
export async function watchErrors(page: Page): Promise<string[]> {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("pageerror", (error) => errors.push(error.message));
  await page.addInitScript(() => {
    document.addEventListener("securitypolicyviolation", (event) => {
      console.error(`CSP violation: ${event.violatedDirective} blocked ${event.blockedURI}`);
    });
  });
  return errors;
}

/** Signs in through Keycloak, which skips its form while its own session lasts. */
export async function signIn(page: Page, user: string): Promise<void> {
  expect(PASSWORD, "E2E_PASSWORD is set by e2e/run.sh").not.toBe("");
  await page.getByRole("button", { name: "Sign in" }).click();
  const signedIn = page.getByRole("button", { name: "Sign out" });
  const form = page.locator("#username");
  await expect(form.or(signedIn)).toBeVisible();
  if (await form.isVisible()) {
    await form.fill(user);
    await page.locator("#password").fill(PASSWORD);
    await page.locator("#kc-login").click();
  }
  await expect(signedIn).toBeVisible();
}
