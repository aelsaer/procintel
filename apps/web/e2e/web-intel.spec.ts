import { expect, test, type Page } from "@playwright/test";

import { expectNoHorizontalOverflow } from "./test-helpers";

const VERIFIED = "00000000-0000-0000-0000-00000000a001";
const UNVERIFIED = "00000000-0000-0000-0000-00000000a002";
const BUYER = "00000000-0000-0000-0000-00000000b001";

const webIntel: Record<string, unknown> = {
  [VERIFIED]: {
    company_id: VERIFIED,
    website: {
      url: "https://www.acme-test.gr", final_url: "https://www.acme-test.gr/", discovered_from: "GEMI_WEBSITE",
      verification: "AFM_ON_SITE", verified: true, status: "OK", pages_crawled: 6, last_crawled_at: "2026-12-01T10:00:00Z",
    },
    facts: {
      CERTIFICATION: [{ fact_type: "CERTIFICATION", value: "ISO 9001", postal_code: null, nuts_code: null,
        evidence_url: "https://www.acme-test.gr/quality", evidence_quote: "Πιστοποίηση ISO 9001:2015",
        related_entity_id: null, related_name: null, last_seen_at: "2026-12-01T10:00:00Z" }],
      OFFICE: [{ fact_type: "OFFICE", value: "712 02", postal_code: "71202", nuts_code: "EL431",
        evidence_url: "https://www.acme-test.gr/contact", evidence_quote: "Λ. Κνωσού 10, 712 02 Ηράκλειο",
        related_entity_id: null, related_name: null, last_seen_at: "2026-12-01T10:00:00Z" }],
      REFERENCE: [{ fact_type: "REFERENCE", value: "Δήμος Ηρακλείου", postal_code: null, nuts_code: null,
        evidence_url: "javascript:alert(1)", evidence_quote: "Πελάτες μας: Δήμος Ηρακλείου",
        related_entity_id: BUYER, related_name: "ΔΗΜΟΣ ΗΡΑΚΛΕΙΟΥ", last_seen_at: "2026-12-01T10:00:00Z" }],
    },
    media: [
      { url: "https://news.example.gr/appeal", title: "Προσφυγή κατά της ανάθεσης", source_domain: "news.example.gr",
        scope: "EL43", published_at: "2026-04-01T09:00:00Z", category: "DISPUTE",
        snippet: "η ACME προσέφυγε στην ΑΕΠΠ", matched_name: "ACME", confidence: 0.95 },
      { url: "javascript:alert(2)", title: "Νέο έργο στο Ηράκλειο", source_domain: "news.example.gr",
        scope: "EL43", published_at: "2026-03-01T09:00:00Z", category: "PROJECT",
        snippet: null, matched_name: "ACME", confidence: 0.9 },
    ],
    media_total: 5,
    filings: [
      { reference: "R-2025", kind: "FINANCIAL_STATEMENTS", fiscal_year: 2025, subject: "Έγκριση οικονομικών καταστάσεων",
        summary: null, decided_on: "2026-06-27", registered_on: "2026-07-16", document_url: "https://example.test/r.pdf" },
      { reference: "R-AUD", kind: "OTHER", fiscal_year: null, subject: "Ανακοίνωση εκλογής ελεγκτών",
        summary: null, decided_on: "2026-06-27", registered_on: "2026-07-16", document_url: null },
    ],
    financial_years: [2025, 2024],
  },
  [UNVERIFIED]: {
    company_id: UNVERIFIED,
    website: {
      url: "https://beta-test.gr", final_url: null, discovered_from: "GEMI_EMAIL_DOMAIN",
      verification: "UNVERIFIED", verified: false, status: "UNREACHABLE", pages_crawled: 0, last_crawled_at: "2026-12-01T10:00:00Z",
    },
    facts: {}, media: [], media_total: 0, filings: [], financial_years: [],
  },
};

