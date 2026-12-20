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
  const cred = await api(token, "POST", "/tool-credentials", { kind: "api_key_header", header_name: "X-Api-Key", secret: "e2e-tool-secret" });
  const r = await api(token, "POST", "/tool-servers", { name, source_type: "mcp_remote", endpoint_url: url, credential_id: cred.data.id });
  expect(r.status, JSON.stringify(r.data)).toBeLessThan(300);
  return r.data as { id: string; tools: { id: string; name: string }[] };
}

async function publishTool(token: string, server: { tools: { id: string; name: string }[] }, name: string) {
  const tool = server.tools.find((t) => t.name === name)!;
  const versions = (await api(token, "GET", `/tools/${tool.id}/versions`)).data;
  const v = (Array.isArray(versions) ? versions : versions.items)[0];
  const r = await api(token, "POST", `/tools/${tool.id}/versions/${v.version}/publish`);
  expect(r.status, JSON.stringify(r.data)).toBe(200);
  return r.data as { id: string };
}

async function createAgent(token: string, name: string, bindings: unknown[], publish = true, agentSpec = spec()) {
  const r = await api(token, "POST", "/agents", { name, model_service_id: MOCK_SERVICE_ID, spec: agentSpec, bindings });
  expect(r.status, JSON.stringify(r.data)).toBeLessThan(300);
  const agent = r.data.agent as { id: string; name: string };
  if (publish) {
    const p = await api(token, "POST", `/agents/${agent.id}/versions/1/publish`);
    expect(p.status, JSON.stringify(p.data)).toBe(200);
  }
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
    const slowRead = await publishTool(token, slow, "slow_read");
    const bind = (names: string[]) => names.map((n) => ({ tool_version_id: tv[n].id, exposed_name: n }));
    fx.server = server;
    fx.ops = await createAgent(token, `ui-ops-${S}`, bind(["find_tenant", "get_tenant_usage", "list_tiers"]));
    fx.slow = await createAgent(token, `ui-slow-${S}`, [{ tool_version_id: slowRead.id, exposed_name: "slow_read" }]);
    fx.life = await createAgent(token, `ui-life-${S}`, bind(["list_tiers"]));
    const v2 = await api(token, "POST", `/agents/${fx.life.id}/versions`, { from_version: 1 });
    expect(v2.status).toBeLessThan(300);
    expect((await api(token, "POST", `/agents/${fx.life.id}/versions/2/publish`)).status).toBe(200);
    // Two problems at once: an unpublished (draft) tool version and a limit above the platform maximum.
    const draft = server.tools.find((t) => t.name === "translate_text")!;
    const draftVersion = (await api(token, "GET", `/tools/${draft.id}/versions`)).data;
    const bad = spec();
    bad.limits.max_steps = 500;
    fx.bad = await createAgent(
      token,
      `ui-bad-${S}`,
      [{ tool_version_id: (Array.isArray(draftVersion) ? draftVersion : draftVersion.items)[0].id, exposed_name: "translate_text" }],
      false,
      bad,
    );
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
    await expect(drawer.getByText(/^published$/i).first()).toBeVisible();
    await expect(drawer.getByRole("button", { name: /^(Publish|Deprecate|Retire)/ })).toHaveCount(0);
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
    for (const name of ["Publish version 1", "Deprecate version 1", "New version from version 1", "Edit version 1"]) {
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

  test("publishing an invalid agent version lists every problem with its field", async () => {
    await page.goto(`/agents/${fx.bad.id}`);
    await page.getByRole("button", { name: "Publish version 1" }).click();
    await page.getByRole("alertdialog").or(page.getByRole("dialog")).last().getByRole("button", { name: "Publish", exact: true }).click();
    const alert = page.getByRole("alert").filter({ hasText: "Publish failed" });
    await expect(alert).toBeVisible();
    await expect(alert.getByRole("listitem")).toHaveCount(2);
    await expect(alert.getByText("bindings.translate_text")).toBeVisible();
    await expect(alert.getByText("spec.limits.max_steps")).toBeVisible();
    await page.getByRole("button", { name: "Cancel" }).last().click();
    await expect(page.getByText(/^draft$/i).first()).toBeVisible();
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
    await d.getByText("New credential", { exact: true }).click();
    await d.getByPlaceholder("e.g. X-Api-Key").fill("X-Api-Key");
    await d.locator("input[type=password]").fill("e2e-openapi-secret");
    await d.getByRole("button", { name: "Register server" }).click();
    await expect(page).toHaveURL(/\/tools\/[0-9a-f-]{36}/);
    for (const op of ["getTenantUsage", "listPlans", "addTenantNote"]) {
      await expect(page.getByText(op, { exact: true }).first()).toBeVisible();
    }
    await expect(page.getByText("OpenAPI").first()).toBeVisible();
    await page.getByText("addTenantNote", { exact: true }).first().click();
    await expect(dialog(page).getByText(/^write$/i).first()).toBeVisible();
    await page.keyboard.press("Escape");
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

  test("drift: refresh blocks the changed tool and the Playground shows TOOL_BLOCKED", async () => {
    const mutated = await (await fetch(`${MCP_BASE}/_mutate`, { method: "POST" })).json();
    expect(mutated.mutated).toBe("get_tenant_usage");
    await page.goto(`/tools/${fx.server.id}`);
    await page.getByRole("button", { name: "Refresh", exact: true }).click();
    await expect(page.getByText(/1 tool\(s\) blocked/)).toBeVisible();
    await expect(page.getByText("Blocked: definition changed upstream").first()).toBeVisible();
    await page.waitForTimeout(31_000); // gateway binding cache TTL
    await page.goto(`/agents/${fx.ops.id}`);
    await playgroundSend(page, "usage of Key Rotation Test Institute");
    await expect(page.getByText("Completed", { exact: true }).last()).toBeVisible({ timeout: 60_000 });
    const row = page.getByRole("listitem").filter({ has: page.getByText("get_tenant_usage", { exact: true }) }).last();
    await expect(row.getByText("TOOL_BLOCKED")).toBeVisible();
    await expect(row.getByText("error", { exact: true })).toBeVisible();
  });

  test("ADMIN edits a model's tool-calling settings on Model Management", async ({ browser }) => {
    const admin = await browser.newPage();
    await signIn(admin, env.E2E_UI_ADMIN_EMAIL, env.E2E_UI_ADMIN_PASSWORD);
    const adminToken = await login(env.E2E_UI_ADMIN_EMAIL, env.E2E_UI_ADMIN_PASSWORD);
    const getModel = async () => (await api(adminToken, "GET", `/models/list/${MOCK_MODEL_ID}`)).data;
    const model = await getModel();
    expect([model.name, model.supportsTools]).toEqual([MOCK_MODEL_NAME, true]);
    const parser = model.toolCallParser ?? "";

    await admin.goto("/model-management");
    await admin.getByText(MOCK_MODEL_NAME, { exact: true }).first().click();
    await expect(admin.getByText("Tool calling", { exact: true })).toBeVisible();
    await expect(admin.getByLabel("Supports tool calling")).toBeChecked();
    const field = admin.getByPlaceholder("e.g. hermes");
    await field.fill(`e2e-${S}`);
    await admin.getByRole("button", { name: "Save tool calling" }).click();
    await expect(admin.getByText("Tool calling settings saved.")).toBeVisible();
    const saved = await getModel();
    expect([saved.toolCallParser, saved.supportsTools]).toEqual([`e2e-${S}`, true]);

    await field.fill(parser);
    await admin.getByRole("button", { name: "Save tool calling" }).click();
    await expect(admin.getByText("Tool calling settings saved.").first()).toBeVisible();
    await expect.poll(async () => (await getModel()).toolCallParser ?? "").toBe(parser);
    await admin.close();
  });

  test("tenant admin has no tool-calling settings on Model Management", async () => {
    await page.goto("/model-management");
    await page.getByText(MOCK_MODEL_NAME, { exact: true }).first().click();
    await expect(page.getByRole("button", { name: "Save tool calling" })).toHaveCount(0);
  });
});
