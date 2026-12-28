import { expect, test, type Page } from "@playwright/test";
import { expectNoHorizontalOverflow } from "./test-helpers";

// Requires scripts/seed_ux_test.py on a disposable database.
test.skip(process.env.PROCINTEL_UX_FIXTURE !== "1", "Requires the isolated UX dataset");
const prefix = "00000000-0000-0000-0000-000000000";
const tender = prefix + "301";
const base = "/processes/" + tender;
const decision = "/api/v1/decisions/" + tender;
const workspace = "/api/v1/bids/" + tender;
const button = (page: Page, name: string) => page.getByRole("button", { name, exact: true });

async function open(page: Page, lot = "1") {
  const bid = await page.request.post(workspace);
  expect([200, 201]).toContain(bid.status());
  await page.goto(base + "?tab=bid&lot=" + lot);
  await expect(page.locator(".bid-workspace legend").first()).toContainText("Τμήμα " + lot);
}
async function expand(page: Page, id: string) {
  const el = page.locator("#" + id);
  if (!(await el.evaluate((d: HTMLDetailsElement) => d.open))) await el.locator(":scope > summary").click();
  return el;
}

test("VAT basis, compact queue, quantity, direct lot action and sorted amounts", async ({ page }) => {
  await page.goto("/");
  const table = page.locator(".opportunity-table");
  const row = table.locator("tr").filter({ hasText: "εγκατάσταση σε σχολικές" });
  await expect(row).toContainText(/100\.000,00[\s\S]*χωρίς ΦΠΑ/);
  await expect(table.locator("tr").filter({ hasText: "παρελκομένων" })).toContainText(/127\.100,00[\s\S]*με ΦΠΑ/);
  await expect(table.locator("tr").filter({ hasText: "οθονών" }).locator(".is-number")).toHaveText("—");
  // Recording a decision invalidates a stored verdict. Compare the full set
  // so this test always checks the same budgets in either project order.
  const compact = page.locator(".compact-verdict select");
  if (await compact.isVisible()) await compact.selectOption("ALL");
  else await page.locator(".verdict-filters button").filter({ hasText: "Όλοι" }).click();
  await page.locator(".opportunity-sort select").selectOption("amount");
  await expect(table.locator("tbody tr .is-number")).toHaveText([
    /107\.500/,
    /106\.250/,
    /105\.000/,
    /103\.750/,
    /100\.000/,
    /127\.100/,
    /—/,
  ]);
  await row.getByRole("link").click();
  await expect(page.locator(".metric-grid").first()).toContainText(/100\.000,00[\s\S]*χωρίς ΦΠΑ/);
  await expect(page.getByText("480 τεμ.", { exact: true }).first()).toBeVisible();
  await button(page, "Επιλογή τμήματος").click();
  await expect(page).toHaveURL(/tab=bid/);
  await page.goto("/processes/" + prefix + "303");
  await expect(page.locator(".metric-grid").first()).toContainText(/127\.100,00[\s\S]*με ΦΠΑ/);
  await page.goto("/processes/" + prefix + "302");
  await expect(page.locator(".metric-grid").first()).toContainText(/Εκτίμηση\s*—/);
});

