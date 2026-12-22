/**
 * UI end-to-end for sharing between institutions (discovery.md): institution A
 * shares a tool server and an agent from the server and agent pages; institution B
 * finds the server's published tools and the agent, opens them read-only and runs
 * the agent; A makes the server private again after the warning, and B no longer
 * finds its tools.
 *
 * A is the e2e tenant admin (E2E_UI_EMAIL/PASSWORD), B the demo tenant admin
 * (DEMO_UI_EMAIL/PASSWORD), both from ../.local-test.env. A's tool server is the
 * test MCP server's /open/mcp endpoint, which takes no API key. The adopter admin
 * (E2E_UI_ADMIN_EMAIL/PASSWORD) then looks at B's private agents read-only. Runs on
 * the scripted mock model (../mock_llm.py).
 * Env: EDGE_URL, AUTH_URL, MCP_URL, MOCK_SERVICE_ID, as the other UI suites.
 */
import { expect, Page, test } from "@playwright/test";
import fs from "fs";
import path from "path";
import { approveAgentVersion, publishTool } from "./registryApi";

const env = Object.fromEntries(
  fs
    .readFileSync(path.join(__dirname, "..", ".local-test.env"), "utf8")
    .split("\n")
    .filter((l) => l.includes("=") && !l.startsWith("#"))
    .map((l) => [l.slice(0, l.indexOf("=")), l.slice(l.indexOf("=") + 1)]),
);
const EDGE = (process.env.EDGE_URL || "http://localhost:8088") + "/api/v1";
const AUTH = (process.env.AUTH_URL || "http://localhost:8081") + "/api/v1";
const MCP_URL = process.env.MCP_URL || "http://localhost:8098/mcp";
const OPEN_MCP_URL = MCP_URL.replace(/\/mcp$/, "/open/mcp");
const MOCK_SERVICE_ID = process.env.MOCK_SERVICE_ID || "84b69a06fd1cc63ed2074ddccb380a0a";
const S = Date.now().toString(36);
const SERVER = `in.e2e.uishare${S}`;
const AGENT = `ui-shared-${S}`;
/** B's institution (the demo tenant) as the tenant directory names it. */
const B_INSTITUTION = process.env.B_INSTITUTION || "AI Switch Customer Success";

