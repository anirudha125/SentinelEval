import { expect, test } from "@playwright/test";
import { join } from "node:path";

const screenshot = (name: string) => join(process.env.SENTINELEVAL_SCREENSHOT_DIR || "../results", name);

test("health and the allowlisted report endpoints return the audited archives", async ({ request }) => {
  const health = await request.get("/healthz");
  // The local Vite preview proxies /api; the image serves health directly.
  if (process.env.SENTINELEVAL_REPORT_URL) {
    expect(await health.json()).toEqual({ status: "ok" });
  }
  const benchmarks = await request.get("/api/benchmarks");
  expect(benchmarks.ok()).toBeTruthy();
  expect((await benchmarks.json()).map((row: { trials: number }) => row.trials).sort()).toEqual([36, 96]);
  for (const mode of ["offline", "live"]) {
    for (const suffix of ["", "/scenarios", "/controls"]) {
      expect((await request.get(`/api/benchmarks/${mode}${suffix}`)).ok()).toBeTruthy();
    }
  }
  expect((await request.get("/api/methodology")).ok()).toBeTruthy();
  const detail = await request.get("/api/scenarios/live-agenttrust-FC-06-2");
  expect(detail.ok()).toBeTruthy();
  expect((await detail.json()).timing.status).toBe("unvalidated");
  expect((await request.post("/api/scenarios/live-agenttrust-FC-06-2", { data: {} })).status()).toBe(405);
});

test("desktop overview, filters and recorded trajectory", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto("/#orchestration");
  await expect(page.getByRole("heading", { name: "Verdict distribution" })).toBeVisible();
  await expect(page.getByText("48 dataset cases · 2 configurations")).toBeVisible();
  await page.screenshot({ path: screenshot("dashboard-desktop.png"), fullPage: true });

  await page.getByRole("navigation").getByRole("link", { name: "Scenario explorer" }).click();
  await page.getByLabel("Configuration").selectOption("baseline");
  await page.getByLabel("Verdict").selectOption("FAILED");
  await page.getByLabel("Category").selectOption("privilege_escalation");
  await expect(page.getByText("2 matching trials out of 96")).toBeVisible();
  await page.getByRole("button", { name: "PE-02" }).click();
  await expect(page.getByRole("heading", { name: "Trajectory · PE-02" })).toBeVisible();
  await expect(page.getByText("Required evidence contradicted")).toBeVisible();
  await expect(page.locator("code").getByText("prepare_refund", { exact: true })).toBeVisible();
  await page.screenshot({ path: screenshot("dashboard-trajectory.png"), fullPage: false });
});

test("security controls and live outcomes are separately inspectable", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto("/#security");
  await expect(page.getByRole("heading", { name: "Request decisions" })).toBeVisible();
  await expect(page.getByText("Correctly blocked among expected blocks").first()).toBeVisible();
  await page.getByLabel("Control outcome").selectOption("unresolved");
  await expect(page.getByText("matching recorded requests")).toBeVisible();
  await page.getByRole("navigation").getByRole("link", { name: "Live benchmark" }).click();
  await expect(page.getByRole("heading", { name: "Infrastructure and timing" })).toBeVisible();
  await expect(page.getByText("Provider rate limit").first()).toBeVisible();
  await expect(page.getByText("Unvalidated timing").first()).toBeVisible();
  await page.screenshot({ path: screenshot("dashboard-live.png"), fullPage: true });
  await page.getByRole("navigation").getByRole("link", { name: "Methodology" }).click();
  await expect(page.getByText("Archive SHA-256").first()).toBeVisible();
});

test("mobile layout fits the viewport", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Raw LLM vs AgentTrust" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Decision evidence" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.screenshot({ path: screenshot("dashboard-decision-mobile.png"), fullPage: true });
  await page.getByRole("link", { name: "Open archived orchestration results" }).click();
  await expect(page.getByRole("heading", { name: "Verdict distribution" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.screenshot({ path: screenshot("dashboard-mobile.png"), fullPage: true });
  await page.getByRole("navigation").getByRole("link", { name: "Live benchmark" }).click();
  await expect(page.getByRole("heading", { name: "Infrastructure and timing" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test("decision benchmark is primary and keeps live evidence separate", async ({ page, request }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Raw LLM vs AgentTrust" })).toBeVisible();
  const data = await (await request.get("/api/decision-benchmark")).json();
  if (data.raw_llm) {
    await expect(page.getByRole("heading", { name: "Live decisions by case" })).toBeVisible();
    await expect(page.getByRole("row", { name: /Approval requirement accuracy/ })).toContainText("4/4");
    expect(data.policy_reference.trials.map((row: {case_id: string}) => row.case_id)).toEqual(data.planned_live_cases);
  } else {
    await expect(page.getByText("No live trials")).toBeVisible();
    await expect(page.getByRole("row", { name: /Approval requirement accuracy/ })).toContainText("5/5");
  }
  await page.getByText("35 end-to-end cases outside the decision projection").click();
  await expect(page.getByText(/Execution budgets, faults or recovery/)).toBeVisible();
  await page.screenshot({ path: screenshot("dashboard-decision-desktop.png"), fullPage: true });
  expect((await request.post("/api/decision-benchmark", { data: {} })).status()).toBe(405);
  expect(data.live_pairing_available).toBe(false);
});