test("lot scope, preserved drafts, failures, refresh, history and saved payload", async ({ page }) => {
  await open(page, "2");
  const select = page.locator("select[name=lot]");
  const price = page.locator("#form-SCENARIO input[name=offer_net]");
  await button(page, "2. Κοστολόγηση").click();
  await expect(price).toBeVisible();
  await price.fill("9800");
  await select.selectOption("1");
  await expect(page.locator(".bid-workspace legend").first()).toContainText("Τμήμα 1");
  await expand(page, "form-SCENARIO");
  await expect(price).toHaveValue("");
  await price.fill("15000");
  const access = await expand(page, "form-ACCESS");
  await access.locator("select[name=check]").selectOption("INVITATION");
  await access.locator("select[name=status]").selectOption("UNKNOWN");
  await access.locator("input[name=source]").fill("Test minute");
  const save = access.getByRole("button", { name: "Αποθήκευση στο τμήμα 1" });
  await page.route(
    "**" + decision,
    (route) => route.fulfill({ status: 409, json: { detail: "Δοκιμή σύγκρουσης" } }),
    { times: 1 },
  );
  await save.click();
  await expect(page.locator(".bid-workspace [role=alert]").first()).toBeVisible();
  await expect(price).toHaveValue("15000");
  await expect(access.locator("[name=source]")).toHaveValue("Test minute");
  const result = page.waitForResponse((r) => r.request().method() === "POST" && r.url().endsWith(decision));
  await save.click();
  const response = await result;
  expect(response.status()).toBe(201);
  expect(response.request().postDataJSON()).toMatchObject({ kind: "ACCESS", lot: "1" });
  await expect(page.getByText(/Αποθηκεύτηκε · Τμήμα 1/)).toBeVisible();
  await expect(price).toBeVisible();
  await expect(price).toHaveValue("15000");
  await button(page, "Ανανέωση στοιχείων").click();
  await expect(price).toBeEnabled();
  await expect(price).toHaveValue("15000");
  await page.goBack();
  await expect(select).toHaveValue("2");
  await expand(page, "form-SCENARIO");
  await expect(price).toHaveValue("9800");
  await page.goForward();
  await expect(select).toHaveValue("1");
  await expand(page, "form-SCENARIO");
  await expect(price).toHaveValue("15000");
  page.once("dialog", (dialog) => dialog.accept());
  await page.reload();
  await expect(select).toHaveValue("1");
  await expect(page.locator(".detail-tabs .is-active")).toHaveText("Προσφορά");
  await button(page, "4. Φάκελος").click();
  await button(page, "Ανανέωση ελέγχου").click();
  await button(page, "Υπογραφές και εξουσιοδοτήσεις").click();
  await expect(page.locator("#preflight select[name=check]")).toHaveValue("SIGNATURES");
  await button(page, "Λείπει τελικό σενάριο τιμής.").click();
  await expect(price).toBeVisible();
});

test("readable and keyboard-accessible tender decision with one write per action", async ({ page }) => {
  await open(page);
  const buttons = page.locator(".bid-decision button");
  await expect(buttons).toHaveCount(4);
  for (const width of [360, 390, 412]) {
    await page.setViewportSize({ width, height: 839 });
    for (const scale of [1, 2]) {
      await page.evaluate((f) => (document.documentElement.style.fontSize = 16 * f + "px"), scale);
      const collisions = await buttons.evaluateAll((nodes) =>
        nodes
          .filter((el) => {
            const r = document.createRange();
            r.selectNodeContents(el);
            const box = el.getBoundingClientRect(),
              text = r.getBoundingClientRect();
            return text.left < box.left - 1 || text.right > box.right + 1 || text.bottom > box.bottom + 1;
          })
          .map((n) => n.textContent),
      );
      expect(collisions).toEqual([]);
      if (scale === 1) await expectNoHorizontalOverflow(page);
    }
  }
  await page.evaluate(() => (document.documentElement.style.fontSize = ""));
  const writes: string[] = [];
  page.on("request", (r) => {
    if (r.method() === "PATCH" && r.url().endsWith(workspace)) writes.push(r.postDataJSON().decision);
  });
  const first = await page.locator(".bid-decision [aria-pressed=true]").innerText();
  const next = button(page, first === "Συμμετοχή" ? "Υπό όρους" : "Συμμετοχή");
  await next.focus();
  await expect(next).toBeFocused();
  await next.press("Enter");
  await expect(next).toHaveAttribute("aria-pressed", "true");
  const back = button(page, first);
  await back.click();
  await expect(back).toHaveAttribute("aria-pressed", "true");
  expect(writes).toHaveLength(2);
});

