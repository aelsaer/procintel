"use client";

import { use, useState } from "react";
import { useCustom, useOne } from "@refinedev/core";
import Link from "next/link";
import { BarChart3, Building2, ExternalLink, FileBadge, FileText, History, Landmark, MapPinned, Network, TrendingUp, UsersRound } from "lucide-react";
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
  Pager,
  Section,
} from "@/components/procurement-ui";
import type { CompanyContractsResponse, CompanySummaryResponse } from "@/lib/api";
import { formatAmount, formatDate } from "@/lib/format";
import { EvidenceDrawer } from "@/components/evidence-drawer";
import { CompanyWebIntelSection } from "@/components/company-web-intel";
import { CompanyHeadToHeadSection } from "@/components/head-to-head";
import { PagedList } from "@/components/paged-list";
import { codeLabel } from "@/lib/labels";

type SupplierIntelligence = {
  identity: { gemi_number: string | null; legal_form: string | null; company_status: string | null };
  buyer_dependency: Array<{ buyer_entity_id: string; buyer_name: string; value_from_buyer: number | string; total_recorded_value: number | string; dependency_ratio: number | string }>;
  market_activity: Array<{ cpv_prefix: string | null; geography: string | null; contracts: number; value: number | string | null }>;
  amendments: Array<{ contract_act_id: string; original_value: number | string | null; current_value: number | string | null; amendment_count: number; value_uplift_ratio: number | string | null }>;
  kad_details: Array<Record<string, unknown>>;
  registry_history: Array<{ id: string; company_status: string | null; observed_at: string; legal_form: string | null; objective: string | null; website: string | null; email: string | null; address_line: string | null; city: string | null }>;
  consortia: Array<{ id: string; canonical_name: string; shared_contracts: number; observed_value: number | string | null }>;
  funding_participation: Array<{ id: string; mis_ops_code: string | null; title: string; budget: number | string | null; linked_contracts: number; participation_methods: string[] }>;
  source_history: Array<{ source_system: string; resource_type: string; source_native_id: string | null; fetched_at: string; payload_uri: string; official_url: string | null; attribution_text: string }>;
  active_contracts: Array<{ id: string; process_id: string | null; title: string | null; end_date: string | null; amount_net: number | string | null; buyer_id: string | null; buyer_name: string | null; official_identifier: string | null; official_url: string | null; document_url: string | null }>;
};

/** Only the domain: a registry e-mail is often a person's own address. */
function emailDomain(email: string | null | undefined): string {
  const at = email?.lastIndexOf("@") ?? -1;
  return email && at >= 0 ? email.slice(at + 1) : "—";
}

