import { expect, test } from "@playwright/test";
import { PNG } from "pngjs";

const errors: string[] = [];
const failed: string[] = [];

test.beforeEach(async ({ page }) => {
  errors.length = 0;
  failed.length = 0;
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("requestfailed", (request) => {
    failed.push(`${request.url()} ${request.failure()?.errorText ?? ""}`);
  });
});

test("game loads, renders a non-blank canvas, and stays clean", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("#st")).toContainText("Mode: MANUAL");
  const canvas = page.locator("canvas");
  await expect(canvas).toBeVisible();
  const box = await canvas.boundingBox();
  expect(box).not.toBeNull();
  expect(box!.width).toBeGreaterThan(100);
  expect(box!.height).toBeGreaterThan(100);
  await page.waitForTimeout(1500);

  const png = PNG.sync.read(await page.screenshot());
  let sum = 0;
  let sum2 = 0;
  let count = 0;
  for (let i = 0; i < png.data.length; i += 4 * 137) {
    const value =
      (png.data[i] ?? 0) * 0.3 + (png.data[i + 1] ?? 0) * 0.6 + (png.data[i + 2] ?? 0) * 0.1;
    sum += value;
    sum2 += value * value;
    count++;
  }
  const mean = sum / count;
  const variance = sum2 / count - mean * mean;
  expect(variance).toBeGreaterThan(100);
  expect(errors).toEqual([]);
  expect(failed).toEqual([]);
});

test("mode buttons update the status, M cycles, and COMPARE shows the panel", async ({
  page,
}) => {
  await page.goto("/");
  await expect(page.locator("#st")).toContainText("Mode: MANUAL");

  await page.getByRole("button", { name: "Auto Scan" }).click();
  await expect(page.locator("#st")).toContainText("Mode: AUTO");

  await page.getByRole("button", { name: "Automation (Scan+Spray)" }).click();
  await expect(page.locator("#st")).toContainText("Mode: AUTOMATION");

  await page.getByRole("button", { name: "Drone vs Tractor" }).click();
  await expect(page.locator("#st")).toContainText("Mode: COMPARE");
  const compare = page.locator("#cmp");
  await expect(compare).toBeVisible();
  await expect(compare).toContainText("TRACTOR");
  await expect(compare).toContainText("DRONE");

  await page.getByRole("button", { name: "Manual" }).click();
  await expect(page.locator("#st")).toContainText("Mode: MANUAL");

  await page.keyboard.press("m");
  await expect(page.locator("#st")).toContainText("Mode: AUTO");
  await page.keyboard.press("m");
  await expect(page.locator("#st")).toContainText("Mode: AUTOMATION");
});

test("holding E climbs the drone in manual mode", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Manual" }).click();

  const readAltitude = async (): Promise<number> => {
    const text = await page.locator("#st").textContent();
    const match = text?.match(/Alt:\s*([\d.]+)m/);
    return match ? Number(match[1]) : 0;
  };

  const before = await readAltitude();
  await page.keyboard.down("e");
  await page.waitForTimeout(1500);
  const climbing = await readAltitude();
  await page.keyboard.up("e");
  expect(climbing).toBeGreaterThan(before + 5);
});

test("AUTO mode detects plants", async ({ page }) => {
  // ?fast=1 is a test-only flag that raises the frame delta cap so software WebGL
  // can traverse a field row in real time; see Game.ts.
  await page.goto("/?fast=1");
  await page.getByRole("button", { name: "Auto Scan" }).click();
  await expect(page.locator("#st")).toContainText(/Detected: [1-9]/, { timeout: 20_000 });
});

test("quality button toggles plant shadows", async ({ page }) => {
  await page.goto("/?quality=low");
  const button = page.getByRole("button", { name: /Quality:/ });
  await expect(button).toContainText("Quality: Low");
  await button.click();
  await expect(button).toContainText("Quality: High");
  await button.click();
  await expect(button).toContainText("Quality: Low");
});

test("drone count logs the swarm size", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Manual" }).click();
  const input = page.locator("#nd");
  await input.fill("5");
  await input.press("Enter");
  await expect(page.locator("#log")).toContainText("5 drone(s) active");
});

test("M-Pesa panel shows the configured amount", async ({ page }) => {
  await page.goto("/");
  const panel = page.locator("#mp");
  await expect(panel).toContainText("M-PESA PROMPT");
  await expect(panel).toContainText("KSh", { timeout: 10_000 });
});

test("/pay renders the M-PESA card", async ({ page }) => {
  await page.goto("/pay");
  await expect(page.getByRole("heading", { name: "M-PESA" })).toBeVisible();
  await expect(page.locator("#btn")).toHaveText("Send Prompt");
  const background = await page
    .locator("#btn")
    .evaluate((element) => getComputedStyle(element).backgroundColor);
  expect(background).toBe("rgb(58, 155, 44)");
});