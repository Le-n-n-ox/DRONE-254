import { expect, test } from "@playwright/test";

test.describe.configure({ mode: "serial" });

test.afterEach(async ({ request }) => {
  // Never leave a mission running between tests.
  await request.post("/api/mission/stop").catch(() => {});
});

test("mission control plans, starts, reports status, and stops", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() !== "error") return;
    // A dead/degraded AI model answers 503; the panel shows that outcome and
    // the test asserts it above, so its resource message is not a failure.
    if (message.location().url.includes("/api/ai/")) return;
    errors.push(message.text());
  });

  await page.goto("/");
  await page.getByRole("button", { name: "Mission Control" }).click();
  await expect(page.locator("#mission-panel")).toBeVisible();
  await expect(page.locator("#mission-panel canvas").first()).toBeVisible();

  await page.locator("#mission-ai-text").fill("spray the whole demo field");
  await page.locator("#mission-ai").click();
  // Either the AI fills the form or it reports unavailable; both prove wiring.
  await expect(page.locator("#mission-panel")).toContainText(/AI draft applied|AI plan failed/, {
    timeout: 45000,
  });

  await page.locator("#mission-plan").click();
  await expect(page.locator("#mission-panel")).toContainText("Waypoints:", { timeout: 20000 });
  await expect(page.locator("#mission-panel")).toContainText("Battery swaps:", { timeout: 20000 });
  await expect(page.getByRole("button", { name: "Approve and start" })).toBeVisible();

  await page.getByRole("button", { name: "Approve and start" }).click();
  await expect(page.locator("#mission-panel")).toContainText("TAKEOFF", { timeout: 30000 });
  await expect(page.locator("#mission-panel")).toContainText("Wind", { timeout: 30000 });
  await expect(page.locator("#mission-panel")).toContainText("Coverage:", { timeout: 30000 });
  await expect(page.locator("#mission-panel")).toContainText("GPS", { timeout: 30000 });
  await expect(page.locator("#mission-panel")).toContainText("button means PAUSE", { timeout: 30000 });
  await expect(page.locator("#mission-panel canvas").first()).toBeVisible();

  await page.getByRole("button", { name: "Pause", exact: true }).click();
  await expect(page.locator("#mission-panel")).toContainText("PAUSED", { timeout: 30000 });
  await page.getByRole("button", { name: "Resume", exact: true }).click();
  await expect(page.locator("#mission-panel")).not.toContainText("PAUSED", { timeout: 30000 });

  await page.getByRole("button", { name: /Stop \(land\)/ }).click();
  // "ending" while it lands, "finished" if a poll catches DONE: either way
  // the decided outcome shows (the runner clears within ms of touchdown).
  await expect(page.locator("#mission-panel")).toContainText("Stopped by operator", {
    timeout: 60000,
  });
  if ((await page.locator("#mission-plan").count()) === 0) {
    await page.getByRole("button", { name: "New mission" }).click();
  }
  await expect(page.locator("#mission-plan")).toBeVisible();

  expect(errors).toEqual([]);
});
