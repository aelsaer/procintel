"use client";

import Link from "next/link";
import { useCustom } from "@refinedev/core";
import { Award, Building, ExternalLink, FileText, Globe, Landmark, MapPin, Newspaper, Share2, Wrench } from "lucide-react";

import { Badge, EmptyState, ErrorState, LoadingState, Section } from "@/components/procurement-ui";
import type { CompanyWebIntel, FilingKind, MediaCategory, WebFactType, WebsiteStatus, WebsiteVerification } from "@/lib/api";
import { externalHref, formatDate } from "@/lib/format";
import { nutsName } from "@/lib/regions";

type Tone = "neutral" | "green" | "blue" | "amber" | "red";

const VERIFICATION: Record<WebsiteVerification, { label: string; tone: Tone; detail: string }> = {
  AFM_ON_SITE: { label: "Επιβεβαιωμένος (ΑΦΜ στον ιστότοπο)", tone: "green", detail: "Ο ΑΦΜ της εταιρείας εμφανίζεται στον ιστότοπο." },
  REGISTRY_DECLARED: { label: "Δηλωμένος στο ΓΕΜΗ", tone: "green", detail: "Η εταιρεία δηλώνει αυτόν τον ιστότοπο στο ΓΕΜΗ." },
  NAME_ON_SITE: { label: "Επωνυμία στον ιστότοπο", tone: "blue", detail: "Η καταχωρισμένη επωνυμία εμφανίζεται στον ιστότοπο." },
  UNVERIFIED: { label: "Ανεπιβεβαίωτος", tone: "amber", detail: "Δεν επιβεβαιώθηκε ότι ο ιστότοπος ανήκει στην εταιρεία· τα στοιχεία του δεν χρησιμοποιούνται στα σήματα." },
};

const STATUS: Record<WebsiteStatus, string> = {
  PENDING: "Σε αναμονή ανάγνωσης",
  OK: "Διαβάστηκε",
  ROBOTS_DISALLOWED: "Ο ιστότοπος δεν επιτρέπει αυτόματη ανάγνωση (robots.txt)",
  UNREACHABLE: "Ο ιστότοπος δεν απάντησε",
  NOT_HTML: "Η αρχική σελίδα δεν είναι ιστοσελίδα",
  BLOCKED_ADDRESS: "Η διεύθυνση δεν είναι δημόσια",
  ERROR: "Σφάλμα κατά την ανάγνωση",
};

const DISCOVERED: Record<NonNullable<CompanyWebIntel["website"]>["discovered_from"], string> = {
  GEMI_WEBSITE: "δηλωμένος ιστότοπος στο ΓΕΜΗ",
  GEMI_EMAIL_DOMAIN: "από το email της εταιρείας στο ΓΕΜΗ",
  MANUAL: "καταχωρίστηκε χειροκίνητα",
};

const MEDIA_CATEGORY: Record<MediaCategory, { label: string; tone: Tone }> = {
  AWARD: { label: "Ανάθεση/σύμβαση", tone: "blue" },
  PROJECT: { label: "Έργο", tone: "neutral" },
  DISPUTE: { label: "Διαφορά/προσφυγή", tone: "red" },
  CORPORATE: { label: "Εταιρική είδηση", tone: "neutral" },
  OTHER: { label: "Άλλο", tone: "neutral" },
};

const FILING_KIND: Record<FilingKind, string> = {
  FINANCIAL_STATEMENTS: "Οικονομικές καταστάσεις",
  BOARD: "Διοίκηση",
  CAPITAL: "Κεφάλαιο",
  STATUTES: "Καταστατικό",
  OTHER: "Άλλη καταχώριση",
};

const FACT_GROUPS: Array<{ type: WebFactType; title: string; icon: typeof Award }> = [
  { type: "CERTIFICATION", title: "Πιστοποιήσεις και μητρώα", icon: Award },
  { type: "OFFICE", title: "Γραφεία και εγκαταστάσεις", icon: MapPin },
  { type: "REFERENCE", title: "Φορείς που αναφέρει ως πελάτες", icon: Landmark },
  { type: "SERVICE", title: "Υπηρεσίες και προϊόντα", icon: Wrench },
  { type: "SOCIAL_PROFILE", title: "Κοινωνικά δίκτυα", icon: Share2 },
];

