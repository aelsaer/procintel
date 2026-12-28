"use client";

import { use, useState } from "react";
import { useCustom, useOne } from "@refinedev/core";
import Link from "next/link";
import { BarChart3, Building2, CalendarClock, Clock3, ExternalLink, FileText, Landmark, MapPinned, Users } from "lucide-react";
import { Network } from "@/components/decision-network";
import {
  BackLink,
  Badge,
  DataDetails,
  EmptyState,
  ErrorState,
  KeyValue,
  KeyValueList,
  LoadingState,
  MetricCard,
  PageHeader,
  Section,
} from "@/components/procurement-ui";
import type { BuyerPaymentRecord, BuyerSuppliersResponse, BuyerSummaryResponse } from "@/lib/api";
import { formatAmount, formatDate } from "@/lib/format";
import { nutsName } from "@/lib/regions";
import { EvidenceDrawer } from "@/components/evidence-drawer";
import { GreeceNutsMap } from "@/components/greece-nuts-map";
import { BuyerStakeholders } from "@/components/buyer-stakeholders";
import { PagedList } from "@/components/paged-list";
import type { GeocodedLocationAnalyticsResponse, RegionAnalyticsResponse } from "@/lib/api";
import { codeLabel } from "@/lib/labels";

type BuyerIntelligence = {
  identity: { contract_count: number; total_value: number | string; afm: string | null };
  top_suppliers: Array<{ id: string; canonical_name: string; value: number | string | null; contracts: number }>;
  cpv_mix: Array<{ cpv_prefix: string; label?: string | null; tenders: number; value: number | string | null }>;
  concentration: { top_supplier_share: number | string | null } | null;
  renewals: Array<{ contract_act_id: string; process_id: string; end_date: string | null; days_to_end: number | null; renewal_watch_active: boolean }>;
  spend_trends: Array<{ year: number; contract_count: number; total_spend: number | string; average_contract_value: number | string | null }>;
  process_duration: { request_to_notice_days: number | string | null; notice_to_award_days: number | string | null; award_to_contract_days: number | string | null; contract_to_first_payment_days: number | string | null; processes_observed: number };
  funding_projects: Array<{ id: string; mis_ops_code: string | null; title: string; program_title: string | null; budget: number | string | null; linked_acts: number }>;
  recent_notices: Array<{ id: string; process_id: string | null; title: string | null; act_type: string; event_date: string | null; official_identifier: string | null; official_url: string | null; document_url: string | null }>;
  map: Array<{ place: string | null; nuts_code: string | null; municipality_code: string | null; latitude: number | null; longitude: number | null; act_count: number; contract_value: number | string | null; confidence: number | string | null }>;
};

