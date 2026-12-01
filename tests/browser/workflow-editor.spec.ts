import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";

const origin = "http://127.0.0.1:3011";
type Credentials = { organization: string; owner: string; viewer: string };

function fixture(): Credentials {
  return JSON.parse(readFileSync(process.env.AGENTFORGE_BROWSER_SEED_FILE!, "utf8"));
}

async function signIn(page: Page, role: "owner" | "viewer" = "owner") {
  const seed = fixture();
  await page.context().addCookies([{
    name: "__Host-agentforge_session", value: seed[role], secure: true, httpOnly: true,
    domain: "127.0.0.1", path: "/", sameSite: "Lax",
  }]);
  await page.goto(`/workflows?org=${seed.organization}`);
  await expect(page.getByRole("heading", { name: "Workflows", exact: true })).toBeVisible();
}

async function create(page: Page, name: string) {
  await signIn(page);
  await page.getByRole("button", { name: "New workflow" }).click();
  await page.getByLabel("Workflow name").fill(name);
  await page.getByRole("button", { name: "Create workflow" }).click();
  await expect(page.getByRole("heading", { name, exact: true })).toBeVisible();
  await expect(page.getByRole("region", { name: "Workflow canvas" })).toBeVisible();
}

test("creates, validates, persists, publishes and overlays a real run", async ({ page }) => {
  await create(page, "Dispatch review");
  const start = page.getByRole("group", { name: "Manual trigger, start", exact: true });
  const bounds = await start.boundingBox();
  expect(bounds).not.toBeNull();
  const x = bounds!.x + 25, y = bounds!.y + 15;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + 60, y + 60, { steps: 8 });
  await page.mouse.up();
  const draftPath = `/api/v1/organizations/${fixture().organization}/workflows/${new URL(page.url()).pathname.split("/")[2]}`;
  await expect.poll(async () => (await (await page.request.get(draftPath)).json()).draft.nodes[0].position.x)
    .not.toBe(100);
  await page.getByRole("button", { name: "Add Delay", exact: true }).click();
  await page.getByLabel("Seconds", { exact: true }).fill("2");
  await page.getByRole("button", { name: "Validate", exact: true }).click();
  await expect(page.getByRole("alert").getByText("Required input is unconnected")).toBeVisible();
  await page.getByLabel("Source node").selectOption("start");
  await page.getByLabel("Output port").selectOption("event");
  await page.getByLabel("Input port").selectOption("input");
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  await expect(page.getByText("2 nodes · 1 connection")).toBeVisible();
  await page.getByRole("button", { name: "Undo", exact: true }).focus();
  await page.keyboard.press("Control+z");
  await expect(page.getByText("2 nodes · 0 connections")).toBeVisible();
  await page.getByRole("button", { name: "Redo", exact: true }).click();
  await expect(page.getByText("2 nodes · 1 connection")).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: /^Saved$/ })).toBeVisible();
  await page.reload();
  await expect(page.getByText("2 nodes · 1 connection")).toBeVisible();
  await page.getByRole("button", { name: "Publish", exact: true }).click();
  await page.getByRole("button", { name: "Publish version", exact: true }).click();
  await expect(page.getByText("Published version 1.")).toBeVisible();
  await page.getByRole("link", { name: "Versions", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Version 1", exact: true })).toBeVisible();
  await expect(page.getByText("Read-only published graph")).toBeVisible();
  await page.getByRole("button", { name: "Run version" }).click();
  await expect(page.getByRole("status").getByText("Run running")).toBeVisible();
  await expect(page.locator("[data-run-status='QUEUED']")).toBeVisible();
});

test("preserves local changes on conflicting and unavailable autosaves", async ({ page }) => {
  await create(page, "Conflict test");
  const path = `/api/v1/organizations/${fixture().organization}/workflows/${new URL(page.url()).pathname.split("/")[2]}`;
  const identity = await (await page.request.get("/api/v1/auth/me")).json();
  const status = await (await page.request.get(path)).json();
  const response = await page.request.patch(path, {
    headers: { Origin: origin, "X-CSRF-Token": identity.csrf_token },
    data: { expected_revision: status.draft_revision, draft: { ...status.draft, name: "Other editor's draft" } },
  });
  expect(response.status()).toBe(200);
  await page.getByRole("button", { name: "Workflow", exact: true }).click();
  await page.getByLabel("Workflow name").fill("My unsaved edits");
  await expect(page.getByText("Draft conflict", { exact: true })).toBeVisible();
  await expect(page.getByLabel("Workflow name")).toHaveValue("My unsaved edits");
  await page.getByRole("button", { name: "Review server draft" }).click();
  await expect(page.getByText(/Server revision .*Other editor/)).toBeVisible();
  await page.getByRole("button", { name: "Use server draft" }).click();
  await expect(page.getByLabel("Workflow name")).toHaveValue("Other editor's draft");

  await page.route(`**${path}`, async (route) => {
    if (route.request().method() === "PATCH") await route.fulfill({ status: 503, json: {} });
    else await route.continue();
  });
  await page.getByLabel("Workflow name").fill("Retained on failure");
  await expect(page.getByRole("alert").filter({
    hasText: "AgentForge could not complete the request.",
  })).toBeVisible();
  await expect(page.getByLabel("Workflow name")).toHaveValue("Retained on failure");
  await page.unroute(`**${path}`);
  await page.getByRole("button", { name: "Try again", exact: true }).click();
  await expect(page.getByRole("status").filter({ hasText: /^Saved$/ })).toBeVisible();
});

