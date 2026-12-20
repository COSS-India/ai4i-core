/**
 * UI end-to-end: register an MCP tool server, publish tools, create and publish an
 * agent, run it in the Playground, and see the run in history — all through the UI
 * against the local stack (auth, platform-core, inference, tool-gateway, agent-runtime,
 * the test MCP server from ../mcp_server.py and a local tool-capable model).
 *
 * Needs ../.local-test.env (E2E_UI_EMAIL, E2E_UI_PASSWORD) and MODEL_LABEL (text of the
 * model option in the agent form, default "qwen2.5").
 */
import { expect, Page, test } from "@playwright/test";
import fs from "fs";
import path from "path";

const env = Object.fromEntries(
  fs
    .readFileSync(path.join(__dirname, "..", ".local-test.env"), "utf8")
    .split("\n")
    .filter((l) => l.includes("=") && !l.startsWith("#"))
    .map((l) => [l.slice(0, l.indexOf("=")), l.slice(l.indexOf("=") + 1)]),
);
const MCP_URL = process.env.MCP_URL || "http://localhost:8098/mcp";
const MODEL_LABEL = process.env.MODEL_LABEL || "qwen2.5";
const SUFFIX = Date.now().toString(36);
const SERVER = `in.e2e.ui${SUFFIX}`;
const AGENT = `ui-agent-${SUFFIX}`;

async function signIn(page: Page) {
  await page.goto("/auth");
  await page.locator("input[name=email]").first().fill(env.E2E_UI_EMAIL);
  await page.locator("input[name=password]").first().fill(env.E2E_UI_PASSWORD);
  await page.getByRole("button", { name: "Sign In", exact: true }).last().click();
  await page.waitForURL((u) => !u.pathname.startsWith("/auth"));
}

const dialog = (page: Page) => page.getByRole("dialog").last();