test("research by name and tax ID, sourced public roles and buyer navigation", async ({ page }) => {
  await open(page);
  const name = "Ελεγκτής " + Date.now();
  const link = await expand(page, "form-LINK");
  await link.getByLabel("Είδος προσώπου").selectOption("new");
  await link.getByPlaceholder("Ονοματεπώνυμο").fill(name);
  await button(page, "Χρήση νέου προσώπου").click();
  await link.getByPlaceholder("Επωνυμία ή ΑΦΜ").fill("111223344");
  await expect(link.getByRole("button", { name: /Δοκιμή Δικτύου/ })).toBeVisible();
  await link.getByPlaceholder("Επωνυμία ή ΑΦΜ").clear();
  await link.locator("[name=relation]").selectOption("PUBLIC_OFFICE");
  await link.locator("[name=act]").selectOption({ index: 1 });
  await link.locator("[name=start]").fill("2025-01-01");
  await link.locator("[name=state]").selectOption("CANDIDATE");
  await link.locator("[name=source]").fill("Minutes UX");
  await link.getByRole("button", { name: "Αποθήκευση στο τμήμα 1" }).click();
  await expect(page.getByText(/Αποθηκεύτηκε · Τμήμα 1/)).toBeVisible();
  await link.getByLabel("Είδος προσώπου").selectOption("person");
  await link.getByPlaceholder("Ονοματεπώνυμο").fill(name);
  await expect(link.getByRole("button", { name: name + " · Minutes UX" })).toBeVisible();
  const event = await expand(page, "form-EVENT");
  await event.locator("[name=category]").selectOption("APPOINTMENT");
  await event.locator("[name=title]").fill("Διορισμός " + name);
  await event.locator("[name=occurred]").fill("2025-02-01");
  await event.locator("[name=days]").fill("90");
  await event.getByPlaceholder("Επωνυμία ή ΑΦΜ").fill("Δοκιμή Δικτύου");
  await event.getByRole("button", { name: /Δοκιμή Δικτύου/ }).click();
  await event.locator("[name=source]").fill("Announcement UX");
  await event.getByRole("button", { name: "Αποθήκευση στο τμήμα 1" }).click();
  await expect(event.getByRole("status").filter({ hasText: "Αποθηκεύτηκε" })).toBeVisible();
  await button(page, "Δίκτυο φορέα").click();
  const graph = page.locator(".detail-tab-panel:visible");
  await graph.getByRole("combobox", { name: "Σχέσεις", exact: true }).selectOption("candidate");
  await graph.locator("summary").filter({ hasText: "Δημόσια γεγονότα" }).click();
  await expect(graph.getByText("Διορισμός " + name, { exact: false })).toBeVisible();
  await graph.getByRole("searchbox").fill(name);
  await expect(graph.getByRole("region", { name: "Σχέσεις κατά ημερομηνία" })).toContainText("Minutes UX");
  await expect(graph.getByRole("region", { name: "Σχέσεις κατά ημερομηνία" })).toContainText("Ανεπιβεβαίωτη");
  await graph.getByRole("combobox", { name: "Σχέσεις", exact: true }).selectOption("verified");
  await expect(graph.getByRole("region", { name: "Σχέσεις κατά ημερομηνία" })).not.toContainText(name);
  await graph.getByRole("combobox", { name: "Σχέσεις", exact: true }).selectOption("roles");
  await graph.getByRole("button", { name, exact: true }).click();
  await expect(graph.getByRole("navigation", { name: "Διαδρομή δικτύου" })).toContainText(name);
  await graph.locator("input[name=at]").fill("2024-01-01");
  await button(page, "Εμφάνιση δικτύου").click();
  await expect(graph.getByText(/2024-01-01 ·/).first()).toBeVisible();
  await expect(graph.getByText(name)).toHaveCount(0);
  await page.goto("/buyers/" + prefix + "209");
  await page.locator("summary").filter({ hasText: "Δίκτυο φορέα" }).click();
  await expect(page.getByText(/σε όλα τα αντικείμενα/)).toBeVisible();
  await expectNoHorizontalOverflow(page);
});

test("manual lot cannot write while another scope is pending", async ({ page }) => {
  const id = prefix + "305";
  const created = await page.request.post("/api/v1/bids/" + id);
  expect([200, 201]).toContain(created.status());
  await page.goto("/processes/" + id + "?tab=bid");
  await expect(page.locator(".bid-workspace legend").first()).toContainText("Ενιαία προσφορά");
  const scenario = await expand(page, "form-SCENARIO");
  await expect(scenario.locator("input[name=budget_net]")).toHaveValue(/105000(\.0+)?/);
  const scope = page.locator("input[name=lot]");
  await scope.fill("test");
  await expect(scenario.getByRole("button", { name: /Αποθήκευση/ })).toBeDisabled();
  await expect(page.getByText(/Ανοίξτε το νέο τμήμα/)).toBeVisible();
  await scope.fill("ALL");
  await expect(scenario.getByRole("button", { name: /Αποθήκευση/ })).toBeEnabled();
});

test("Athens time stays consistent in a browser set to UTC", async ({ page }) => {
  await open(page);
  const response = await page.request.get(decision + "?lot=1");
  const value = new Date((await response.json()).official.deadline);
  const local = value.toLocaleString("sv-SE", { timeZone: "Europe/Athens" }).slice(0, 16).replace(" ", "T");
  await expect(page.locator("#bid-command input[type=datetime-local]")).toHaveValue(local);
  await expect(page.locator(".bid-workspace legend").first()).toContainText(local.slice(-5));
  await button(page, "Σύνοψη").click();
  await expect(page.getByText(local.slice(-5) + " ώρα Ελλάδας", { exact: false }).first()).toBeVisible();
});
