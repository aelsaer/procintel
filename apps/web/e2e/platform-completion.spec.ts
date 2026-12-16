import { expect, test, type Page } from "@playwright/test";

async function mockSettings(page: Page) {
  const ticket = { id: "ticket-1", subject: "Data refresh issue", description: "Please investigate", status: "OPEN", version: 1,
    assigned_agent_subject: null, escalation_reason: null, category: "PRODUCT", priority: "NORMAL", created_at: "2026-11-27T10:00:00Z" };
  const messages: { id: string; body: string; author_role: string; is_internal: boolean; created_at: string }[] = [];
  const changes: Record<string, unknown>[] = [];
  const plan = { code: "PROFESSIONAL", name: "Professional", description: "Procurement intelligence", monthly_price_cents: 9900, annual_price_cents: 99000, currency: "EUR", trial_days: 14, entitlements: { users: 10, cpv_codes: 100 } };
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname.replace(/^\/api/, "");
    let data: unknown = [];
    if (path === "/v1/workspace/me") data = { subject: "test-owner", email: "owner@example.test", role: "OWNER", tenant_id: "tenant-1", tenant_name: "Test workspace" };
    else if (path === "/v1/commercial/subscription") data = { plan, status: "ACTIVE", billing_provider: "STRIPE", cancel_at_period_end: true, current_period_end: "2026-12-31T00:00:00Z", entitlements: plan.entitlements, usage: {} };
    else if (path === "/v1/commercial/plans") data = [plan];
    else if (path === "/v1/commercial/portal") data = { url: "/settings?portal=test" };
    else if (path === "/v1/support/capabilities") data = { is_support: false, agents: [] };
    else if (path === "/v1/support/tickets") data = [ticket];
    else if (path === "/v1/support/tickets/ticket-1/messages") {
      const body = route.request().postDataJSON();
      messages.push({ id: String(messages.length + 1), body: body.body, author_role: "CUSTOMER", is_internal: false, created_at: "2026-11-27T11:00:00Z" });
      ticket.status = "IN_PROGRESS"; ticket.version += 1; data = messages.at(-1);
    } else if (path === "/v1/support/tickets/ticket-1") {
      if (route.request().method() === "PATCH") { Object.assign(ticket, route.request().postDataJSON()); ticket.version += 1; data = ticket; }
      else data = { ticket, messages };
    } else if (path === "/v1/crm/connections/HUBSPOT") { changes.push(route.request().postDataJSON()); data = { id: "connection-1", provider: "HUBSPOT", is_active: true }; }
    await route.fulfill({ json: data });
  });
  await page.goto("/settings");
  await page.getByRole("button", { name: "Πλάνο και υποστήριξη" }).click();
  return { changes };
}

test("billing portal and support conversation are usable", async ({ page }) => {
  await mockSettings(page);
  await expect(page.getByText("Η συνδρομή ακυρώνεται στη λήξη της περιόδου.")).toBeVisible();
  await page.getByRole("button", { name: "Data refresh issue · OPEN" }).click();
  await page.getByLabel("Μήνυμα", { exact: true }).fill("The data still needs refreshing");
  await page.getByRole("button", { name: "Απάντηση", exact: true }).click();
  await expect(page.getByText("The data still needs refreshing", { exact: true })).toBeVisible();
  await page.getByRole("combobox", { name: "Status", exact: true }).selectOption("RESOLVED");
  await expect(page.getByRole("heading", { name: "Data refresh issue · RESOLVED" })).toBeVisible();
  await page.getByRole("button", { name: "Διαχείριση συνδρομής & τιμολογίων" }).click();
  await expect(page).toHaveURL(/portal=test/);
});

test("CRM setup submits mappings and clears entered credentials", async ({ page }) => {
  const state = await mockSettings(page);
  await page.getByText("Configure CRM connection", { exact: true }).click();
  await page.getByLabel("Access token", { exact: true }).fill("test-private-app-token");
  await page.getByLabel("QUALIFYING → CRM stage", { exact: true }).fill("qualifiedtobuy");
  await page.getByRole("button", { name: "Αποθήκευση σύνδεσης" }).click();
  await expect.poll(() => state.changes.length).toBe(1);
  expect(state.changes[0].stage_mapping).toEqual({ QUALIFYING: "qualifiedtobuy" });
  await expect(page.getByLabel("Access token", { exact: true })).toHaveValue("");
  await expect(page.getByText(/Η σύνδεση αποθηκεύτηκε/)).toBeVisible();
});
