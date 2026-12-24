"use client";

import Link from "next/link";
import { useCustom } from "@refinedev/core";
import { ExternalLink, Swords } from "lucide-react";

import { Badge, EmptyState, ErrorState, LoadingState, Section } from "@/components/procurement-ui";
import type { CompanyHeadToHead, HeadToHeadOutcome, MarketHeadToHead } from "@/lib/api";
import { externalHref, formatDate } from "@/lib/format";
import { ScrollTable } from "@/components/scroll-table";

type Tone = "neutral" | "green" | "blue" | "amber" | "red";

const OUTCOME: Record<HeadToHeadOutcome, { label: string; tone: Tone }> = {
  WON: { label: "Κέρδισε αυτή", tone: "green" },
  LOST: { label: "Κέρδισε ο αντίπαλος", tone: "red" },
  LOTS: { label: "Πολλοί ανάδοχοι", tone: "neutral" },
  OTHER_WON: { label: "Κέρδισε τρίτος", tone: "neutral" },
};

const EMPTY_DETAIL = "Χρειάζεται απόφαση ανάθεσης που αναφέρει όλους τους προσφέροντες. Οι απευθείας αναθέσεις συνήθως δεν τους αναφέρουν.";

function tenders(count: number) {
  return `${count} ${count === 1 ? "διαγωνισμό" : "διαγωνισμούς"}`;
}

export function CompanyHeadToHeadSection({ companyId }: { companyId: string }) {
  const query = useCustom<CompanyHeadToHead>({
    url: `/v1/companies/${companyId}/head-to-head`,
    method: "get",
    queryOptions: { retry: 1 },
  });
  const data = query.query.isSuccess ? query.result.data : null;

  return (
    <Section title="Ποιος κερδίζει ποιον" eyebrow="Από αποφάσεις ανάθεσης που αναφέρουν τους προσφέροντες" className="head-to-head">
      {query.query.isLoading ? <LoadingState label="Φόρτωση αντιπάλων" /> : null}
      {query.query.isError ? <ErrorState error={query.query.error} /> : null}
      {data && !data.tenders_with_bidders ? (
        <EmptyState title="Δεν υπάρχουν ακόμη διαγωνισμοί με γνωστούς προσφέροντες" detail={EMPTY_DETAIL} />
      ) : null}
      {data && data.tenders_with_bidders ? (
        <>
          <p className="head-to-head-summary">
            Γνωρίζουμε τους προσφέροντες σε {tenders(data.tenders_with_bidders)} όπου συμμετείχε.{" "}
            {data.single_winner_tenders ? (
              <>Με έναν ανάδοχο: <strong>κέρδισε {data.won}</strong>, έχασε {data.lost}
                {data.win_rate_pct !== null ? ` (${data.win_rate_pct}% νίκες)` : ""}. </>
            ) : null}
            {data.lot_tenders ? `Σε ${data.lot_tenders} κέρδισαν περισσότερες εταιρείες (τμήματα ή ένωση)· δεν μετρούν ως νίκη ή ήττα.` : ""}
          </p>
          <ul className="head-to-head-list">
            {data.rivals.map((rival) => (
              <li key={rival.company_id}>
                <div className="head-to-head-rival">
                  <Swords size={16} aria-hidden="true" />
                  <span>
                    <Link href={`/companies/${rival.company_id}`}>{rival.name ?? rival.company_id}</Link>
                    <small>συναντήθηκαν σε {tenders(rival.met)} · τελευταία {formatDate(rival.last_met)}</small>
                  </span>
                  <span className="badge-row">
                    {rival.won ? <Badge tone="green">{rival.won} {rival.won === 1 ? "νίκη" : "νίκες"}</Badge> : null}
                    {rival.lost ? <Badge tone="red">{rival.lost} {rival.lost === 1 ? "ήττα" : "ήττες"}</Badge> : null}
                    {rival.lots ? <Badge>{rival.lots} με πολλούς αναδόχους</Badge> : null}
                    {rival.other_won ? <Badge>{rival.other_won} κέρδισε τρίτος</Badge> : null}
                  </span>
                </div>
                <details>
                  <summary>Διαγωνισμοί και πηγές</summary>
                  <ul>
                    {rival.tenders.map((tender) => {
                      const source = externalHref(tender.source_url);
                      return (
                        <li key={tender.process_id}>
                          <span>
                            <Link href={`/processes/${tender.process_id}`}>{tender.title ?? "(χωρίς τίτλο)"}</Link>
                            <small>
                              {tender.buyer_name ?? "Άγνωστος φορέας"} · {formatDate(tender.awarded_on)}
                              {tender.rejected ? " · η προσφορά του ηττημένου απορρίφθηκε" : ""}
                            </small>
                            {tender.quote ? <small className="head-to-head-quote">«{tender.quote}»{tender.page ? ` — σελ. ${tender.page}` : ""}</small> : null}
                          </span>
                          <Badge tone={OUTCOME[tender.outcome].tone}>{OUTCOME[tender.outcome].label}</Badge>
                          {source ? (
                            <a className="icon-button" href={source} target="_blank" rel="noreferrer nofollow" aria-label="Απόφαση ανάθεσης" title="Απόφαση ανάθεσης">
                              <ExternalLink size={14} />
                            </a>
                          ) : null}
                        </li>
                      );
                    })}
                  </ul>
                </details>
              </li>
            ))}
          </ul>
          {data.rivals_total > data.rivals.length ? (
            <small className="head-to-head-more">Εμφανίζονται {data.rivals.length} από {data.rivals_total} αντιπάλους.</small>
          ) : null}
        </>
      ) : null}
    </Section>
  );
}