test.describe.serial("agentic framework UI", () => {
  let page: Page;

  test.beforeAll(async ({ browser }) => {
    page = await browser.newPage();
    await signIn(page);
  });

  test("sidebar Harness section shows Agents, Tools and Skills", async () => {
    const agents = page.getByRole("button", { name: "Agents", exact: true }).first();
    // Harness mode (off by default) swaps the sidebar to the Harness section.
    const harnessSwitch = page.getByRole("switch", { name: /Harness/ }).first();
    if ((await harnessSwitch.getAttribute("aria-checked")) !== "true") await harnessSwitch.click();
    await expect(agents).toBeVisible();
    await expect(page.getByRole("button", { name: "Tools", exact: true }).first()).toBeVisible();
    await expect(page.getByRole("button", { name: "Skills", exact: true }).first()).toBeVisible();
  });

  test("register an MCP tool server with a credential", async () => {
    await page.goto("/tools");
    await page.getByRole("button", { name: "Register server" }).first().click();
    const d = dialog(page);
    await d.getByPlaceholder("e.g. in.acme.crm").fill(SERVER);
    await d.getByPlaceholder("https://tools.example.com/mcp").fill(MCP_URL);
    await d.getByText("New credential", { exact: true }).click();
    await d.getByPlaceholder("e.g. X-Api-Key").fill("X-Api-Key");
    await d.locator("input[type=password]").fill("e2e-tool-secret");
    await d.getByRole("button", { name: "Register server" }).click();
    await expect(page.getByText(SERVER).first()).toBeVisible();
  });

  test("server detail lists the five discovered tools", async () => {
    if (!page.url().includes("/tools/")) {
      await page.goto("/tools?tab=servers");
      await page.getByText(SERVER).first().click();
    }
    await expect(page).toHaveURL(/\/tools\/[0-9a-f-]{36}/);
    for (const name of ["get_tenant_usage", "find_tenant", "translate_text", "list_tiers", "set_tenant_status"]) {
      await expect(page.getByText(name, { exact: true }).first()).toBeVisible();
    }
    await expect(page.getByText("e2e-tool-secret")).toHaveCount(0);
  });

  for (const tool of ["list_tiers", "get_tenant_usage"]) {
    test(`publish ${tool} after reviewing what the model will see`, async () => {
      await page.getByText(tool, { exact: true }).first().click();
      const drawer = dialog(page);
      await expect(drawer.getByText(/^read$/i).first()).toBeVisible();
      await drawer.getByRole("button", { name: /^Publish/ }).first().click();
      const confirm = dialog(page);
      await expect(confirm.getByText(/exactly what the model will see/i)).toBeVisible();
      await expect(confirm.getByText(tool).first()).toBeVisible();
      await confirm.getByRole("button", { name: /^Publish/ }).last().click();
      const after = dialog(page);
      await expect(after.getByText(/^published$/i).first()).toBeVisible();
      await expect(after.getByRole("button", { name: /^Deprecate/ }).first()).toBeVisible();
      await after.getByRole("button", { name: "Close" }).first().click();
      await expect(page.getByRole("dialog")).toHaveCount(0);
    });
  }

  test("create an agent bound to the published tools", async () => {
    await page.goto("/agents");
    await page.getByRole("button", { name: "Create agent" }).first().click();
    const d = dialog(page);
    await d.getByPlaceholder("e.g. usage-helper").fill(AGENT);
    const model = d.locator("select").first();
    const option = model.locator("option", { hasText: MODEL_LABEL }).first();
    await model.selectOption({ value: (await option.getAttribute("value"))! });
    await d.locator("textarea").first().fill(
      "You are an AI Switch operations assistant. Use the tools to answer questions about tiers and usage. Answer briefly.",
    );
    for (const [i, tool] of ["list_tiers", "get_tenant_usage"].entries()) {
      await d.getByRole("button", { name: "Add tool" }).click();
      const row = d.locator("select").filter({ hasText: "Select a published tool version" }).nth(i);
      const opt = row.locator(`optgroup[label="${SERVER}"] option`, { hasText: new RegExp(`^${tool} · v\\d+`) }).last();
      await row.selectOption({ value: (await opt.getAttribute("value"))! });
      await expect(row).not.toHaveValue("");
    }
    await d.getByRole("button", { name: "Create agent" }).click();
    await expect(page.getByText(AGENT).first()).toBeVisible();
  });

  test("publish agent version 1", async () => {
    if (!/\/agents\/[0-9a-f-]{36}/.test(page.url())) {
      await page.getByText(AGENT).first().click();
    }
    await expect(page).toHaveURL(/\/agents\/[0-9a-f-]{36}/);
    await page.getByRole("button", { name: /^Publish/ }).first().click();
    const confirm = page.getByRole("alertdialog").or(page.getByRole("dialog")).last();
    const confirmBtn = confirm.getByRole("button", { name: /^Publish/ });
    if (await confirmBtn.count()) await confirmBtn.last().click();
    await expect(page.getByText(/published/i).first()).toBeVisible();
  });

  test("playground: run the agent and watch the tool call", async () => {
    await page.getByRole("tab", { name: "Playground" }).click();
    const box = page.locator("textarea").last();
    await box.fill("Which tiers are available? Use the list_tiers tool.");
    await page.getByRole("button", { name: /^(Send|Run)/ }).last().click();
    await expect(page.getByText("list_tiers").last()).toBeVisible({ timeout: 120_000 });
    await expect(page.getByText(/PRO/).last()).toBeVisible({ timeout: 180_000 });
    await expect(page.getByText(/completed/i).last()).toBeVisible({ timeout: 60_000 });
    // Model calls are numbered 1, 2 — the tool step in between doesn't count.
    await expect(page.getByText(/^LLM step 2$/i).last()).toBeVisible();
    await expect(page.getByText(/^LLM step 3$/i)).toHaveCount(0);
  });

  test("runs tab shows the completed run", async () => {
    await page.getByRole("tab", { name: "Runs" }).click();
    await expect(page.getByText(/completed/i).first()).toBeVisible();
  });
});