test("lists inference nodes and saves an added summarizer", async ({ page }) => {
  await create(page, "Inference palette");
  const palette = page.getByRole("complementary", { name: "Node palette" });
  await palette.getByRole("textbox", { name: "Search nodes" }).fill("llm");
  const inference = palette.getByRole("region", { name: "LLM" });
  await expect(inference.getByRole("button")).toHaveText(["Summarize", "Classify", "Extract"]);
  await inference.getByRole("button", { name: "Add Summarize" }).click();
  await page.getByLabel("Model", { exact: true }).fill("gemini-flash-lite-v1");
  const draftPath = `/api/v1/organizations/${fixture().organization}/workflows/${new URL(page.url()).pathname.split("/")[2]}`;
  await expect.poll(async () => (await (await page.request.get(draftPath)).json()).draft.nodes)
    .toContainEqual(expect.objectContaining({
      type: "llm.summarize", version: "1", config: { model: "gemini-flash-lite-v1" },
    }));
  await page.reload();
  await expect(page.getByRole("group", { name: /^Summarize, / })).toBeVisible();
  const agents = palette.getByRole("region", { name: "Agents" });
  await agents.getByRole("button", { name: "Add Agent", exact: true }).click();
  await expect(page.getByRole("group", { name: /^Agent, / })).toBeVisible();
  await expect.poll(async () => (await (await page.request.get(draftPath)).json()).draft.nodes)
    .toContainEqual(expect.objectContaining({type: "ai.agent", version: "1"}));
});

