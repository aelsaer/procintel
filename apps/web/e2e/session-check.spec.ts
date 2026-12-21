import { expect, test, type Page } from "@playwright/test";

const ME = {
  subject: "local-owner",
  email: "owner@procintel.local",
  tenant_id: "00000000-0000-0000-0000-000000000101",
  tenant_name: "Local workspace",
  plan: "DEVELOPMENT",
  role: "OWNER",
};

/** Answers the session check from `answers` in turn (the last one repeats); every other call fails. */
async function mockSessionCheck(page: Page, answers: number[]): Promise<{ calls: () => number }> {
  let calls = 0;
  await page.route("**/runtime-config", (route) => route.fulfill({ status: 200, contentType: "application/json", body: "{}" }));
  await page.route("**/api/**", async (route) => {
    const pathname = new URL(route.request().url()).pathname;
    if (pathname === "/api/v1/workspace/me") {
      const status = answers[Math.min(calls, answers.length - 1)];
      calls += 1;
      await route.fulfill({
        status,
        contentType: "application/json",
        body: JSON.stringify(status === 200 ? ME : { detail: status === 401 ? "Not authenticated" : "busy" }),
      });
      return;
    }
    await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ detail: "not needed here" }) });
  });
  return { calls: () => calls };
}

test("a busy server during the session check is retried, not taken for a logout", async ({ page }) => {
  const check = await mockSessionCheck(page, [500, 500, 200]);
  await page.goto("/");
  await expect(page.getByRole("button", { name: "Αποσύνδεση" })).toBeVisible({ timeout: 20_000 });
  expect(check.calls()).toBeGreaterThanOrEqual(3);
  await expect(page).not.toHaveURL(/\/login/);
  await expect.poll(() => page.evaluate(() => window.localStorage.getItem("procintel_local_session"))).toBe("true");
});

test("a server that stays down keeps the user on the page", async ({ page }) => {
  await mockSessionCheck(page, [503]);
  await page.goto("/");
  await expect(page.locator(".auth-screen")).toHaveCount(0, { timeout: 20_000 });
  await expect(page).not.toHaveURL(/\/login/);
  await expect.poll(() => page.evaluate(() => window.localStorage.getItem("procintel_local_session"))).toBe("true");
});

test("an expired session still goes to the login screen", async ({ page }) => {
  await mockSessionCheck(page, [401]);
  await page.goto("/");
  await expect(page).toHaveURL(/\/login\?to=%2F/);
  await expect.poll(() => page.evaluate(() => window.localStorage.getItem("procintel_local_session"))).toBeNull();
});