export default function CompanyPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);

  const companyQuery = useOne<CompanySummaryResponse>({
    resource: "companies",
    id,
    queryOptions: { retry: 1 },
  });
  const [contractsOffset, setContractsOffset] = useState(0);
  const contractsQuery = useCustom<CompanyContractsResponse>({
    url: `/v1/companies/${id}/contracts`,
    method: "get",
    config: { query: { offset: contractsOffset, limit: 25 } },
    queryOptions: { retry: 1, placeholderData: (previous) => previous },
  });
  const contractPage = contractsQuery.query.isSuccess ? contractsQuery.result.data : null;
  const intelligenceQuery = useCustom<SupplierIntelligence>({
    url: `/v1/intelligence/suppliers/${id}`,
    method: "get",
    queryOptions: { retry: 1 },
  });

  if (companyQuery.query.isLoading) return <LoadingState label="Φόρτωση εταιρείας" />;
  if (companyQuery.query.isError) return <ErrorState error={companyQuery.query.error} />;

  const company = companyQuery.result;
  if (!company) return <EmptyState title="Δεν βρέθηκε εταιρεία" />;
  const intelligence = intelligenceQuery.query.isSuccess ? intelligenceQuery.result.data : null;
  const topDependency = intelligence?.buyer_dependency[0];

  return (
    <div className="detail-layout">
      <PageHeader eyebrow="Εταιρεία" title={company.name} actions={<><EvidenceDrawer objectType="entities" objectId={id} /><BackLink /></>}>
        <div className="badge-row">
          <Badge tone="blue">Ανάδοχος</Badge>
          {company.company_status && <Badge tone="green">{codeLabel(company.company_status)}</Badge>}
          {company.vat && <Badge>ΑΦΜ {company.vat}</Badge>}
        </div>
      </PageHeader>

      <div className="metric-grid">
        <MetricCard
          label="Δημόσιος τομέας"
          value={formatAmount(company.total_public_sector_value)}
          icon={Landmark}
          tone="green"
        />
        <MetricCard label="Διαγωνισμοί" value={company.contract_count} icon={FileText} />
        <MetricCard label="Αναθέσεις και συμβάσεις" value={contractPage ? new Intl.NumberFormat("el-GR").format(contractPage.total) : "—"} detail="εγγραφές, χωρίς πληρωμές" icon={Network} tone="amber" />
        <MetricCard label="Κύρια εξάρτηση από φορέα" value={topDependency ? `${Math.round(Number(topDependency.dependency_ratio) * 100)}%` : "—"} detail={topDependency?.buyer_name ?? "καταγεγραμμένη αξία"} icon={BarChart3} />
      </div>

      <div className="two-column intelligence-sections">
        <Section title="Εξάρτηση από φορείς" eyebrow="Αξία στο δημόσιο">
          {intelligenceQuery.query.isLoading ? <LoadingState label="Υπολογισμός εξάρτησης" /> : null}
          <div className="compact-list">{intelligence?.buyer_dependency.slice(0, 8).map((row) => <Link className="compact-row" href={`/buyers/${row.buyer_entity_id}`} key={row.buyer_entity_id}><Landmark size={16} /><span>{row.buyer_name}<small>{Math.round(Number(row.dependency_ratio) * 100)}% της καταγεγραμμένης δημόσιας αξίας</small></span><strong>{formatAmount(Number(row.value_from_buyer))}</strong></Link>)}</div>
          {intelligence && !intelligence.buyer_dependency.length ? <EmptyState title="Δεν υπάρχει ιστορικό εξάρτησης" /> : null}
        </Section>
        <Section title="CPV και γεωγραφική παρουσία" eyebrow="Παρουσία στην αγορά">
          <div className="compact-list">{intelligence?.market_activity.slice(0, 10).map((row, index) => <div className="compact-row" key={`${row.cpv_prefix}-${row.geography}-${index}`}><MapPinned size={16} /><span>{row.geography ?? "Χωρίς γεωγραφία"}<small>{row.cpv_prefix ? `CPV ${row.cpv_prefix}` : "Χωρίς CPV"} · {row.contracts} διαγωνισμοί</small></span><strong>{formatAmount(row.value === null ? null : Number(row.value))}</strong></div>)}</div>
        </Section>
      </div>

      <CompanyHeadToHeadSection companyId={id} />

      <CompanyWebIntelSection companyId={id} />

      <Section title="Τροποποιήσεις συμβάσεων" eyebrow="Επιβεβαιωμένες τροποποιήσεις">
        <div className="compact-list">{intelligence?.amendments.slice(0, 10).map((row) => <div className="compact-row" key={row.contract_act_id}><TrendingUp size={16} /><span>{row.amendment_count} τροποποιήσεις<small>{formatAmount(row.original_value === null ? null : Number(row.original_value))} → {formatAmount(row.current_value === null ? null : Number(row.current_value))}</small></span><strong>{row.value_uplift_ratio !== null ? `${Math.round(Number(row.value_uplift_ratio) * 100)}% αύξηση` : "—"}</strong></div>)}</div>
        {intelligence && !intelligence.amendments.length ? <EmptyState title="Δεν υπάρχουν επιβεβαιωμένες τροποποιήσεις" /> : null}
      </Section>

      <div className="two-column intelligence-sections">
        <Section title="ΚΑΔ και ΓΕΜΗ" eyebrow="Τρέχουσα εικόνα μητρώου">
          <div className="badge-row">{(intelligence?.kad_details ?? []).slice(0, 16).map((kad, index) => <Badge key={`${String(kad.code ?? kad.kadCode ?? "")}-${index}`} tone="blue">{String(kad.code ?? kad.kadCode ?? "")} {String(kad.description ?? kad.kadDescription ?? "")}</Badge>)}</div>
          {intelligence?.registry_history[0] ? <KeyValueList>
            <KeyValue label="Σκοπός" value={intelligence.registry_history[0].objective} />
            <KeyValue label="Διεύθυνση" value={[intelligence.registry_history[0].address_line, intelligence.registry_history[0].city].filter(Boolean).join(", ")} />
            <KeyValue label="Τομέας e-mail" value={emailDomain(intelligence.registry_history[0].email)} />
            <KeyValue label="Ιστότοπος" value={intelligence.registry_history[0].website} />
          </KeyValueList> : <EmptyState title="Δεν υπάρχουν στοιχεία ΓΕΜΗ" />}
        </Section>
        <Section title="Συνεργασίες και κοινοπραξίες" eyebrow="Κοινές αναθέσεις">
          <PagedList items={intelligence?.consortia ?? []} label="Σελίδες συνεργασιών">{(partner) => <Link className="compact-row" href={`/companies/${partner.id}`} key={partner.id}><UsersRound size={16} /><span>{partner.canonical_name}<small>{partner.shared_contracts} κοινές συμβάσεις</small></span><strong>{formatAmount(Number(partner.observed_value ?? 0))}</strong></Link>}</PagedList>
          {intelligence && !intelligence.consortia.length ? <EmptyState title="Δεν εντοπίστηκαν συνεργασίες" /> : null}
        </Section>
      </div>

      <div className="two-column intelligence-sections">
        <Section title="Ενεργές συμβάσεις" eyebrow="Τρέχουσες συμβάσεις">
          <PagedList items={intelligence?.active_contracts ?? []} label="Σελίδες ενεργών συμβάσεων">{(contract) => <div className="compact-row" key={contract.id}><FileBadge size={16} /><span>{contract.title ?? contract.official_identifier ?? "(χωρίς τίτλο)"}<small>{contract.buyer_name ?? "Άγνωστος φορέας"} · λήξη {contract.end_date ? formatDate(contract.end_date) : "μη διαθέσιμη"}</small></span><strong>{formatAmount(contract.amount_net === null ? null : Number(contract.amount_net))}</strong>{contract.official_url || contract.document_url ? <a className="icon-button" href={contract.official_url ?? contract.document_url ?? "#"} target="_blank" rel="noreferrer" title="Επίσημη εγγραφή"><ExternalLink size={14} /></a> : null}</div>}</PagedList>
          {intelligence && !intelligence.active_contracts.length ? <EmptyState title="Δεν υπάρχουν ενεργές συμβάσεις" /> : null}
        </Section>
        <Section title="Συμμετοχή σε χρηματοδότηση" eyebrow="Από το ΑΝΑΠΤΥΞΗ">
          <PagedList items={intelligence?.funding_participation ?? []} label="Σελίδες χρηματοδοτούμενων έργων">{(project) => <div className="compact-row" key={project.id}><Landmark size={16} /><span>{project.title}<small>{project.mis_ops_code ?? "Χωρίς κωδικό ΟΠΣ"} · {project.linked_contracts > 0 ? `${project.linked_contracts} συνδεδεμένες συμβάσεις` : project.participation_methods.includes("ANAPTYXI_AFM_QUERY") ? "Επιβεβαιωμένη συμμετοχή ΑΝΑΠΤΥΞΗ" : "Σύνδεση χρηματοδότησης"}</small></span><strong>{formatAmount(project.budget === null ? null : Number(project.budget))}</strong></div>}</PagedList>
          {intelligence && !intelligence.funding_participation.length ? <EmptyState title="Δεν υπάρχουν συνδεδεμένα έργα" /> : null}
        </Section>
      </div>

      <DataDetails>
        <KeyValueList><KeyValue label="Κωδικός εγγραφής" value={company.id} /></KeyValueList>
        <h3>Ιστορικό πηγών</h3>
        <div className="compact-list source-history-list">{intelligence?.source_history.map((source, index) => {
          const content = <><History size={16} /><span>{codeLabel(source.source_system)} · {codeLabel(source.resource_type)}<small>{source.source_native_id ?? "χωρίς αναγνωριστικό"} · {new Intl.DateTimeFormat("el-GR", { dateStyle: "medium", timeStyle: "short" }).format(new Date(source.fetched_at))}</small></span><Badge>{source.attribution_text}</Badge></>;
          return source.official_url
            ? <a className="compact-row" href={source.official_url} target="_blank" rel="noreferrer" key={`${source.source_system}-${source.source_native_id}-${index}`}>{content}</a>
            : <div className="compact-row" key={`${source.source_system}-${source.source_native_id}-${index}`}>{content}</div>;
        })}</div>
        {intelligence && !intelligence.source_history.length ? <EmptyState title="Δεν υπάρχει ιστορικό πηγών" /> : null}
      </DataDetails>

      <div className="two-column">
        <Section title="Στοιχεία">
          <KeyValueList>
            <KeyValue label="Όνομα" value={company.name} />
            <KeyValue label="ΑΦΜ" value={company.vat} />
            <KeyValue label="Νομική μορφή" value={company.legal_form} />
            <KeyValue label="Κατάσταση" value={codeLabel(company.company_status)} />
          </KeyValueList>
        </Section>

        <Section title="Συμβάσεις">
          {contractsQuery.query.isLoading && <LoadingState label="Φόρτωση συμβάσεων" />}
          {contractsQuery.query.isError && <ErrorState error={contractsQuery.query.error} />}
          {contractPage && contractPage.contracts.length > 0 && (
            <div className="compact-list" aria-busy={contractsQuery.query.isFetching}>
              {contractPage.contracts.map((contract) => {
                const identifier = contract.identifiers.ADAM?.[0] ?? contract.identifiers.ADA?.[0];
                const href = contract.process_id
                  ? `/processes/${contract.process_id}`
                  : identifier
                    ? `/contracts/${encodeURIComponent(identifier)}`
                    : null;
                const row = (
                  <>
                    <Building2 size={16} aria-hidden="true" />
                    <span>
                      {contract.title ?? "(χωρίς τίτλο)"}
                      <small>{[codeLabel(contract.act_type), contract.event_date ? formatDate(contract.event_date) : null, contract.buyer?.name].filter(Boolean).join(" · ")}</small>
                    </span>
                    <strong>{formatAmount(contract.amounts.net ?? contract.amounts.gross, contract.amounts.currency)}</strong>
                  </>
                );

                return href ? (
                  <Link key={contract.id} href={href} className="compact-row">
                    {row}
                  </Link>
                ) : (
                  <div key={contract.id} className="compact-row">
                    {row}
                  </div>
                );
              })}
            </div>
          )}
          {contractPage && (
            <Pager
              label="Σελίδες συμβάσεων"
              offset={contractPage.offset}
              limit={contractPage.limit}
              total={contractPage.total}
              busy={contractsQuery.query.isFetching}
              onChange={setContractsOffset}
            />
          )}
          {contractPage?.contracts.length === 0 && <EmptyState title="Δεν βρέθηκαν συμβάσεις" />}
        </Section>
      </div>
    </div>
  );
}