function hostOf(href: string): string {
  try {
    return new URL(href).hostname.replace(/^www\./, "");
  } catch {
    return href;
  }
}

function SourceLink({ href, label = "Πηγή" }: { href: string | null | undefined; label?: string }) {
  const safe = externalHref(href);
  if (!safe) return null;
  return (
    <a className="icon-button" href={safe} target="_blank" rel="noreferrer nofollow" title={`${label}: ${hostOf(safe)}`} aria-label={`${label}: ${hostOf(safe)}`}>
      <ExternalLink size={14} />
    </a>
  );
}

export function CompanyWebIntelSection({ companyId }: { companyId: string }) {
  const query = useCustom<CompanyWebIntel>({
    url: `/v1/companies/${companyId}/web-intel`,
    method: "get",
    queryOptions: { retry: 1 },
  });
  const intel = query.query.isSuccess ? query.result.data : null;

  return (
    <Section title="Παρουσία στο διαδίκτυο" eyebrow="Ιστότοπος, μέσα ενημέρωσης, ΓΕΜΗ" className="company-web-intel">
      {query.query.isLoading ? <LoadingState label="Φόρτωση παρουσίας στο διαδίκτυο" /> : null}
      {query.query.isError ? <ErrorState error={query.query.error} /> : null}
      {intel ? <WebIntelBody intel={intel} /> : null}
    </Section>
  );
}