export function MarketHeadToHeadSection({ cpv, nuts }: { cpv: string; nuts: string | null }) {
  const query = useCustom<MarketHeadToHead>({
    url: `/v1/markets/cpv/${encodeURIComponent(cpv)}/head-to-head`,
    method: "get",
    config: { query: nuts ? { nuts } : {} },
    queryOptions: { retry: 1 },
  });
  const data = query.query.isSuccess ? query.result.data : null;

  return (
    <Section title="Ποιος κερδίζει ποιον" eyebrow="Από αποφάσεις ανάθεσης που αναφέρουν τους προσφέροντες" className="head-to-head">
      {query.query.isLoading ? <LoadingState label="Φόρτωση αντιπάλων" /> : null}
      {query.query.isError ? <ErrorState error={query.query.error} /> : null}
      {data && !data.pairs.length ? (
        <EmptyState title="Δεν υπάρχουν ακόμη διαγωνισμοί με γνωστούς προσφέροντες" detail={EMPTY_DETAIL} />
      ) : null}
      {data && data.pairs.length ? (
        <>
          <p className="head-to-head-summary">
            Βασίζεται σε {tenders(data.single_winner_tenders)} με γνωστούς προσφέροντες και έναν ανάδοχο. Δείχνει ποιοι
            συναντιούνται στην αγορά, όχι το σύνολο των αναθέσεων.
          </p>
          <div className="two-column">
            <ScrollTable label="Ποιος κέρδισε ποιον">
              <table className="data-table">
                <thead><tr><th>Κέρδισε</th><th>Έχασε</th><th>Φορές</th><th>Τελευταία</th></tr></thead>
                <tbody>
                  {data.pairs.map((pair) => (
                    <tr key={`${pair.winner_id}-${pair.loser_id}`}>
                      <td><Link href={`/companies/${pair.winner_id}`}>{pair.winner_name ?? "—"}</Link></td>
                      <td><Link href={`/companies/${pair.loser_id}`}>{pair.loser_name ?? "—"}</Link></td>
                      <td>{pair.times}</td>
                      <td><Link href={`/processes/${pair.last_process_id}`}>{formatDate(pair.last_on)}</Link></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </ScrollTable>
            <ScrollTable label="Προσφέροντες και νίκες">
              <table className="data-table">
                <thead><tr><th>Προσφέρων</th><th>Προσφορές</th><th>Νίκες</th></tr></thead>
                <tbody>
                  {data.bidders.map((bidder) => (
                    <tr key={bidder.company_id}>
                      <td><Link href={`/companies/${bidder.company_id}`}>{bidder.name ?? "—"}</Link></td>
                      <td>{bidder.offers}</td>
                      <td>{bidder.won}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </ScrollTable>
          </div>
        </>
      ) : null}
    </Section>
  );
}
