"use client";

import { use } from "react";
import Link from "next/link";
import { useCustom } from "@refinedev/core";
import { ArrowRight, BarChart3, Building2, Landmark, MapPinned, Repeat2, Trophy, Users } from "lucide-react";
import {
  BackLink,
  Badge,
  EmptyState,
  ErrorState,
  LoadingState,
  MetricCard,
  PageHeader,
  Section,
} from "@/components/procurement-ui";
import { MarketHeadToHeadSection } from "@/components/head-to-head";
import type { CpvMarketResponse } from "@/lib/api";
import { formatAmount, formatDate } from "@/lib/format";
import { nutsName } from "@/lib/regions";
import { ScrollTable } from "@/components/scroll-table";

function amount(value: number | string | null | undefined) {
  return formatAmount(value === null || value === undefined ? null : Number(value));
}

function pct(value: number | null | undefined) {
  return value === null || value === undefined ? "—" : `${Math.round(value)}%`;
}

function websiteLink(value: string | null) {
  if (!value) return null;
  try {
    const url = new URL(value);
    return { href: url.toString(), label: url.hostname.replace(/^www\./, "") };
  } catch {
    return null;
  }
}

function marketHref(cpv: string, nuts?: string | null) {
  return nuts ? `/markets/${cpv}?nuts=${encodeURIComponent(nuts)}` : `/markets/${cpv}`;
}

