/* End-to-end checks against the real backend and worker in fixture mode (synthetic data, no network). */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { TOKEN } from "../playwright.config";

const GOAL = "How does Q4 quantization affect memory use and accuracy?";
const open = async (page: Page, path = "") => {
  await page.goto(`/#token=${TOKEN}`);
  await expect(page.getByText("FIXTURE MODE")).toBeVisible();
  if (path) await page.goto(`/#/${path}`);
};
const accessible = async (page: Page) => {
  const result = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
  expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).slice(0, 3).join(", ")}`)).toEqual([]);
};

test("plan review, research run, cited report, evidence and exports", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await open(page, "new");
  await page.getByLabel("Research goal or question").fill(GOAL);
  await page.getByRole("button", { name: "Start research" }).click();

  await expect(page.getByRole("heading", { name: "Review the plan before searching" })).toBeVisible();
  await page.getByLabel("Objective 1").fill("What memory effect does Q4 quantization have?");
  await page.getByRole("button", { name: "Approve plan and search" }).click();
  await expect(page.getByRole("link", { name: /Open report/ })).toBeVisible();
  await expect(page.getByText("What memory effect does Q4 quantization have?")).toBeVisible();
  await expect(page.getByRole("list", { name: "Event log" })).toContainText("plan_ready");
  await accessible(page);

  await page.getByRole("link", { name: /Open report/ }).click();
  await expect(page.getByRole("heading", { name: "Key findings" })).toBeVisible();
  await accessible(page);
  await page.getByRole("button", { name: /Open evidence for reference/ }).first().click();
  const dialog = page.getByRole("dialog", { name: "Claim and evidence" });
  await expect(dialog.locator("mark").first()).not.toBeEmpty();
  await accessible(page);
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();

  for (const format of ["md", "html", "docx", "pdf", "json", "csv", "bib", "csl"]) {
    const [download] = await Promise.all([page.waitForEvent("download"), page.getByRole("button", { name: `Export ${format}`, exact: true }).click()]);
    const bytes = readFileSync((await download.path())!);
    expect(bytes.length, format).toBeGreaterThan(50);
    const digest = createHash("sha256").update(bytes).digest("hex").slice(0, 12);
    await expect(page.getByRole("status").filter({ hasText: `Exported ${format.toUpperCase()}` })).toContainText(digest);
  }

  await page.getByText("Regenerate this section").first().click();
  await page.getByRole("button", { name: "Regenerate", exact: true }).first().click();
  await expect(page.getByRole("button", { name: "Compare with v1" })).toBeVisible();
  await page.getByRole("button", { name: "Compare with v1" }).click();
  await expect(page.getByRole("region", { name: "Changes" })).toBeVisible();
  expect(errors).toEqual([]);
});

test("evidence explorer filters claims and records a human review", async ({ page }) => {
  await open(page, "evidence");
  const picker = page.getByLabel("Investigation", { exact: true });
  await expect.poll(async () => picker.locator("option").count()).toBeGreaterThan(1);
  await picker.selectOption({ index: 1 });
  await page.getByRole("table").getByRole("button").first().click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Decision").selectOption("disputed");
  await dialog.getByLabel("Reason (required)").fill("End-to-end review check");
  await dialog.getByRole("button", { name: "Save review" }).click();
  await expect(dialog.getByText("disputed", { exact: true }).first()).toBeVisible();
  await page.keyboard.press("Escape");
  await page.getByRole("tab", { name: "sources" }).click();
  await expect(page.getByRole("region", { name: "Discovered sources" }).getByRole("button").first()).toBeVisible();
  await accessible(page);
});

test("library upload, search and watchlist", async ({ page }, info) => {
  await open(page, "library");
  const name = `E2E notes ${info.project.name}`;
  await page.getByLabel("New collection name").fill(name);
  await page.getByRole("button", { name: "Create" }).click();
  await page.getByLabel("Upload files").setInputFiles({ name: `${info.project.name}.md`, mimeType: "text/markdown",
    buffer: Buffer.from(`# Card ${info.project.name}\n\nThe ${info.project.name} fixture card drew 210 watts during decoding.\n`) });
  await expect(page.getByRole("region", { name: "Documents" }).getByRole("button", { name: `Card ${info.project.name}` })).toBeVisible();
  await page.getByRole("textbox", { name: "Search the library" }).fill("watts");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(page.getByText("lexical-only")).toBeVisible();
  await accessible(page);

  await page.goto("/#/watchlists");
  await page.getByLabel("Watchlist name").fill(`watch ${info.project.name}`);
  await page.getByLabel("Watchlist goal").fill(GOAL);
  await page.getByRole("button", { name: "Save (paused)" }).click();
  const card = page.getByRole("region", { name: `watch ${info.project.name}` });
  await card.getByRole("button", { name: "Run now" }).click();
  await card.getByRole("button", { name: "History" }).click();
  await expect(card.getByRole("link", { name: "open" })).toBeVisible();
  await accessible(page);
});

test("every screen loads accessibly without horizontal overflow", async ({ page }) => {
  await open(page);
  for (const path of ["", "new", "investigations", "evidence", "reports", "library", "watchlists", "experiments", "health", "evaluation", "settings"]) {
    await page.goto(`/#/${path}`);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(page.getByText("Loading…")).toHaveCount(0);
    await accessible(page);
    const overflow = await page.evaluate(() => { const main = document.querySelector("main")!; return main.scrollWidth - main.clientWidth; });
    expect(overflow, `horizontal overflow on /${path}`).toBeLessThanOrEqual(1);
  }
});

test("lost backend disables actions and a bad token asks again", async ({ page }) => {
  await open(page, "new");
  await page.route("**/api/v1/**", (route) => route.abort());
  await page.reload();
  await expect(page.getByRole("alert").filter({ hasText: "Cannot reach the backend" }).first()).toBeVisible();
  await expect(page.getByLabel("Research goal or question")).toBeDisabled();
  await page.unroute("**/api/v1/**");
  await page.evaluate(() => localStorage.setItem("ar_token", "wrong"));
  await page.reload();
  await expect(page.getByRole("heading", { name: "Access token needed" })).toBeVisible();
});

test("an unwanted investigation can be deleted after confirming", async ({ page }, info) => {
  await open(page, "new");
  const goal = `Disposable question for ${info.project.name} to delete`;
  await page.getByLabel("Research goal or question").fill(goal);
  await page.getByRole("button", { name: "Start research" }).click();
  await expect(page.getByRole("heading", { name: "Review the plan before searching" })).toBeVisible();
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "Delete" }).click();
  await expect(page.getByRole("heading", { name: "Investigations" })).toBeVisible();
  await expect(page.getByRole("link", { name: goal })).toHaveCount(0);
});
