import { expect, test } from "@playwright/test";

test.describe.configure({ mode: "serial" });

test.afterEach(async ({ request }) => {
  // Never leave a mission running between tests.
  await request.post("http://127.0.0.1:2540/api/mission/stop").catch(() => {});
});

test("mission control plans, starts, reports status, and stops", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });

  await page.goto("/");
  await page.getByRole("button", { name: "Mission Control" }).click();
  await expect(page.locator("#mission-panel")).toBeVisible();

  await page.locator("#mission-plan").click();
  await expect(page.locator("#mission-panel")).toContainText("Waypoints:", { timeout: 20000 });
  await expect(page.getByRole("button", { name: "Approve and start" })).toBeVisible();

  await page.getByRole("button", { name: "Approve and start" }).click();
  await expect(page.locator("#mission-panel")).toContainText("TAKEOFF", { timeout: 30000 });

  await page.getByRole("button", { name: /Stop \(land\)/ }).click();
  await expect(page.locator("#mission-panel")).toContainText(/DONE|FAILED|Mission finished/, {
    timeout: 30000,
  });
  if ((await page.locator("#mission-plan").count()) === 0) {
    await page.getByRole("button", { name: "New mission" }).click();
  }
  await expect(page.locator("#mission-plan")).toBeVisible();

  expect(errors).toEqual([]);
});