async function mockCompany(page: Page, id: string) {
  await page.route("**/api/v1/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === `/api/v1/companies/${id}`) {
      await route.fulfill({ json: { id, name: "ACME ΤΕΧΝΙΚΗ ΑΕ", vat: "099999999", legal_form: "ΑΕ",
        company_status: "Ενεργή", total_public_sector_value: 120000, contract_count: 4 } });
    } else if (path === `/api/v1/companies/${id}/contracts`) {
      await route.fulfill({ json: { company_id: id, contracts: [] } });
    } else if (path === `/api/v1/intelligence/suppliers/${id}`) {
      await route.fulfill({ json: {
        identity: { gemi_number: null, legal_form: null, company_status: null }, buyer_dependency: [], market_activity: [],
        amendments: [], kad_details: [], registry_history: [], consortia: [], funding_participation: [],
        source_history: [], active_contracts: [],
      } });
    } else if (path === `/api/v1/companies/${id}/web-intel`) {
      await route.fulfill({ json: webIntel[id] });
    } else {
      await route.fallback();
    }
  });
}

test("company page shows the verified website, its facts with sources, ΓΕΜΗ filings and press", async ({ page }) => {
  await mockCompany(page, VERIFIED);
  await page.goto(`/companies/${VERIFIED}`);
  const section = page.locator("section.company-web-intel");
  await expect(section.getByRole("heading", { name: "Παρουσία στο διαδίκτυο" })).toBeVisible();

  await expect(section.getByRole("link", { name: "acme-test.gr", exact: true })).toHaveAttribute("href", "https://www.acme-test.gr/");
  await expect(section.getByText("Επιβεβαιωμένος (ΑΦΜ στον ιστότοπο)")).toBeVisible();
  await expect(section.getByText("ISO 9001", { exact: true })).toBeVisible();
  await expect(section.getByText("ΤΚ 712 02")).toBeVisible();
  await expect(section.getByRole("link", { name: "ΔΗΜΟΣ ΗΡΑΚΛΕΙΟΥ" })).toHaveAttribute("href", `/buyers/${BUYER}`);
  await expect(section.getByRole("link", { name: /Σελίδα του ιστότοπου: acme-test\.gr/ }).first()).toHaveAttribute("href", "https://www.acme-test.gr/quality");

  await expect(section.getByText("Οικονομικές καταστάσεις: 2025, 2024")).toBeVisible();
  await expect(section.locator(".compact-row", { hasText: "Οικονομικές καταστάσεις 2025Έγκριση οικονομικών καταστάσεων" })).toBeVisible();
  await expect(section.locator(".compact-row", { hasText: "Άλλη καταχώρισηΑνακοίνωση εκλογής ελεγκτών" })).toBeVisible();

  await expect(section.getByText("Διαφορά/προσφυγή")).toBeVisible();
  await expect(section.getByText("Εμφανίζονται τα 2 πιο πρόσφατα από 5 δημοσιεύματα.")).toBeVisible();
  // links whose address came from crawled pages are dropped unless they are http(s)
  const hrefs = await section.locator("a[href]").evaluateAll((links) => links.map((link) => link.getAttribute("href") ?? ""));
  expect(hrefs.filter((href) => !/^(https?:\/\/|\/)/.test(href))).toEqual([]);
  await expect(section.getByText("Νέο έργο στο Ηράκλειο")).toBeVisible();
  await expect(section.getByRole("link", { name: "Νέο έργο στο Ηράκλειο" })).toHaveCount(0);

  await expectNoHorizontalOverflow(page);
});

test("an unverified, unreachable website is labelled and nothing is invented", async ({ page }) => {
  await mockCompany(page, UNVERIFIED);
  await page.goto(`/companies/${UNVERIFIED}`);
  const section = page.locator("section.company-web-intel");
  await expect(section.getByText("Ο ιστότοπος δεν απάντησε")).toBeVisible();
  await expect(section.getByText("Επιβεβαιωμένος", { exact: false })).toHaveCount(0);
  await expect(section.getByText("Τι δηλώνει στον ιστότοπό της")).toHaveCount(0);
  await expect(section.getByText("Δεν υπάρχουν καταχωρίσεις ΓΕΜΗ")).toBeVisible();
  await expect(section.getByText("Δεν βρέθηκαν αναφορές σε μέσα ενημέρωσης")).toBeVisible();
  await expectNoHorizontalOverflow(page);
});
