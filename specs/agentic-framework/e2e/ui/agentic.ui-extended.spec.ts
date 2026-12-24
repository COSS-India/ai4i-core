/**
 * UI end-to-end beyond the happy path: role-based read-only views, error display,
 * OpenAPI registration, agent/version lifecycle, Playground cancel, drift, and the
 * admin tool-calling switch. Runs in the local test tenant against the scripted mock
 * model (../mock_llm.py), the test MCP server (../mcp_server.py, incl. /slow/mcp) and
 * the OpenAPI server (../openapi_server.py).
 *
 * Fixtures (agents, tools) are created through the edge with the tenant admin's login;
 * every assertion is made in the browser. The drift test mutates the MCP server, so
 * restart mcp_server.py before running the suites again.
 *
 * Needs ../.local-test.env: E2E_UI_EMAIL/PASSWORD (tenant admin), E2E_UI_USER_EMAIL/PASSWORD
 * (plain USER of the same tenant), E2E_UI_ADMIN_EMAIL/PASSWORD (platform ADMIN).
 * Env: EDGE_URL (default http://localhost:8088), AUTH_URL (http://localhost:8081),
 * MOCK_SERVICE_ID, MOCK_MODEL_ID / MOCK_MODEL_NAME (the mock model service, its model's id and name).
 */
import { expect, Page, test } from "@playwright/test";
import fs from "fs";
import path from "path";
import { approveAgentVersion, publishTool as reviewAndPublish } from "./registryApi";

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
const MCP_BASE = MCP_URL.replace(/\/mcp$/, "");
const OPENAPI_URL = process.env.OPENAPI_URL || "http://localhost:8100";
const SAMPLE_PYTHON_TOOL = path.join(__dirname, "..", "..", "examples", "python-tools", "sample_tool.py");
const MOCK_SERVICE_ID = process.env.MOCK_SERVICE_ID || "84b69a06fd1cc63ed2074ddccb380a0a";
const MOCK_MODEL_ID = process.env.MOCK_MODEL_ID || "912f6a4881d29a9fb0dc5a5d9d8a25d8";
const MOCK_MODEL_NAME = process.env.MOCK_MODEL_NAME || "gemma-4-e4b-llm";
const S = Date.now().toString(36);

// ── API fixtures (tenant admin, through the edge) ──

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

const spec = (wallClock = 300) => ({
  instructions: "You are a test agent.",
  graph: "react",
  llm: { temperature: 0, max_tokens: 256, parallel_tool_calls: false },
  limits: { max_steps: 6, max_tool_calls: 6, max_input_tokens: 100000, max_output_tokens: 10000,
            max_wall_clock_s: wallClock, max_same_call_repeats: 1 },
});

async function registerServer(token: string, name: string, url: string) {
  const r = await api(token, "POST", "/tool-servers", {
    name, source_type: "mcp_remote", endpoint_url: url, visibility: "private",
    auth_header: "X-Api-Key", api_key: "e2e-tool-secret",
  });
  expect(r.status, JSON.stringify(r.data)).toBeLessThan(300);
  return r.data as { id: string; tools: { id: string; name: string }[] };
}

async function publishTool(token: string, server: { tools: { id: string; name: string }[] }, name: string, args?: Record<string, unknown>) {
  const tool = server.tools.find((t) => t.name === name)!;
  return (await reviewAndPublish(api, token, tool.id, args)) as { id: string };
}

async function createAgent(token: string, name: string, bindings: unknown[], publish = true, agentSpec = spec()) {
  const r = await api(token, "POST", "/agents", { name, model_service_id: MOCK_SERVICE_ID, spec: agentSpec, bindings, visibility: "private" });
  expect(r.status, JSON.stringify(r.data)).toBeLessThan(300);
  const agent = r.data.agent as { id: string; name: string };
  if (publish) await approveAgentVersion(api, token, agent.id);
  return agent;
}

// ── browser helpers ──

async function signIn(page: Page, email: string, password: string) {
  await page.goto("/auth");
  await page.locator("input[name=email]").first().fill(email);
  await page.locator("input[name=password]").first().fill(password);
  await page.getByRole("button", { name: "Sign In", exact: true }).last().click();
  await page.waitForURL((u) => !u.pathname.startsWith("/auth"));
}

