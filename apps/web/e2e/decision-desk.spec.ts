import { expect, test } from "@playwright/test";
import { expectNoHorizontalOverflow } from "./test-helpers";

const processId = process.env.PROCINTEL_TEST_DECISION_PROCESS;

test("record a scenario and check the lot's submission readiness", async ({ page, request }) => {
  test.skip(!processId, "Requires a disposable decision workspace with a company profile");
  const created = await request.post("/api/v1/bids/" + processId);
  expect(created.ok()).toBeTruthy();
  await page.goto("/processes/" + processId);
  await page.getByRole("button", { name: "Προσφορά", exact: true }).click();
  const panel = page
    .locator("section")
    .filter({ has: page.getByRole("heading", { name: /Απόφαση ανά τμήμα/ }) })
    .last();
  await expect(panel.getByText("Τεχνική βαθμολογία", { exact: false })).toBeVisible();
  await panel.getByLabel("Τμήμα προσφοράς").fill("pilot-" + Date.now());
  await panel.getByRole("button", { name: "Άνοιγμα τμήματος" }).click();
  await expect(panel.locator("legend").filter({ hasText: /Τμήμα pilot-/ })).toBeVisible();
  const scenario = panel.locator("details").filter({ hasText: "Σενάριο τιμής και περιθωρίου" }).first();
  await scenario.locator("summary").click();
  for (const [name, value] of Object.entries({
    budget_net: "100",
    offer_net: "90",
    delivery_cost: "65",
    partner_cost: "5",
    prep_cost: "4",
    assumed_win_pct: "30",
    source: "Fixture",
  })) {
    await scenario.locator('input[name="' + name + '"]').fill(value);
  }
  await scenario.getByRole("button", { name: /^Αποθήκευση στο/ }).click();
  await expect(panel.getByText(/κέρδος εκτέλεσης 20/)).toBeVisible();
  await panel.getByRole("button", { name: "Υπολογισμός απόφασης τμήματος" }).click();
  await expect(panel.getByText(/Δεν έχουν ελεγχθεί οι όροι/).first()).toBeVisible();
  await panel
    .getByText(/Επιλεξιμότητα · Προς έλεγχο/)
    .first()
    .click();
  await expect(panel.getByText(/Τεχνική επίδοση ·/)).toBeVisible();
  await expect(panel.getByText(/Επιβεβαιώστε τον τρόπο βαθμολόγησης/).first()).toBeVisible();
  const choice = panel.locator("details").filter({ hasText: "Απόφαση ομάδας ή αποχή" }).first();
  await choice.locator("summary").click();
  await choice.locator("select[name=choice]").selectOption("ABSTAIN");
  await choice.locator("input[name=rationale]").fill("No invitation");
  await choice.locator("input[name=source]").fill("Minutes");
  await choice.getByRole("button", { name: /^Αποθήκευση στο/ }).click();
  await expect(panel.getByText(/Ιστορικό \(2\)/)).toBeVisible();
  await panel.getByText("Τελικός έλεγχος φακέλου").click();
  await panel.getByRole("button", { name: "Ανανέωση ελέγχου" }).click();
  await expect(panel.getByText("Απαιτείται απόφαση συμμετοχής.")).toBeVisible();
  const role = await request.post("/api/v1/decisions/" + processId, {
    data: {
      kind: "LINK",
      subject_id: "person:fixture",
      subject: "Review fixture",
      relation: "EVALUATES",
      source: "Test minute",
      start: "2025-01-01",
      state: "DOCUMENTED",
    },
  });
  expect(role.ok()).toBeTruthy();
  await panel
    .locator("summary")
    .filter({ hasText: /Δίκτυο φορέα/ })
    .click();
  await panel.getByRole("button", { name: "Εμφάνιση δικτύου" }).click();
  await panel.getByRole("button", { name: /Αξιολόγηση προσφορών.*Review fixture/ }).click();
  await expect(panel.getByRole("navigation", { name: "Διαδρομή δικτύου" })).toContainText("Review fixture");
  await panel.getByRole("button", { name: "Πηγές κόμβου" }).click();
  await expect(panel.getByText(/Test minute/).first()).toBeVisible();
  await expectNoHorizontalOverflow(page);
});
