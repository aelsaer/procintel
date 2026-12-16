import { expect, test } from "@playwright/test";

import { expectNoHorizontalOverflow } from "./test-helpers";

const COMPANY = "00000000-0000-0000-0000-00000000c001";
const RIVAL = "00000000-0000-0000-0000-00000000c002";
const PROCESS = "00000000-0000-0000-0000-00000000d001";

function tender(outcome: string, source_url: string) {
  return {
    process_id: PROCESS, title: "Προμήθεια υγειονομικού υλικού", buyer_id: null, buyer_name: "Γ.Ν. Δοκιμής",
    awarded_on: "2026-08-11", cpv_code: "33140000-3", outcome, rejected: outcome === "WON", document_id: null, page: 4,
    quote: "2. ΒΕΡΓΑ Ε.Π.Ε. 510002", source_url,
  };
}

test("company page shows rivals, wins, losses and the decision behind them", async ({ page }) => {
  await page.route("**/api/v1/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === `/api/v1/companies/${COMPANY}`) {
      await route.fulfill({ json: { id: COMPANY, name: "ΑΚΡΟΝ Α.Ε.", vat: "099999999", legal_form: "ΑΕ",
        company_status: "Ενεργή", total_public_sector_value: 1000, contract_count: 3 } });
    } else if (path === `/api/v1/companies/${COMPANY}/contracts`) {
      await route.fulfill({ json: { company_id: COMPANY, contracts: [] } });
    } else if (path === `/api/v1/intelligence/suppliers/${COMPANY}`) {
      await route.fulfill({ json: { identity: {}, buyer_dependency: [], market_activity: [], amendments: [], kad_details: [],
        registry_history: [], consortia: [], funding_participation: [], source_history: [], active_contracts: [] } });
    } else if (path === `/api/v1/companies/${COMPANY}/web-intel`) {
      await route.fulfill({ json: { company_id: COMPANY, website: null, facts: {}, media: [], media_total: 0, filings: [], financial_years: [] } });
    } else if (path === `/api/v1/companies/${COMPANY}/head-to-head`) {
      await route.fulfill({ json: {
        company_id: COMPANY, cpv_prefix: null, tenders_with_bidders: 7, single_winner_tenders: 5, won: 3, lost: 2, lot_tenders: 2,
        win_rate_pct: 60, min_tenders_for_rate: 5, rivals_total: 1,
        rivals: [{ company_id: RIVAL, name: "ΒΕΡΓΑ Ε.Π.Ε.", met: 4, won: 2, lost: 1, lots: 1, other_won: 0, last_met: "2026-08-11",
          tenders: [tender("WON", "https://example.test/decision.pdf"), { ...tender("LOST", "javascript:alert(1)"), process_id: COMPANY }] }],
      } });
    } else {
      await route.fallback();
    }
  });
  await page.goto(`/companies/${COMPANY}`);
  const section = page.locator("section.head-to-head");
  await expect(section.locator(".head-to-head-summary")).toContainText("κέρδισε 3, έχασε 2 (60% νίκες)");
  await expect(section.locator(".head-to-head-summary")).toContainText("δεν μετρούν ως νίκη ή ήττα");
  await expect(section.getByRole("link", { name: "ΒΕΡΓΑ Ε.Π.Ε." })).toHaveAttribute("href", `/companies/${RIVAL}`);
  await expect(section.getByText("2 νίκες")).toBeVisible();
  await expect(section.getByText("1 ήττα")).toBeVisible();
  await section.getByText("Διαγωνισμοί και πηγές").click();
  await expect(section.getByText("«2. ΒΕΡΓΑ Ε.Π.Ε. 510002» — σελ. 4").first()).toBeVisible();
  await expect(section.getByText("η προσφορά του ηττημένου απορρίφθηκε")).toHaveCount(1);
  await expect(section.getByRole("link", { name: "Απόφαση ανάθεσης" })).toHaveCount(1); // the javascript: link is dropped
  await expectNoHorizontalOverflow(page);
});