const dialog = (page: Page) => page.getByRole("dialog").or(page.getByRole("alertdialog")).last();

async function confirm(page: Page, label: string) {
  const d = page.getByRole("alertdialog").or(page.getByRole("dialog")).last();
  await d.getByRole("button", { name: label, exact: true }).click();
  await expect(page.getByRole("alertdialog")).toHaveCount(0);
}

async function playgroundSend(page: Page, text: string) {
  await page.getByRole("tab", { name: "Playground" }).click();
  await page.getByPlaceholder(/Ask the agent something/).fill(text);
  await page.getByRole("button", { name: "Send", exact: true }).click();
}

test.describe.serial("agentic framework UI: roles, errors, lifecycle", () => {
  let token: string;
  let page: Page;
  const fx: Record<string, any> = {};

  test.beforeAll(async ({ browser }) => {
    token = await login(env.E2E_UI_EMAIL, env.E2E_UI_PASSWORD);
    const server = await registerServer(token, `in.e2e.uix${S}`, MCP_URL);
    const tv: Record<string, { id: string }> = {};
    for (const n of ["find_tenant", "get_tenant_usage", "list_tiers"]) tv[n] = await publishTool(token, server, n);
    const slow = await registerServer(token, `in.e2e.uislow${S}`, `${MCP_BASE}/slow/mcp`);
    const slowRead = await publishTool(token, slow, "slow_read", { tag: `review${S}`, seconds: 0 });
    const bind = (names: string[]) => names.map((n) => ({ tool_id: tv[n].id, exposed_name: n }));
    fx.server = server;
    fx.ops = await createAgent(token, `ui-ops-${S}`, bind(["find_tenant", "get_tenant_usage", "list_tiers"]));
    fx.slow = await createAgent(token, `ui-slow-${S}`, [{ tool_id: slowRead.id, exposed_name: "slow_read" }]);
    fx.life = await createAgent(token, `ui-life-${S}`, bind(["list_tiers"]));
    const v2 = await api(token, "POST", `/agents/${fx.life.id}/versions`, { from_version: 1 });
    expect(v2.status).toBeLessThan(300);
    await approveAgentVersion(api, token, fx.life.id, 2);
    // Two problems the publish checks find at once: two limits above the platform maximum.
    const bad = spec(9999);
    bad.limits.max_steps = 500;
    fx.bad = await createAgent(token, `ui-bad-${S}`, [], false, bad);
    // An agent bound to a tool still in review.
    const draft = server.tools.find((t) => t.name === "translate_text")!;
    fx.draftTool = await createAgent(token, `ui-draft-${S}`, [{ tool_id: draft.id, exposed_name: "translate_text" }], false);
    page = await browser.newPage();
  });

  test("USER sees Tools and Agents read-only and can use the Playground", async ({ browser }) => {
    const user = await browser.newPage();
    await signIn(user, env.E2E_UI_USER_EMAIL, env.E2E_UI_USER_PASSWORD);
    await user.goto("/tools?tab=servers");
    await user.getByPlaceholder("Search by name").fill(`in.e2e.uix${S}`);
    await expect(user.getByText(`in.e2e.uix${S}`).first()).toBeVisible();
    await expect(user.getByRole("button", { name: "Register server" })).toHaveCount(0);
    await user.getByText(`in.e2e.uix${S}`).first().click();
    await expect(user.getByText("get_tenant_usage", { exact: true }).first()).toBeVisible();
    await expect(user.getByRole("button", { name: "Refresh", exact: true })).toHaveCount(0);
    await expect(user.getByRole("button", { name: "Suspend", exact: true })).toHaveCount(0);
    await user.getByText("get_tenant_usage", { exact: true }).first().click();
    const drawer = dialog(user);
    await expect(drawer.getByText(/^Published$/).first()).toBeVisible();
    await expect(drawer.getByRole("button", { name: /^(Run test|Approve and publish|Reject|Disable tool|Save )/ })).toHaveCount(0);
    await user.keyboard.press("Escape");

    await user.goto("/agents");
    await user.getByPlaceholder(/^Search/).first().fill(fx.ops.name);
    await expect(user.getByText(fx.ops.name).first()).toBeVisible();
    await expect(user.getByRole("button", { name: "Create agent" })).toHaveCount(0);
    await user.goto(`/agents/${fx.ops.id}`);
    await expect(user.getByRole("button", { name: "Open version 1" }).or(user.getByText("v1", { exact: true })).first()).toBeVisible();
    for (const name of ["Suspend", "Retire", "Activate"]) {
      await expect(user.getByRole("button", { name, exact: true })).toHaveCount(0);
    }
    for (const name of ["Test and review version 1", "Deprecate version 1", "New version from version 1", "Edit version 1"]) {
      await expect(user.getByRole("button", { name })).toHaveCount(0);
    }
    await playgroundSend(user, "Hello");
    await expect(user.getByText("Hello from the mock model.").last()).toBeVisible({ timeout: 60_000 });
    await expect(user.getByText("Completed", { exact: true }).last()).toBeVisible();
    await user.close();
  });

  test("sign in as tenant admin", async () => {
    await signIn(page, env.E2E_UI_EMAIL, env.E2E_UI_PASSWORD);
  });

  test("registering a server at a metadata address shows EGRESS_DENIED", async () => {
    await page.goto("/tools");
    await page.getByRole("button", { name: "Register server" }).first().click();
    const d = dialog(page);
    await d.getByPlaceholder("e.g. in.acme.crm").fill(`in.e2e.uibad${S}`);
    await d.getByPlaceholder("https://tools.example.com/mcp").fill("https://169.254.169.254/mcp");
    await d.getByRole("button", { name: "Register server" }).click();
    const alert = d.getByRole("alert");
    await expect(alert.getByText("EGRESS_DENIED")).toBeVisible();
    await expect(d).toBeVisible(); // the drawer stays open with the error
    await d.getByRole("button", { name: "Cancel" }).click();
    await expect(page.getByText(`in.e2e.uibad${S}`)).toHaveCount(0);
  });

  test("a suspended server's published tools aren't offered to agents and show the server's status", async () => {
    const name = `in.e2e.uisusp${S}`;
    const suspended = await registerServer(token, name, MCP_URL);
    await publishTool(token, suspended, "list_tiers");
    const r = await api(token, "PATCH", `/tool-servers/${suspended.id}`, { status: "suspended" });
    expect(r.status, JSON.stringify(r.data)).toBeLessThan(300);

    await page.goto("/tools");
    await page.getByPlaceholder(/^Search by name/).fill(name);
    const row = page.getByRole("row").filter({ hasText: name }).filter({ hasText: "list_tiers" });
    await expect(row.getByText("Published")).toBeVisible();
    await expect(row.getByText("Server suspended")).toBeVisible();

    await page.goto("/agents");
    await page.getByRole("button", { name: "Create agent" }).first().click();
    const d = dialog(page);
    await d.getByRole("button", { name: "Add tool" }).click();
    const picker = d.locator("select").filter({ hasText: "Select a published tool" }).first();
    await expect(picker.locator(`optgroup[label="in.e2e.uix${S}"]`)).toHaveCount(1);
    await expect(picker.locator(`optgroup[label="${name}"]`)).toHaveCount(0);
    await d.getByRole("button", { name: "Close" }).first().click();
  });

  test("approving an invalid agent version lists every problem with its field", async () => {
    await page.goto(`/agents/${fx.bad.id}`);
    await page.getByRole("button", { name: "Test and review version 1" }).click();
    const drawer = dialog(page);
    await drawer.getByRole("button", { name: "Test version" }).click();
    await expect(drawer.getByText(/^Passed$/).first()).toBeVisible();
    await drawer.getByRole("button", { name: "Approve and publish" }).click();
    const alert = drawer.getByRole("alert").filter({ hasText: "Not published" });
    await expect(alert).toBeVisible();
    await expect(alert.getByRole("listitem")).toHaveCount(2);
    await expect(alert.getByText("spec.limits.max_steps")).toBeVisible();
    await expect(alert.getByText("spec.limits.max_wall_clock_s")).toBeVisible();
    await drawer.getByRole("button", { name: "Close" }).first().click();
    await expect(page.getByText(/^Draft$/).first()).toBeVisible();
  });

  test("a tool still in review fails the agent test; the reviewer rejects the version with a comment", async () => {
    await page.goto(`/agents/${fx.draftTool.id}`);
    await page.getByRole("button", { name: "Test and review version 1" }).click();
    const drawer = dialog(page);
    await drawer.getByPlaceholder('{"get_usage": {"month": "2026-12"}}').fill('{"translate_text": {"text": "hi"}}');
    await drawer.getByRole("button", { name: "Test version" }).click();
    await expect(drawer.getByText(/^Failed$/).first()).toBeVisible();
    await expect(drawer.getByText("TOOL_NOT_PUBLISHED").first()).toBeVisible();
    await expect(drawer.getByText("The tool is draft.").first()).toBeVisible();
    await expect(drawer.getByRole("button", { name: "Approve and publish" })).toBeDisabled();
    await drawer.getByPlaceholder("Required to reject; optional when approving.").fill("translate_text is not reviewed yet.");
    await drawer.getByRole("button", { name: "Reject" }).click();
    await expect(page.getByText("Version 1 failed review.").first()).toBeVisible();
    await expect(drawer.getByText("translate_text is not reviewed yet.").first()).toBeVisible();
    await drawer.getByRole("button", { name: "Close" }).first().click();
    await expect(page.getByText(/^Review failed$/).first()).toBeVisible();
    // A failed version can be edited; the edit makes it a draft again.
    await expect(page.getByRole("button", { name: "Edit version 1" })).toBeVisible();
  });

  test("register an OpenAPI server by pasting its document", async () => {
    const doc = await (await fetch(`${OPENAPI_URL}/_doc`)).text();
    await page.goto("/tools");
    await page.getByRole("button", { name: "Register server" }).first().click();
    const d = dialog(page);
    await d.getByPlaceholder("e.g. in.acme.crm").fill(`in.e2e.uihttp${S}`);
    await d.locator("select").first().selectOption("openapi");
    await d.getByPlaceholder("https://tools.example.com/mcp").fill(OPENAPI_URL);
    await d.locator("textarea").first().fill(doc);
    await d.getByText("API key in a header", { exact: true }).click();
    await d.locator("input[type=password]").fill("e2e-openapi-secret");
    await d.getByText("Private", { exact: true }).click();
    await d.getByRole("button", { name: "Register server" }).click();
    await expect(page).toHaveURL(/\/tools\/[0-9a-f-]{36}/);
    for (const op of ["getTenantUsage", "listPlans", "addTenantNote"]) {
      await expect(page.getByText(op, { exact: true }).first()).toBeVisible();
    }
    await expect(page.getByText("OpenAPI").first()).toBeVisible();
    await expect(page.getByText(/^Draft$/)).toHaveCount(3);
    await page.getByText("addTenantNote", { exact: true }).first().click();
    await expect(dialog(page).getByText(/^write$/i).first()).toBeVisible();
    await page.keyboard.press("Escape");
  });

  test("a Python script that imports a package is refused with INVALID_PYTHON_TOOL", async () => {
    await page.goto("/tools");
    await page.getByRole("button", { name: "Register server" }).first().click();
    const d = dialog(page);
    await d.getByPlaceholder("e.g. in.acme.crm").fill(`in.e2e.uipybad${S}`);
    await d.locator("select").first().selectOption("custom_python");
    await d.locator("textarea").first().fill(
      'import requests\n\n\nclass Tools:\n    def ping(self) -> str:\n        """Ping."""\n        return "ok"\n',
    );
    await d.getByRole("button", { name: "Register server" }).click();
    const alert = d.getByRole("alert");
    await expect(alert.getByText("INVALID_PYTHON_TOOL")).toBeVisible();
    await expect(alert.getByText("requests", { exact: false })).toBeVisible();
    await expect(d).toBeVisible(); // the drawer stays open with the error
    await d.getByRole("button", { name: "Cancel" }).click();
    await expect(page.getByText(`in.e2e.uipybad${S}`)).toHaveCount(0);
  });

  test("register a Python server by loading its script; the owner sees the script", async () => {
    await page.goto("/tools");
    await page.getByRole("button", { name: "Register server" }).first().click();
    const d = dialog(page);
    await d.getByPlaceholder("e.g. in.acme.crm").fill(`in.e2e.uipy${S}`);
    await d.locator("select").first().selectOption("custom_python");
    // An API URL is optional until the server has a key.
    await d.getByText("API key in a header", { exact: true }).click();
    await d.locator("input[type=password]").fill("e2e-python-secret");
    await d.getByRole("button", { name: "Register server" }).click();
    await expect(d.getByText("Paste or load the Python script.")).toBeVisible();
    await expect(d.getByText("Enter the API the key is sent to.")).toBeVisible();
    await d.getByText("None", { exact: true }).click();
    await d.locator("input[type=file]").setInputFiles(SAMPLE_PYTHON_TOOL);
    await expect(d.locator("textarea").first()).toHaveValue(/class Tools:/);
    await d.getByText("Private", { exact: true }).click();
    await d.getByRole("button", { name: "Register server" }).click();
    await expect(page).toHaveURL(/\/tools\/[0-9a-f-]{36}/);
    for (const tool of ["count_words", "days_between", "split_text"]) {
      await expect(page.getByText(tool, { exact: true }).first()).toBeVisible();
    }
    await expect(page.getByText(/^Draft$/)).toHaveCount(3);
    await expect(page.getByText("Python", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("Python script", { exact: true })).toBeVisible();
    await expect(page.getByText("def count_words(self, text: str, top: int = 5) -> dict:", { exact: false })).toBeVisible();
  });

  test("cancel a running Playground run", async () => {
    await page.goto(`/agents/${fx.slow.id}`);
    await playgroundSend(page, `slow read uicancel${S} 20`);
    await expect(page.getByText("Running slow_read")).toBeAttached({ timeout: 60_000 });
    await page.getByRole("button", { name: "Cancel", exact: true }).click();
    await expect(page.getByText("Cancelled", { exact: true }).last()).toBeVisible({ timeout: 30_000 });
    await expect(page.getByRole("button", { name: "Cancel", exact: true })).toHaveCount(0);
    const runs = await api(token, "GET", `/runs?agent_id=${fx.slow.id}`);
    expect(runs.data.items[0].status).toBe("cancelled");
  });

  test("deprecate and retire a version, suspend/activate and retire the agent", async () => {
    await page.goto(`/agents/${fx.life.id}`);
    await page.getByRole("button", { name: "Deprecate version 1" }).click();
    await confirm(page, "Deprecate");
    await expect(page.getByRole("button", { name: "Retire version 1" })).toBeVisible();
    await page.getByRole("button", { name: "Retire version 1" }).click();
    await confirm(page, "Retire");
    await expect(page.getByRole("button", { name: "Retire version 1" })).toHaveCount(0);
    const versions = (await api(token, "GET", `/agents/${fx.life.id}`)).data.versions;
    expect(versions.map((v: { version: number; status: string }) => [v.version, v.status]).sort()).toEqual([[1, "retired"], [2, "published"]]);

    await page.getByRole("button", { name: "Suspend", exact: true }).click();
    await confirm(page, "Suspend");
    await expect(page.getByRole("button", { name: "Activate", exact: true })).toBeVisible();
    await page.getByRole("tab", { name: "Playground" }).click();
    await expect(page.getByText(/This agent is suspended\. Only active agents can run\./)).toBeVisible();
    await expect(page.getByPlaceholder(/Ask the agent something/)).toHaveCount(0);
    const blocked = await api(token, "POST", "/runs", { agent_id: fx.life.id, input: { messages: [{ role: "user", content: "hi" }] } });
    expect([blocked.status, JSON.stringify(blocked.data)]).toEqual([409, expect.stringContaining("AGENT_SUSPENDED")]);

    await page.getByRole("button", { name: "Activate", exact: true }).click();
    await confirm(page, "Activate");
    await expect(page.getByRole("button", { name: "Suspend", exact: true })).toBeVisible();
    await playgroundSend(page, "Hello");
    await expect(page.getByText("Hello from the mock model.").last()).toBeVisible({ timeout: 60_000 });

    await page.getByRole("button", { name: "Retire", exact: true }).click();
    await confirm(page, "Retire");
    await expect(page.getByRole("button", { name: /^(Suspend|Activate|Retire)$/ })).toHaveCount(0);
    expect((await api(token, "GET", `/agents/${fx.life.id}`)).data.status).toBe("retired");
  });

  test("drift: refresh sends the changed tool back to review and its agent stops until it is published again", async () => {
    const mutated = await (await fetch(`${MCP_BASE}/_mutate`, { method: "POST" })).json();
    expect(mutated.mutated).toBe("get_tenant_usage");
    await page.goto(`/tools/${fx.server.id}`);
    await page.getByRole("button", { name: "Refresh", exact: true }).click();
    await expect(page.getByText("1 tool(s) changed. Test and review them.")).toBeVisible();
    await expect(page.getByText(/changed upstream: back to draft/)).toBeVisible();
    const row = page.getByRole("row").filter({ has: page.getByText("get_tenant_usage", { exact: true }) });
    await expect(row.getByText(/^Draft$/)).toBeVisible();

    await page.goto(`/agents/${fx.ops.id}`);
    await playgroundSend(page, "usage of Key Rotation Test Institute");
    await expect(page.getByText(/can't run: tool 'get_tenant_usage' is draft/).first()).toBeVisible({ timeout: 30_000 });

    // Reviewed and published again, the agent runs again.
    await page.goto(`/tools/${fx.server.id}`);
    await page.getByText("get_tenant_usage", { exact: true }).first().click();
    const drawer = dialog(page);
    await drawer.getByRole("button", { name: "Run test" }).click();
    await expect(drawer.getByText(/^Passed$/).first()).toBeVisible();
    await drawer.getByRole("button", { name: "Approve and publish" }).click();
    await expect(page.getByText("get_tenant_usage is published.").first()).toBeVisible();
    await page.waitForTimeout(31_000); // gateway binding cache TTL
    await page.goto(`/agents/${fx.ops.id}`);
    await playgroundSend(page, "usage of Key Rotation Test Institute");
    await expect(page.getByText("Completed", { exact: true }).last()).toBeVisible({ timeout: 60_000 });
  });

  test("ADMIN edits a model's tool-calling settings on Model Management", async ({ browser }) => {
    const admin = await browser.newPage();
    await signIn(admin, env.E2E_UI_ADMIN_EMAIL, env.E2E_UI_ADMIN_PASSWORD);
    const adminToken = await login(env.E2E_UI_ADMIN_EMAIL, env.E2E_UI_ADMIN_PASSWORD);
    const getModel = async () => (await api(adminToken, "GET", `/models/list/${MOCK_MODEL_ID}`)).data;
    const model = await getModel();
    expect([model.name, model.supportsTools]).toEqual([MOCK_MODEL_NAME, true]);
    expect(model).not.toHaveProperty("toolCallParser");
    const parallel = Boolean(model.supportsParallelToolCalls);

    await admin.goto("/model-management");
    await admin.getByText(MOCK_MODEL_NAME, { exact: true }).first().click();
    await expect(admin.getByText("Tool calling", { exact: true })).toBeVisible();
    await expect(admin.getByLabel("Supports tool calling")).toBeChecked();
    await expect(admin.getByPlaceholder("e.g. hermes")).toHaveCount(0);
    const toggle = admin.getByText("Supports parallel tool calls", { exact: true });
    await toggle.click();
    await admin.getByRole("button", { name: "Save tool calling" }).click();
    await expect(admin.getByText("Tool calling settings saved.")).toBeVisible();
    await expect.poll(async () => Boolean((await getModel()).supportsParallelToolCalls)).toBe(!parallel);

    await toggle.click();
    await admin.getByRole("button", { name: "Save tool calling" }).click();
    await expect(admin.getByText("Tool calling settings saved.").first()).toBeVisible();
    await expect.poll(async () => Boolean((await getModel()).supportsParallelToolCalls)).toBe(parallel);
    await admin.close();
  });

  test("upload a skill as private", async () => {
    const name = `ui-private-${S}`;
    await page.goto("/skills");
    await page.getByRole("button", { name: "Upload Skill" }).first().click();
    const d = dialog(page);
    await d.locator("input[type=file]").setInputFiles({
      name: `${name}.md`,
      mimeType: "text/markdown",
      buffer: Buffer.from(`---\nname: ${name}\ndescription: A private test skill.\n---\nAnswer briefly.\n`),
    });
    await expect(d.getByRole("radio", { name: "Shared with every institution" })).toBeChecked();
    await d.getByText("Private", { exact: true }).click();
    await d.getByRole("button", { name: "Upload Skill" }).click();
    await expect(page.getByText(`Skill "${name}" uploaded as a draft.`)).toBeVisible();
    const listed = (await api(token, "GET", "/skills?owner=mine")).data.items.find((s: { name: string }) => s.name === name);
    expect(listed?.visibility).toBe("private");
  });

  test("the owner lets other institutions use its key, and stops", async () => {
    const name = `in.e2e.uix${S}`;
    await page.goto(`/tools/${fx.server.id}`);
    const toggle = page.getByLabel(`Other institutions use my key for ${name}`);
    await expect(toggle).not.toBeChecked();
    await toggle.click({ force: true });
    await expect(page.getByText("Other institutions without their own key now use yours.").first()).toBeVisible();
    expect((await api(token, "GET", `/tool-servers/${fx.server.id}`)).data.share_key).toBe(true);
    // The switch is disabled while a change is saved: wait for it before the next one.
    await expect(toggle).toBeChecked();
    await expect(toggle).toBeEnabled();
    await toggle.click({ force: true });
    await expect(page.getByText("Other institutions now need their own key.").first()).toBeVisible();
    expect((await api(token, "GET", `/tool-servers/${fx.server.id}`)).data.share_key).toBe(false);
  });

  test("the adopter admin sets and removes a platform-wide server's default API key", async ({ browser }) => {
    const adminToken = await login(env.E2E_UI_ADMIN_EMAIL, env.E2E_UI_ADMIN_PASSWORD);
    const created = await api(adminToken, "POST", "/tool-servers", {
      name: `in.e2e.uiglobal${S}`, source_type: "mcp_remote", endpoint_url: MCP_URL, global: true,
      auth_header: "X-Api-Key", api_key: "e2e-tool-secret",
    });
    expect(created.status, JSON.stringify(created.data)).toBeLessThan(300);
    expect(created.data.credential).toEqual({ own: false, default: true, owner: false });
    const admin = await browser.newPage();
    await signIn(admin, env.E2E_UI_ADMIN_EMAIL, env.E2E_UI_ADMIN_PASSWORD);
    await admin.goto(`/tools/${created.data.id}`);
    await expect(admin.getByText("Platform default key")).toBeVisible();
    await admin.getByRole("button", { name: "Remove default", exact: true }).click();
    await dialog(admin).getByRole("button", { name: "Remove key", exact: true }).click();
    await expect(admin.getByText("No key: calls fail")).toBeVisible();
    await admin.getByRole("button", { name: "Set default key", exact: true }).click();
    await dialog(admin).locator("input[type=password]").fill("e2e-tool-secret");
    await dialog(admin).getByRole("button", { name: "Store key", exact: true }).click();
    await expect(admin.getByText("Platform default key")).toBeVisible();
    expect((await api(adminToken, "GET", `/tool-servers/${created.data.id}`)).data.credential.default).toBe(true);
    // A tenant admin has no default-key control on it.
    await page.goto(`/tools/${created.data.id}`);
    await expect(page.getByText("Platform default key")).toBeVisible();
    await expect(page.getByRole("button", { name: "Set default key" })).toHaveCount(0);
    await admin.close();
  });

  test("tenant admin has no tool-calling settings on Model Management", async () => {
    await page.goto("/model-management");
    await page.getByText(MOCK_MODEL_NAME, { exact: true }).first().click();
    await expect(page.getByRole("button", { name: "Save tool calling" })).toHaveCount(0);
  });
});