async function login(email: string, password: string): Promise<string> {
  const r = await fetch(`${AUTH}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
  });
  expect(r.status, await r.clone().text()).toBe(200);
  return (await r.json()).access_token;
}

async function api(token: string, method: string, p: string, body?: unknown) {
  const r = await fetch(`${EDGE}${p}`, {
    method,
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await r.text();
  const json = text ? JSON.parse(text) : null;
  return { status: r.status, data: json && typeof json === "object" && "data" in json ? json.data : json };
}

async function signIn(page: Page, email: string, password: string) {
  await page.goto("/auth");
  await page.locator("input[name=email]").first().fill(email);
  await page.locator("input[name=password]").first().fill(password);
  await page.getByRole("button", { name: "Sign In", exact: true }).last().click();
  await page.waitForURL((u) => !u.pathname.startsWith("/auth"));
}

const dialog = (page: Page) => page.getByRole("dialog").or(page.getByRole("alertdialog")).last();

/** The catalog row of one tool of this run's server. */
const toolRow = (page: Page, tool: string) =>
  page.getByRole("row").filter({ hasText: SERVER }).filter({ hasText: tool });

async function showOnly(page: Page, owner: "all" | "mine" | "shared" | "every") {
  await page.getByRole("combobox", { name: "Show" }).selectOption(owner);
}

test.describe.serial("agentic framework UI: sharing between institutions", () => {
  let a: Page;
  let b: Page;
  const fx: Record<string, any> = {};

  test.beforeAll(async ({ browser }) => {
    const token = await login(env.E2E_UI_EMAIL, env.E2E_UI_PASSWORD);
    const server = await api(token, "POST", "/tool-servers", {
      name: SERVER,
      source_type: "mcp_remote",
      endpoint_url: OPEN_MCP_URL,
      visibility: "private",
    });
    expect(server.status, JSON.stringify(server.data)).toBeLessThan(300);
    fx.server = server.data;
    const tv: Record<string, string> = {};
    for (const name of ["list_tiers", "find_tenant"]) {
      const tool = server.data.tools.find((t: { name: string }) => t.name === name);
      tv[name] = (await publishTool(api, token, tool.id)).id;
    }
    const agent = await api(token, "POST", "/agents", {
      name: AGENT,
      visibility: "private",
      model_service_id: MOCK_SERVICE_ID,
      spec: {
        instructions: "You are a shared test agent.",
        graph: "react",
        llm: { temperature: 0, max_tokens: 256, parallel_tool_calls: false },
        limits: { max_steps: 6, max_tool_calls: 6, max_input_tokens: 100000, max_output_tokens: 10000,
                  max_wall_clock_s: 300, max_same_call_repeats: 1 },
      },
      bindings: [{ tool_id: tv.find_tenant, exposed_name: "find_tenant" }],
    });
    expect(agent.status, JSON.stringify(agent.data)).toBeLessThan(300);
    fx.agent = agent.data.agent;
    await approveAgentVersion(api, token, fx.agent.id);

    a = await browser.newPage();
    b = await browser.newPage();
    await signIn(a, env.E2E_UI_EMAIL, env.E2E_UI_PASSWORD);
    await signIn(b, env.DEMO_UI_EMAIL, env.DEMO_UI_PASSWORD);
  });

  test.afterAll(async () => {
    await a?.close();
    await b?.close();
  });

  test("B does not find the tools of A's private server", async () => {
    await b.goto("/tools");
    await showOnly(b, "shared");
    await b.getByPlaceholder(/^Search by name/).fill(SERVER);
    // The table loaded and nothing matched; not just "nothing rendered yet".
    await expect(b.getByText("No tools match your search.")).toBeVisible();
    await expect(toolRow(b, "list_tiers")).toHaveCount(0);
  });

  test("A shares its server from the server page", async () => {
    await a.goto(`/tools/${fx.server.id}`);
    await a.getByText("Private", { exact: true }).click();
    await expect(a.getByText("Shared", { exact: true }).first()).toBeVisible();
    await a.goto("/tools");
    await a.getByPlaceholder(/^Search by name/).fill(SERVER);
    const row = toolRow(a, "list_tiers");
    await expect(row).toContainText(OPEN_MCP_URL);
    await expect(row).toContainText("Mine");
    await expect(row).toContainText("Shared");
  });

  test("B lists A's published tools with their type and endpoint, read-only", async () => {
    await b.goto("/tools");
    await showOnly(b, "shared");
    await b.getByPlaceholder(/^Search by name/).fill(SERVER);
    const row = toolRow(b, "list_tiers");
    await expect(row).toContainText("MCP");
    await expect(row).toContainText(OPEN_MCP_URL);
    // A's draft tools stay A's.
    await expect(toolRow(b, "translate_text")).toHaveCount(0);
    await row.click();
    const drawer = dialog(b);
    await expect(drawer.getByText(/^Published$/).first()).toBeVisible();
    await expect(drawer.getByRole("button", { name: /^(Run test|Approve and publish|Reject|Deprecate|Retire|New version|Save output schema)/ })).toHaveCount(0);
    await b.keyboard.press("Escape");
  });

  test("A shares its agent from the agent page", async () => {
    await a.goto(`/agents/${fx.agent.id}`);
    await a.getByText("Private", { exact: true }).click();
    await expect(a.getByText("Shared", { exact: true }).first()).toBeVisible();
  });

  test("B finds A's agent under Shared with us, read-only, and runs it", async () => {
    await b.goto("/agents");
    await showOnly(b, "mine");
    await b.getByPlaceholder(/^Search/).first().fill(AGENT);
    await expect(b.getByText(AGENT)).toHaveCount(0);
    await showOnly(b, "shared");
    await expect(b.getByText(AGENT).first()).toBeVisible();
    await b.getByText(AGENT).first().click();
    await expect(b.getByText("Owned by another institution")).toBeVisible();
    for (const name of ["Suspend", "Retire", "Test and review version 1", "New version from version 1", "Edit version 1"]) {
      await expect(b.getByRole("button", { name, exact: true })).toHaveCount(0);
    }
    await b.getByRole("button", { name: "View version 1" }).click();
    await expect(dialog(b).getByText("Visible to the institution that owns this agent.")).toBeVisible();
    await b.keyboard.press("Escape");
    await b.getByRole("tab", { name: "Playground" }).click();
    await b.getByPlaceholder(/Ask the agent something/).fill("Hello");
    await b.getByRole("button", { name: "Send", exact: true }).click();
    await expect(b.getByText("Hello from the mock model.").last()).toBeVisible({ timeout: 60_000 });
    await expect(b.getByText("Completed", { exact: true }).last()).toBeVisible();
  });

  test("A makes the server private after the warning", async () => {
    await a.goto(`/tools/${fx.server.id}`);
    await a.getByText("Shared", { exact: true }).first().click();
    const warning = dialog(a);
    await expect(warning.getByText(/no longer find or use it/)).toBeVisible();
    await warning.getByRole("button", { name: "Make private", exact: true }).click();
    await expect(a.getByText("Private", { exact: true }).first()).toBeVisible();
  });

  test("the adopter admin lists B's private agents read-only, without Run or Playground", async ({ browser }) => {
    const admin = await browser.newPage();
    await signIn(admin, env.E2E_UI_ADMIN_EMAIL, env.E2E_UI_ADMIN_PASSWORD);
    await admin.goto("/agents");
    await showOnly(admin, "every");
    await admin.getByRole("combobox", { name: "Institution" }).selectOption({ label: B_INSTITUTION });
    const row = admin.getByRole("row").filter({ hasText: "platform-insights" });
    await expect(row).toContainText(B_INSTITUTION);
    await expect(row).toContainText("Private");
    await row.click();
    await expect(admin.getByText("Owned by another institution")).toBeVisible();
    await expect(admin.getByRole("tab", { name: "Playground" })).toHaveCount(0);
    for (const name of ["Suspend", "Retire", "Test and review version 1", "Edit version 1"]) {
      await expect(admin.getByRole("button", { name, exact: true })).toHaveCount(0);
    }
    await admin.close();
  });

  test("B no longer finds it", async () => {
    await b.goto("/tools");
    await showOnly(b, "shared");
    await b.getByPlaceholder(/^Search by name/).fill(SERVER);
    // The table loaded and nothing matched; not just "nothing rendered yet".
    await expect(b.getByText("No tools match your search.")).toBeVisible();
    await expect(toolRow(b, "list_tiers")).toHaveCount(0);
  });
});