function WebIntelBody({ intel }: { intel: CompanyWebIntel }) {
  const site = intel.website;
  const siteHref = site ? externalHref(site.final_url ?? site.url) : null;
  const verification = site ? VERIFICATION[site.verification] : null;
  const factCount = Object.values(intel.facts).reduce((total, list) => total + (list?.length ?? 0), 0);

  return (
    <div className="web-intel-grid">
      <div className="web-intel-block">
        <h3><Globe size={16} aria-hidden="true" />Ιστότοπος</h3>
        {site ? (
          <div className="web-intel-site">
            {siteHref ? (
              <a href={siteHref} target="_blank" rel="noreferrer nofollow" className="text-link">{hostOf(siteHref)}</a>
            ) : <strong>{site.url}</strong>}
            <div className="badge-row">
              {site.status === "OK" && verification ? <Badge tone={verification.tone}>{verification.label}</Badge> : null}
              {site.status !== "OK" ? <Badge tone="amber">{STATUS[site.status]}</Badge> : null}
            </div>
            <small>
              Βρέθηκε: {DISCOVERED[site.discovered_from]}
              {site.last_crawled_at ? ` · τελευταία ανάγνωση ${formatDate(site.last_crawled_at)}` : ""}
              {site.status === "OK" ? ` · ${site.pages_crawled} σελίδες` : ""}
            </small>
            {site.status === "OK" && verification ? <small>{verification.detail}</small> : null}
          </div>
        ) : (
          <EmptyState title="Δεν έχει διαβαστεί ιστότοπος" detail="Διαβάζονται μόνο ιστότοποι που δηλώνει η εταιρεία στο ΓΕΜΗ ή τον τομέα του e-mail της." />
        )}
      </div>

      <div className="web-intel-block">
        <h3><FileText size={16} aria-hidden="true" />Καταχωρίσεις ΓΕΜΗ</h3>
        {intel.financial_years.length ? (
          <p className="web-intel-years">
            Οικονομικές καταστάσεις: {intel.financial_years.slice(0, 6).join(", ")}
          </p>
        ) : null}
        {intel.filings.length ? (
          <div className="compact-list">
            {intel.filings.slice(0, 8).map((filing) => (
              <div className="compact-row" key={filing.reference}>
                <FileText size={16} aria-hidden="true" />
                <span>
                  {FILING_KIND[filing.kind]}{filing.fiscal_year ? ` ${filing.fiscal_year}` : ""}
                  <small>{filing.subject ?? filing.summary ?? filing.reference}</small>
                </span>
                <strong>{formatDate(filing.registered_on ?? filing.decided_on)}</strong>
                <SourceLink href={filing.document_url} label="Έγγραφο ΓΕΜΗ" />
              </div>
            ))}
          </div>
        ) : (
          <EmptyState title="Δεν υπάρχουν καταχωρίσεις ΓΕΜΗ" detail="Συλλέγονται για εταιρείες με αριθμό ΓΕΜΗ." />
        )}
      </div>

      {site?.status === "OK" ? (
        <div className="web-intel-block web-intel-wide">
          <h3><Building size={16} aria-hidden="true" />Τι δηλώνει στον ιστότοπό της</h3>
          {factCount ? (
            <div className="web-intel-facts">
              {FACT_GROUPS.map(({ type, title, icon: Icon }) => {
                const facts = intel.facts[type] ?? [];
                if (!facts.length) return null;
                return (
                  <div key={type} className="web-intel-fact-group">
                    <h4><Icon size={14} aria-hidden="true" />{title} <Badge>{facts.length}</Badge></h4>
                    <ul>
                      {facts.slice(0, 12).map((fact) => (
                        <li key={`${type}-${fact.value}`} title={fact.evidence_quote ?? undefined}>
                          {type === "REFERENCE" && fact.related_entity_id ? (
                            <Link href={`/buyers/${fact.related_entity_id}`}>{fact.related_name ?? fact.value}</Link>
                          ) : type === "SOCIAL_PROFILE" && externalHref(fact.value) ? (
                            <a href={externalHref(fact.value) ?? undefined} target="_blank" rel="noreferrer nofollow">{hostOf(fact.value)}</a>
                          ) : (
                            <span>{type === "OFFICE" ? `ΤΚ ${fact.value}` : fact.value}</span>
                          )}
                          {type === "OFFICE" && fact.nuts_code ? <small>{nutsName(fact.nuts_code) ?? fact.nuts_code}</small> : null}
                          {fact.evidence_quote && type !== "SERVICE" && type !== "SOCIAL_PROFILE" ? (
                            <small className="web-intel-quote">«{fact.evidence_quote}»</small>
                          ) : null}
                          <SourceLink href={fact.evidence_url} label="Σελίδα του ιστότοπου" />
                        </li>
                      ))}
                    </ul>
                  </div>
                );
              })}
            </div>
          ) : (
            <EmptyState title="Δεν βρέθηκαν στοιχεία στον ιστότοπο" />
          )}
        </div>
      ) : null}

      <div className="web-intel-block web-intel-wide">
        <h3>
          <Newspaper size={16} aria-hidden="true" />Μέσα ενημέρωσης
          {intel.media_total ? <Badge>{intel.media_total}</Badge> : null}
        </h3>
        {intel.media.length ? (
          <div className="compact-list">
            {intel.media.map((article) => {
              const category = MEDIA_CATEGORY[article.category] ?? MEDIA_CATEGORY.OTHER;
              const href = externalHref(article.url);
              return (
                <div className="compact-row web-intel-article" key={article.url}>
                  <Newspaper size={16} aria-hidden="true" />
                  <span>
                    {href ? <a href={href} target="_blank" rel="noreferrer nofollow">{article.title}</a> : article.title}
                    <small>{article.source_domain} · {formatDate(article.published_at)}</small>
                    {article.snippet ? <small className="web-intel-quote">«{article.snippet}»</small> : null}
                  </span>
                  <Badge tone={category.tone}>{category.label}</Badge>
                </div>
              );
            })}
            {intel.media_total > intel.media.length ? (
              <small className="web-intel-more">Εμφανίζονται τα {intel.media.length} πιο πρόσφατα από {intel.media_total} δημοσιεύματα.</small>
            ) : null}
          </div>
        ) : (
          <EmptyState title="Δεν βρέθηκαν αναφορές σε μέσα ενημέρωσης" detail="Ελέγχονται εθνικά, κλαδικά και περιφερειακά μέσα· μετρά μόνο επωνυμία ή διακριτικός τίτλος που δεν ανήκει και σε άλλη εταιρεία." />
        )}
      </div>
    </div>
  );
}