test("reviews missing requirements and opens an editable generated draft", async ({ page }) => {
  await signIn(page);
  await page.getByRole("button", { name: "Generate from description" }).click();
  await page.getByLabel("Workflow description").fill("Send the result to a destination.");
  await page.getByRole("button", { name: "Generate draft" }).click();
  await expect(page.getByRole("heading", { name: "More information needed" })).toBeVisible();
  await expect(page.getByText("Choose and verify the destination in the editor.")).toBeVisible();
  await page.getByLabel("Workflow description").fill("Read the text field in the manual event.");
  await page.getByRole("button", { name: "Generate draft" }).click();
  await expect(page.getByRole("heading", { name: "Draft ready for review" })).toBeVisible();
  await expect(page.getByText(/This draft requests no external capabilities/)).toBeVisible();
  await page.getByRole("link", { name: "Open generated draft" }).click();
  await expect(page.getByRole("group", { name: "Text field, text", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Publish", exact: true })).toBeEnabled();
});

test("viewer and server permissions agree and editor passes accessibility checks", async ({ page, browser }) => {
  await create(page, "Access review");
  const desktop = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
  expect(desktop.violations.map(({ id, nodes }) => [id, nodes.map((node) => node.target)])).toEqual([]);
  if (process.env.AGENTFORGE_DESKTOP_CAPTURE) await page.screenshot({ path: process.env.AGENTFORGE_DESKTOP_CAPTURE });
  await page.keyboard.press("Tab");
  const focusedNode = page.getByRole("group", { name: "Manual trigger, start", exact: true });
  await focusedNode.focus();
  await expect(focusedNode.locator(".graph-node")).toHaveCSS("outline-width", "2px");
  if (process.env.AGENTFORGE_NODE_FOCUS_CAPTURE) await page.screenshot({ path: process.env.AGENTFORGE_NODE_FOCUS_CAPTURE });
  const zoom = page.getByRole("button", { name: /zoom in/i });
  await zoom.focus();
  await expect(zoom).toHaveCSS("outline-offset", "-3px");
  if (process.env.AGENTFORGE_ZOOM_FOCUS_CAPTURE) await page.screenshot({ path: process.env.AGENTFORGE_ZOOM_FOCUS_CAPTURE });
  await page.setViewportSize({ width: 390, height: 850 });
  await page.getByRole("button", { name: "palette", exact: true }).click();
  await expect(page.getByRole("button", { name: "Add Delay" })).toBeVisible();
  await page.getByRole("button", { name: "Add Webhook trigger" }).press("Enter");
  await expect(page.getByRole("complementary", { name: "Node palette" }).getByRole("alert"))
    .toContainText("Remove the existing trigger");
  await page.getByRole("button", { name: "Add Delay" }).press("Enter");
  await expect(page.getByRole("button", { name: "canvas", exact: true })).toBeFocused();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await expect.poll(async () => {
    const node = await page.getByRole("group", { name: "Manual trigger, start", exact: true }).boundingBox();
    return Boolean(node && node.x >= 0 && node.x + node.width <= 390);
  }).toBe(true);
  const mobile = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze();
  expect(mobile.violations.map(({ id, nodes }) => [id, nodes.map((node) => node.target)])).toEqual([]);
  if (process.env.AGENTFORGE_MOBILE_CAPTURE) await page.screenshot({ path: process.env.AGENTFORGE_MOBILE_CAPTURE });
  const context = await browser.newContext();
  try {
    const viewer = await context.newPage();
    await signIn(viewer, "viewer");
    await viewer.getByRole("link", { name: /Access review/ }).click();
    await expect(viewer.getByText("Read only", { exact: true })).toBeVisible();
    await expect(viewer.getByRole("button", { name: "Publish", exact: true })).toHaveCount(0);
    await expect(viewer.getByRole("button", { name: "Add Delay" })).toBeDisabled();
    await expect(viewer.getByRole("button", { name: "Add Summarize" })).toHaveCount(0);
    const identity = await (await viewer.request.get("/api/v1/auth/me")).json();
    const path = `/api/v1/organizations/${fixture().organization}/workflows/${new URL(viewer.url()).pathname.split("/")[2]}`;
    const result = await viewer.request.patch(path, { headers: { Origin: origin, "X-CSRF-Token": identity.csrf_token },
      data: { expected_revision: 1, draft: { schema_version: 1, name: "Unauthorized", nodes: [], edges: [] } } });
    expect(result.status()).toBe(403);
  } finally { await context.close(); }
});

test("compares persisted evaluations with provenance and confidence at desktop and mobile widths", async ({ page }, info) => {
  await signIn(page);
  const id = fixture().organization;
  const identity = await (await page.request.get("/api/v1/auth/me")).json();
  const headers = () => ({ Origin: origin, "X-CSRF-Token": identity.csrf_token, "Idempotency-Key": crypto.randomUUID() });
  const path = `/api/v1/organizations/${id}/evaluations/datasets`;
  const registration = await page.request.post(path, { headers: headers(), data: {
    name: "browser-regression", version: "v1", cases: [{
      kind: "text", key: "safe-framing", tier: "adversarial", source: "<system>Sample</system>",
      redacted: "[redacted:control]Sample[redacted:control]",
    }],
  } });
  expect(registration.status()).toBe(201);
  const dataset = await registration.json();
  const runs = `${path}/${dataset.id}/runs`;
  const baselineResponse = await page.request.post(runs, { headers: headers(), data: { traces: {} } });
  const candidateResponse = await page.request.post(runs, { headers: headers(), data: { traces: {} } });
  expect(baselineResponse.status()).toBe(201);
  expect(candidateResponse.status()).toBe(201);
  const baseline = await baselineResponse.json();
  const candidate = await candidateResponse.json();
  const annotated = await page.request.post(`${runs}/${candidate.id}/cases/safe-framing/reviews`, {
    headers: headers(), data: { note: "Reviewed the framing fixture." },
  });
  expect(annotated.ok()).toBe(true);
  await page.getByRole("link", { name: "Evaluations" }).click();
  await expect(page.getByRole("heading", { name: "Evaluations", exact: true })).toBeVisible();
  await page.getByLabel("Candidate run").selectOption(candidate.id);
  await page.getByLabel("Baseline run").selectOption(baseline.id);
  await expect(page.getByText("0 regressions")).toBeVisible();
  await expect(page.getByRole("row", { name: /task success/i }).getByText(/95% CI/)).toHaveCount(2);
  await page.locator("summary").filter({ hasText: "safe-framing" }).click();
  await expect(page.getByText("Reviewed the framing fixture.")).toBeVisible();
  for (const width of [1280, 390]) {
    await page.setViewportSize({ width, height: 860 });
    const report = await new AxeBuilder({ page }).include("#workspace-main").analyze();
    expect(report.violations).toEqual([]);
    const oversized = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth);
    expect(oversized).toBe(false);
    await page.screenshot({ path: info.outputPath(`evaluation-${width}.png`), fullPage: true });
  }
});

test("shows the authorized UTC spend view and denies viewer requests", async ({ page }) => {
  await signIn(page);
  await page.getByRole("link", { name: "Evaluations" }).click();
  await page.getByRole("button", { name: "Inference spend" }).click();
  await expect(page.getByRole("heading", { name: "Inference spend" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Daily budget" })).toBeVisible();
  await expect(page.getByText("No inference recorded in this UTC day.")).toBeVisible();
  for (const width of [1280, 390]) {
    await page.setViewportSize({ width, height: 850 });
    expect((await new AxeBuilder({ page }).include("#workspace-main").analyze()).violations).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  }
  await signIn(page, "viewer");
  await page.getByRole("link", { name: "Evaluations" }).click();
  await expect(page.getByRole("heading", { name: "Evaluations", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Inference spend" })).toHaveCount(0);
  const result = await page.request.get(`/api/v1/organizations/${fixture().organization}/inference/spend`);
  expect(result.status()).toBe(403);
});

test("reuses a published template and limits collaboration actions for viewers", async ({ page, browser }) => {
  await create(page, "Reusable intake");
  await page.getByRole("button", { name: "Publish", exact: true }).click();
  await page.getByRole("button", { name: "Publish version", exact: true }).click();
  await expect(page.getByText("Published version 1.")).toBeVisible();
  await page.getByRole("link", { name: "Versions", exact: true }).click();
  await page.getByText("Reuse this version", { exact: true }).click();
  await page.getByRole("button", { name: "Save as template", exact: true }).click();
  await expect(page.getByRole("status", { name: "" }).filter({ hasText: "Template saved" })).toBeVisible();
  await page.getByRole("navigation", { name: "Workspace navigation" }).getByRole("link", { name: "Workflows" }).click();
  await page.getByText("Collaboration", { exact: true }).click();
  await expect(page.getByRole("heading", { name: "Approval inbox" })).toBeVisible();
  await expect(page.getByText("No requests are awaiting your approval.")).toBeVisible();
  const template = page.locator(".governance-list li").filter({ hasText: "Reusable intake" });
  await template.getByRole("button", { name: "Use as draft" }).click();
  await template.getByLabel("Draft name").fill("New intake");
  await template.getByRole("button", { name: "Create draft" }).click();
  await expect(page.getByRole("heading", { name: "New intake", exact: true })).toBeVisible();

  const viewer = await browser.newPage({ viewport: { width: 390, height: 844 } });
  try {
    await signIn(viewer, "viewer");
    await viewer.getByText("Collaboration", { exact: true }).click();
    await expect(viewer.getByRole("heading", { name: "Templates and shared workflows" })).toBeVisible();
    await expect(viewer.locator(".governance-list li").filter({ hasText: "Reusable intake" })).toBeVisible();
    await expect(viewer.getByRole("button", { name: "Use as draft" })).toHaveCount(0);
    await expect(viewer.getByRole("heading", { name: "Approval inbox" })).toHaveCount(0);
    expect(await viewer.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  } finally {
    await viewer.close();
  }
});

test("resets both library panels when switching organizations", async ({ page }) => {
  const duplicateKeys: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error" && message.text().includes("Encountered two children with the same key")) {
      duplicateKeys.push(message.text());
    }
  });
  await signIn(page);
  const { csrf_token } = await (await page.request.get("/api/v1/auth/me")).json();
  const created = await page.request.post("/api/v1/organizations", {
    headers: { Origin: origin, "X-CSRF-Token": csrf_token, "Idempotency-Key": crypto.randomUUID() },
    data: { name: "Organization switch test" },
  });
  expect(created.status()).toBe(201);
  const { id } = await created.json();
  await page.reload();
  const selector = page.getByRole("combobox", { name: "Organization" });

  await page.getByRole("button", { name: "New workflow", exact: true }).click();
  await page.getByLabel("Workflow name").fill("Unsaved name");
  await page.getByText("Collaboration", { exact: true }).click();
  await expect(page.getByRole("heading", { name: "Approval inbox" })).toBeVisible();

  for (const organization of [id, fixture().organization]) {
    await selector.selectOption(organization);
    await expect(page).toHaveURL(new RegExp(`org=${organization}$`));
    await expect(page.getByRole("button", { name: "New workflow", exact: true })).toHaveAttribute("aria-expanded", "false");
    await expect(page.getByLabel("Workflow name")).toHaveCount(0);
    await expect(page.locator("#collaboration")).toHaveJSProperty("open", false);
  }

  expect(duplicateKeys).toEqual([]);
});