export default function CpvMarketPage({
  params,
  searchParams,
}: {
  params: Promise<{ cpv: string }>;
  searchParams: Promise<{ nuts?: string }>;
}) {
  const { cpv } = use(params);
  const { nuts } = use(searchParams);
  const market = useCustom<CpvMarketResponse>({
    url: `/v1/markets/cpv/${encodeURIComponent(cpv)}`,
    method: "get",
    config: { query: nuts ? { nuts } : {} },
    queryOptions: { retry: 1 },
  });

  if (market.query.isLoading) return <LoadingState label="Υπολογισμός αγοράς" />;
  if (market.query.isError) return <ErrorState title="Δεν υπολογίστηκε η αγορά" error={market.query.error} />;
  const data = market.query.isSuccess ? market.result.data : null;
  if (!data) return <EmptyState title="Δεν βρέθηκε αγορά" />;

  const s = data.summary;
  const shortHistory = data.history_months < data.min_history_months;
  return (
    <div className="detail-layout market-page">
      <PageHeader
        eyebrow="Αγορά CPV · ποιος κερδίζει"
        title={`CPV ${data.cpv_prefix}${data.cpv_label ? ` · ${data.cpv_label}` : ""}`}
        subtitle={`${data.nuts ? (nutsName(data.nuts) ?? `Περιφέρεια ${data.nuts}`) : "Όλη η Ελλάδα"} · αναθέσεις από ${formatDate(data.period_from)} έως ${formatDate(data.as_of)}`}
        actions={<BackLink href="/markets" />}
      >
        <div className="badge-row">
          {data.nuts ? <Link className="badge badge-neutral" href={marketHref(data.cpv_prefix)}>Όλη η Ελλάδα</Link> : null}
          {data.cpv_prefix.length > 2 ? (
            <Link className="badge badge-neutral" href={marketHref(data.cpv_prefix.slice(0, -1), data.nuts)}>
              Ευρύτερος κωδικός {data.cpv_prefix.slice(0, -1)}
            </Link>
          ) : null}
          <Badge tone={shortHistory ? "amber" : "green"}>Ιστορικό {data.history_months} μηνών</Badge>
        </div>
      </PageHeader>

      <div className="metric-grid">
        <MetricCard label="Αναθέσεις" value={s.awards} icon={BarChart3} />
        <MetricCard label="Αξία" value={amount(s.value)} detail={`${pct(s.unallocated_pct)} χωρίς κατανομή σε έναν ανάδοχο`} icon={Landmark} tone="green" />
        <MetricCard label="Ανάδοχοι" value={s.winners} detail={`Δείκτης συγκέντρωσης ${s.hhi_value ?? "—"}`} icon={Users} tone="amber" />
        <MetricCard label="Ίδιος ανάδοχος ξανά" value={pct(data.succession.retention_pct)} detail={`${data.succession.kept} από ${data.succession.transitions} επαναλήψεις`} icon={Repeat2} />
      </div>

      {data.insights.length ? (
        <Section title="Τι σημαίνει για μια ΜμΕ" eyebrow="Τα βασικά της αγοράς">
          <ul className="market-insights">
            {data.insights.map((line) => <li key={line}>{line}</li>)}
            {shortHistory ? (
              <li className="is-note">
                Το ιστορικό καλύπτει {data.history_months} μήνες· τα ποσοστά νίκης νέων προμηθευτών εμφανίζονται από {data.min_history_months} μήνες και πάνω.
              </li>
            ) : null}
          </ul>
        </Section>
      ) : null}

      <Section title="Ποιος κερδίζει" eyebrow="Ανάδοχοι κατά αξία που τους αποδόθηκε">
        {data.leaders.length ? (
          <ScrollTable label="Ανάδοχοι της αγοράς">
            <table className="data-table">
              <thead>
                <tr>
                  <th>#</th><th>Ανάδοχος</th><th>Αξία</th><th>Μερίδιο αξίας</th><th>Νίκες</th>
                  <th>Φορείς</th><th>Περιφέρειες</th><th>Έδρα</th><th>Τελευταία νίκη</th>
                </tr>
              </thead>
              <tbody>
                {data.leaders.map((leader, index) => {
                  const site = websiteLink(leader.website);
                  return (
                    <tr key={leader.supplier_id}>
                      <td>{index + 1}</td>
                      <td>
                        <Link href={`/companies/${leader.supplier_id}`}>{leader.supplier_name ?? "—"}</Link>
                        {site ? <a className="market-site" href={site.href} target="_blank" rel="noreferrer">{site.label}</a> : null}
                      </td>
                      <td>{amount(leader.value)}</td>
                      <td>{pct(leader.value_share_pct)}</td>
                      <td>{leader.wins}</td>
                      <td>{leader.buyers}</td>
                      <td>{leader.regions.join(", ") || "—"}</td>
                      <td>{leader.base_nuts ?? "—"}</td>
                      <td>{formatDate(leader.last_win)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </ScrollTable>
        ) : <EmptyState title="Δεν υπάρχουν αναθέσεις σε αυτή την αγορά" />}
      </Section>

      <div className="two-column intelligence-sections">
        <Section title="Ποιος ακολούθησε ποιον" eyebrow="Ίδιος φορέας, ίδιος κωδικός CPV">
          <p className="market-note">
            Όταν ένας φορέας ξαναγοράζει το ίδιο αντικείμενο, ποιος ανάδοχος ακολουθεί; Δεν δείχνει ποιος υπέβαλε προσφορά.
          </p>
          {data.succession.takeovers.length ? (
            <div className="compact-list">
              {data.succession.takeovers.map((pair) => (
                <div className="compact-row" key={`${pair.from_id}-${pair.to_id}`}>
                  <Trophy size={16} />
                  <span>
                    <Link href={`/companies/${pair.from_id}`}>{pair.from_name ?? "—"}</Link>
                    <ArrowRight size={13} aria-label="ακολούθησε από" />
                    <Link href={`/companies/${pair.to_id}`}>{pair.to_name ?? "—"}</Link>
                  </span>
                  <strong>{pair.count}×</strong>
                </div>
              ))}
            </div>
          ) : <EmptyState title="Δεν υπάρχουν επαναλαμβανόμενες αγορές" />}
        </Section>

        <Section title="Τιμή και ανταγωνισμός" eyebrow="Για την προσφορά σας">
          <dl className="market-facts">
            <div><dt>Έκπτωση νικητών κάτω από τον προϋπολογισμό</dt><dd>{s.discount ? `${Math.round(s.discount.p25)}–${Math.round(s.discount.p75)}% (διάμεσος ${Math.round(s.discount.median)}%, ${s.discount_sample.toLocaleString("el-GR")} διαγωνισμοί)` : `ανεπαρκή στοιχεία (${s.discount_sample})`}{s.discount_at_budget ? <small className="field-hint">Δεν μετρήθηκαν {s.discount_at_budget.toLocaleString("el-GR")} κατακυρώσεις που γράφουν ακριβώς τον προϋπολογισμό (συχνά αντιγραμμένο αντί για την τιμή του νικητή).</small> : null}</dd></div>
            <div><dt>Προσφορές ανά διαγωνισμό</dt><dd>{s.bids ? `διάμεσος ${Math.round(s.bids.median)} (εύρος ${Math.round(s.bids.min)}–${Math.round(s.bids.max)})` : `ανεπαρκή στοιχεία (${s.bids_sample})`}</dd></div>
            <div><dt>Διάμεση προθεσμία υποβολής</dt><dd>{s.median_window_days !== null ? `${Math.round(s.median_window_days)} ημέρες` : `ανεπαρκή στοιχεία (${s.window_sample})`}</dd></div>
            <div><dt>Αναθέσεις χωρίς διαγωνισμό</dt><dd>{pct(s.non_competitive_share_pct)}</dd></div>
            <div><dt>Νίκες νέων προμηθευτών</dt><dd>{s.newcomer_rate_pct !== null ? pct(s.newcomer_rate_pct) : "χρειάζεται μεγαλύτερο ιστορικό"}</dd></div>
          </dl>
        </Section>
      </div>

      <MarketHeadToHeadSection cpv={data.cpv_prefix} nuts={data.nuts} />

      <Section title="Φορείς της αγοράς" eyebrow="Πού πηγαίνουν τα χρήματα">
        {data.buyers.length ? (
          <ScrollTable label="Φορείς της αγοράς">
            <table className="data-table">
              <thead>
                <tr><th>Φορέας</th><th>Αναθέσεις</th><th>Αξία</th><th>Κύριος ανάδοχος</th><th>Μερίδιο αξίας</th><th>Ίδιος ανάδοχος ξανά</th></tr>
              </thead>
              <tbody>
                {data.buyers.map((buyer) => (
                  <tr key={buyer.buyer_id}>
                    <td><Link href={`/buyers/${buyer.buyer_id}`}><Building2 size={13} /> {buyer.buyer_name ?? "—"}</Link></td>
                    <td>{buyer.awards}</td>
                    <td>{amount(buyer.value)}</td>
                    <td>{buyer.top_supplier_id ? <Link href={`/companies/${buyer.top_supplier_id}`}>{buyer.top_supplier_name ?? "—"}</Link> : "—"}</td>
                    <td>{pct(buyer.top_supplier_value_share_pct ?? buyer.top_supplier_wins_share_pct)}</td>
                    <td>{buyer.transitions ? `${pct(buyer.retention_pct)} (${buyer.transitions})` : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </ScrollTable>
        ) : <EmptyState title="Δεν υπάρχουν φορείς" />}
      </Section>

      <Section title="Περιφέρειες" eyebrow="Πού κινείται η αγορά">
        <ScrollTable label="Περιφέρειες της αγοράς">
          <table className="data-table">
            <thead><tr><th>Περιφέρεια</th><th>Αναθέσεις</th><th>Αξία</th><th>Ανάδοχοι</th><th>Κύριος ανάδοχος</th><th>Μερίδιο αξίας</th></tr></thead>
            <tbody>
              {data.regions.map((region) => (
                <tr key={region.nuts2}>
                  <td>{region.nuts2 === "—" ? "—" : <Link href={marketHref(data.cpv_prefix, region.nuts2)}><MapPinned size={13} /> {region.nuts2}</Link>}</td>
                  <td>{region.awards}</td>
                  <td>{amount(region.value)}</td>
                  <td>{region.distinct_winners}</td>
                  <td>{region.top_supplier_id ? <Link href={`/companies/${region.top_supplier_id}`}>{region.top_supplier_name ?? "—"}</Link> : "—"}</td>
                  <td>{pct(region.top_supplier_value_share_pct)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </ScrollTable>
      </Section>

      <p className="market-note">
        Η αξία αποδίδεται σε ανάδοχο μόνο όταν μια ανάθεση έχει έναν ανάδοχο· οι κοινοπραξίες και οι αναθέσεις με πολλούς αναδόχους
        μετρούν στο «χωρίς κατανομή». Μετρούν μόνο αναθέσεις πριν από την ημερομηνία αναφοράς.
      </p>
    </div>
  );
}