export default function BuyerPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [mapFocus, setMapFocus] = useState("");

  const buyerQuery = useOne<BuyerSummaryResponse>({
    resource: "buyers",
    id,
    queryOptions: { retry: 1 },
  });
  const suppliersQuery = useOne<BuyerSuppliersResponse>({
    resource: "buyer-suppliers",
    id,
    queryOptions: { retry: 1 },
  });
  const intelligenceQuery = useCustom<BuyerIntelligence>({
    url: `/v1/intelligence/buyers/${id}`,
    method: "get",
    queryOptions: { retry: 1 },
  });
  const paymentQuery = useCustom<BuyerPaymentRecord>({
    url: `/v1/buyers/${id}/payment-record`,
    method: "get",
    queryOptions: { retry: 1 },
  });

  if (buyerQuery.query.isLoading) return <LoadingState label="Φόρτωση φορέα" />;
  if (buyerQuery.query.isError) return <ErrorState error={buyerQuery.query.error} />;

  const buyer = buyerQuery.result;
  if (!buyer) return <EmptyState title="Δεν βρέθηκε φορέας" />;
  const intelligence = intelligenceQuery.query.isSuccess ? intelligenceQuery.result.data : null;
  // Sections fed by the buyer analysis say so while it loads, instead of standing empty.
  const analysisLoading = intelligenceQuery.query.isLoading ? <LoadingState label="Υπολογισμός" /> : null;
  const mapLocations: GeocodedLocationAnalyticsResponse[] = (intelligence?.map ?? [])
    .filter((row) => row.latitude !== null && row.longitude !== null)
    .map((row) => ({
      label: row.place ?? nutsName(row.nuts_code) ?? row.nuts_code ?? "Τοποθεσία",
      nuts_code: row.nuts_code,
      municipality_name: row.place,
      regional_unit_name: null,
      region_name: null,
      latitude: Number(row.latitude),
      longitude: Number(row.longitude),
      act_count: row.act_count,
      opportunity_count: 0,
      contract_count: row.act_count,
      recorded_contract_value: row.contract_value,
      minimum_confidence: row.confidence === null ? null : Number(row.confidence),
    }));
  const mapRegions = Array.from(new Set((intelligence?.map ?? []).map((row) => row.nuts_code).filter(Boolean))).map((code) => {
    const rows = (intelligence?.map ?? []).filter((row) => row.nuts_code === code);
    return {
      nuts_code: code as string,
      region_name: rows[0]?.place ?? code as string,
      act_count: rows.reduce((sum, row) => sum + row.act_count, 0),
      opportunity_count: 0,
      notice_count: 0,
      contract_count: rows.reduce((sum, row) => sum + row.act_count, 0),
      recorded_contract_value: rows.reduce((sum, row) => sum + Number(row.contract_value ?? 0), 0),
    } satisfies RegionAnalyticsResponse;
  });

  return (
    <div className="detail-layout">
      <PageHeader eyebrow="Αναθέτουσα αρχή" title={buyer.name} actions={<><EvidenceDrawer objectType="entities" objectId={id} /><BackLink /></>}>
        <div className="badge-row">
          <Badge tone="blue">Φορέας</Badge>
          {buyer.vat && <Badge>ΑΦΜ {buyer.vat}</Badge>}
        </div>
      </PageHeader>
      <Network url={"/v1/decisions/buyers/"+id} buyer />

      <div className="metric-grid">
        <MetricCard
          label="Συνολική αξία"
          value={formatAmount(buyer.total_contract_value)}
          icon={Landmark}
          tone="green"
        />
        <MetricCard label="Διαγωνισμοί" value={buyer.contract_count} icon={FileText} />
        <MetricCard label="Ανάδοχοι" value={suppliersQuery.result ? (suppliersQuery.result.supplier_count ?? suppliersQuery.result.suppliers.length) : "—"} icon={Users} tone="amber" />
        <MetricCard label="Μερίδιο μεγαλύτερου αναδόχου" value={intelligence?.concentration?.top_supplier_share !== null && intelligence?.concentration?.top_supplier_share !== undefined ? `${Math.round(Number(intelligence.concentration.top_supplier_share) * 100)}%` : "—"} icon={BarChart3} />
      </div>

      {/* First the owner's question: does this buyer pay, who wins here, what does it buy. */}
      <Section title="Αξίζει ο φορέας;" eyebrow="Πληρωμές και ολοκλήρωση συμβάσεων, από το ΚΗΜΔΗΣ" className="buyer-payment-record">
        {paymentQuery.query.isLoading ? <LoadingState label="Μέτρηση πληρωμών" /> : null}
        {paymentQuery.query.isError ? <ErrorState title="Δεν είναι διαθέσιμο" error={paymentQuery.query.error} /> : null}
        {paymentQuery.query.isSuccess && paymentQuery.result.data.notes.length > 0 ? (
          <ul className={`payment-record-notes tone-${paymentQuery.result.data.tone.toLowerCase()}`}>
            {paymentQuery.result.data.notes.map((note) => <li key={note}>{note}</li>)}
          </ul>
        ) : null}
        {paymentQuery.query.isSuccess && paymentQuery.result.data.notes.length === 0 ? (
          <EmptyState title="Δεν υπάρχουν ακόμη αρκετές συμβάσεις από το 2026 για μέτρηση" />
        ) : null}
      </Section>

      <div className="two-column intelligence-sections">
        <Section title="Ποιος κερδίζει" eyebrow="Οι ανάδοχοι με τη μεγαλύτερη αξία">
          {suppliersQuery.query.isLoading && <LoadingState label="Φόρτωση αναδόχων" />}
          {suppliersQuery.query.isError && <ErrorState error={suppliersQuery.query.error} />}
          {suppliersQuery.result && suppliersQuery.result.suppliers.length > 0 && (
            <PagedList items={suppliersQuery.result.suppliers} label="Σελίδες αναδόχων">
              {(supplier) => (
                <Link key={supplier.id} href={`/companies/${supplier.id}`} className="compact-row">
                  <Building2 size={16} aria-hidden="true" />
                  <span>{supplier.name}<small>{supplier.contract_count} διαγωνισμοί</small></span>
                  <strong>{formatAmount(supplier.value)}</strong>
                </Link>
              )}
            </PagedList>
          )}
          {suppliersQuery.result?.suppliers.length === 0 && <EmptyState title="Δεν βρέθηκαν ανάδοχοι" />}
        </Section>
        <Section title="Τι αγοράζει" eyebrow="Κατανομή ανά CPV">
          {intelligenceQuery.query.isLoading ? <LoadingState label="Υπολογισμός κατανομής" /> : null}
          <div className="compact-list">{intelligence?.cpv_mix.map((row) => <div className="compact-row" key={row.cpv_prefix}><BarChart3 size={16} /><span>{row.label ?? `CPV ${row.cpv_prefix}`}<small>CPV {row.cpv_prefix} · {row.tenders} διαγωνισμοί</small></span><strong>{formatAmount(row.value === null ? null : Number(row.value))}</strong></div>)}</div>
          {intelligence && !intelligence.cpv_mix.length ? <EmptyState title="Δεν υπάρχει ιστορικό ανά CPV" /> : null}
        </Section>
      </div>

      <div className="two-column intelligence-sections">
        <Section title="Δαπάνες ανά έτος" eyebrow="Συμβάσεις ανά έτος">
          {analysisLoading}
          <div className="compact-list">{intelligence?.spend_trends.map((row) => <div className="compact-row" key={row.year}><BarChart3 size={16} /><span>{row.year}<small>{row.contract_count} διαγωνισμοί · μ.ο. {formatAmount(Number(row.average_contract_value ?? 0))}</small></span><strong>{formatAmount(Number(row.total_spend))}</strong></div>)}</div>
          {intelligence && !intelligence.spend_trends.length ? <EmptyState title="Δεν υπάρχει ιστορικό δαπανών" /> : null}
        </Section>
        <Section title="Χρόνοι διαδικασίας" eyebrow={intelligence ? `από ${intelligence.process_duration.processes_observed} διαγωνισμούς` : undefined}>
          <div className="compact-list">
            {[
              ["Αίτημα → προκήρυξη", intelligence?.process_duration.request_to_notice_days],
              ["Προκήρυξη → ανάθεση", intelligence?.process_duration.notice_to_award_days],
              ["Ανάθεση → σύμβαση", intelligence?.process_duration.award_to_contract_days],
              ["Σύμβαση → πρώτη πληρωμή", intelligence?.process_duration.contract_to_first_payment_days],
            ].map(([label, value]) => <div className="compact-row" key={String(label)}><Clock3 size={16} /><span>{label}</span><strong>{value === null || value === undefined ? "—" : `${Math.round(Number(value))} ημέρες`}</strong></div>)}
          </div>
        </Section>
      </div>

      <div className="two-column intelligence-sections">
        <Section title="Λήξεις συμβάσεων" eyebrow="Ημερολόγιο φορέα">
          {analysisLoading}
          <PagedList items={intelligence?.renewals ?? []} label="Σελίδες λήξεων">{(renewal) => <Link className="compact-row" href={`/processes/${renewal.process_id}`} key={renewal.contract_act_id}><CalendarClock size={16} /><span>{renewal.end_date ? new Intl.DateTimeFormat("el-GR", { dateStyle: "medium" }).format(new Date(renewal.end_date)) : "Χωρίς λήξη"}<small>{renewal.days_to_end ?? "—"} ημέρες έως λήξη</small></span></Link>}</PagedList>
          {intelligence && !intelligence.renewals.length ? <EmptyState title="Δεν υπάρχουν επερχόμενες λήξεις" /> : null}
        </Section>
        <Section title="Πρόσφατες δημοσιεύσεις" eyebrow="Επίσημες εγγραφές">
          {analysisLoading}
          <PagedList items={intelligence?.recent_notices ?? []} label="Σελίδες δημοσιεύσεων">{(notice) => <div className="compact-row" key={notice.id}><FileText size={16} /><span>{notice.title ?? notice.official_identifier ?? notice.id}<small>{codeLabel(notice.act_type)} · {notice.event_date ? formatDate(notice.event_date) : "χωρίς ημερομηνία"}</small></span>{notice.official_url || notice.document_url ? <a href={notice.official_url ?? notice.document_url ?? "#"} target="_blank" rel="noreferrer" className="icon-button" title="Επίσημη εγγραφή"><ExternalLink size={15} /></a> : null}</div>}</PagedList>
          {intelligence && !intelligence.recent_notices.length ? <EmptyState title="Δεν υπάρχουν πρόσφατες δημοσιεύσεις" /> : null}
        </Section>
      </div>

      <Section title="Χάρτης δραστηριότητας φορέα" eyebrow="Πού γίνονται οι συμβάσεις">
        {analysisLoading}
        {mapLocations.length ? <div className="buyer-map"><GreeceNutsMap focusCode={mapFocus} locations={mapLocations} regions={mapRegions} onFocus={setMapFocus} /></div> : intelligence ? <EmptyState title="Δεν υπάρχουν ακριβή γεωγραφικά σημεία" /> : null}
        <div className="badge-row">{(intelligence?.map ?? []).slice(0, 12).map((row, index) => <Badge key={`${row.place}-${index}`} tone="blue"><MapPinned size={12} /> {row.place ?? nutsName(row.nuts_code) ?? row.nuts_code ?? "Τοποθεσία"} · {row.act_count}</Badge>)}</div>
      </Section>

      <div className="two-column intelligence-sections">
        <Section title="Στοιχεία">
          <KeyValueList>
            <KeyValue label="Όνομα" value={buyer.name} />
            <KeyValue label="ΑΦΜ" value={buyer.vat} />
          </KeyValueList>
        </Section>
        <Section title="Χρηματοδοτούμενα έργα" eyebrow="Από το ΑΝΑΠΤΥΞΗ">
          {analysisLoading}
          <div className="compact-list">{intelligence?.funding_projects.map((project) => <div className="compact-row" key={project.id}><Landmark size={16} /><span>{project.title}<small>{project.mis_ops_code ?? project.program_title ?? "Χωρίς κωδικό ΟΠΣ"} · {project.linked_acts} συνδέσεις</small></span><strong>{formatAmount(project.budget === null ? null : Number(project.budget))}</strong></div>)}</div>
          {intelligence && !intelligence.funding_projects.length ? <EmptyState title="Δεν υπάρχουν συνδεδεμένα έργα" /> : null}
        </Section>
      </div>

      <DataDetails>
        <KeyValueList><KeyValue label="Κωδικός εγγραφής" value={buyer.id} /></KeyValueList>
      </DataDetails>

      <BuyerStaffDetails buyerId={id} />
    </div>
  );
}

/** The buyer's staff named in official records: last, closed, and loaded only when opened. They
 * are context for a bid, not the answer to whether the buyer is worth it. */
function BuyerStaffDetails({ buyerId }: { buyerId: string }) {
  const [open, setOpen] = useState(false);
  return (
    <details className="buyer-staff-details" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>Στελέχη του φορέα, από επίσημα δημόσια αρχεία</summary>
      {open ? <BuyerStakeholders buyerId={buyerId} /> : null}
    </details>
  );
}
