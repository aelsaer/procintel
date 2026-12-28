"use client";

import { useState } from "react";
import { useCustom } from "@refinedev/core";
import Link from "next/link";
import { Section, EmptyState, ErrorState, LoadingState } from "@/components/procurement-ui";
import { formatAmount } from "@/lib/format";
import { ScrollTable } from "@/components/scroll-table";

type Lot = { id: string; source_lot_id: string; title: string | null; cpv_codes: string[]; currency: string | null;
  estimated_value: number | null; awarded_value: number | null; suppliers: { name?: string; vatNumber?: string }[] };
type Item = { id: string; description: string; cpv_code: string | null; quantity: number | null;
  unit: string | null; unit_price: number | null; currency: string | null };
type Benchmark = { status: string; sample_size: number; median: number | null; minimum: number | null;
  maximum: number | null; currency: string; unit: string; methodology: string;
  samples: { id: string; process_id: string; unit_price: number; publication_date: string }[] };

function unitPrice(value: number | null, currency: string): string {
  return value === null ? "—" : new Intl.NumberFormat("el-GR", { style: "currency", currency, maximumFractionDigits: 6 }).format(value);
}

export function LotPrices({ processId }: { processId: string }) {
  const [lineId, setLineId] = useState<string | null>(null);
  const query = useCustom<{ lots: Lot[]; items: Item[] }>({ url: `/v1/processes/${processId}/lots-and-items`, method: "get" });
  const prices = useCustom<Benchmark>({ url: `/v1/processes/${processId}/line-items/${lineId}/benchmark`, method: "get", queryOptions: { enabled: !!lineId, retry: 1 } });
  const data = query.query.isSuccess ? query.result.data : null;
  const benchmark = prices.query.isSuccess ? prices.result.data : null;
  return <Section title="Τμήματα & τιμές μονάδας">
    {query.query.isLoading ? <LoadingState label="Φόρτωση τμημάτων" /> : null}
    {query.query.isError ? <ErrorState error={query.query.error} /> : null}
    {data?.lots.map((lot) => <article key={lot.id}>
      <strong>{lot.source_lot_id} · {lot.title}</strong>
      <p>CPV: {lot.cpv_codes.join(", ") || "—"} · Εκτίμηση: {lot.currency ? formatAmount(lot.estimated_value, lot.currency) : "—"}{lot.estimated_value!=null && " (άγνωστη βάση ΦΠΑ)"} · Ανάθεση: {lot.currency ? formatAmount(lot.awarded_value, lot.currency) : "—"}</p>
      <p>Ανάδοχοι: {lot.suppliers.map((supplier) => supplier.name || supplier.vatNumber || "—").join(", ") || "Δεν αναφέρονται ανά τμήμα"}</p>
    </article>)}
    {data?.items.length ? <ScrollTable label="Τιμές ανά είδος"><table className="data-table">
      <thead><tr><th>Είδος / CPV</th><th>Ποσότητα</th><th>Καθαρή τιμή μονάδας</th><th>Σύγκριση</th></tr></thead>
      <tbody>{data.items.map((item) => <tr key={item.id}>
        <td>{item.description}<small className="lot-cpv">{item.cpv_code && "CPV " + item.cpv_code}</small></td><td>{item.quantity == null ? "—" : Number(item.quantity).toLocaleString("el-GR", {maximumFractionDigits: 12})} {item.unit}</td>
        <td>{item.unit_price !== null && item.currency ? unitPrice(item.unit_price, item.currency) : "Μη διαθέσιμη"}</td>
        <td><button className="button button-secondary" disabled={item.unit_price === null || !item.cpv_code} onClick={() => setLineId(item.id)}>Συγκρίσιμες συμβάσεις</button></td>
      </tr>)}</tbody></table></ScrollTable> : null}
    {data && !data.lots.length && !data.items.length ? <EmptyState title="Δεν υπάρχουν αναλυτικά στοιχεία ειδών ή τμημάτων στην πηγή" /> : null}
    {lineId && prices.query.isLoading ? <LoadingState label="Σύγκριση τιμών" /> : null}
    {lineId && prices.query.isError ? <ErrorState error={prices.query.error} /> : null}
    {lineId && benchmark ? <div role="status">
      <strong>{benchmark.status === "COMPARABLE" ? `Διάμεσος: ${unitPrice(benchmark.median, benchmark.currency)} / ${benchmark.unit}` : "Δεν υπάρχουν αρκετά συγκρίσιμα δεδομένα"}</strong>
      <p>{benchmark.sample_size} ανεξάρτητες διαδικασίες. Απαιτούνται τουλάχιστον 3.</p>
      <p>Ίδια περιγραφή, CPV, μονάδα, νόμισμα και καθαρή αξία. Τελευταία σύμβαση ανά διαδικασία, εντός 2 ετών. Χωρίς προσαρμογή πληθωρισμού.</p>
      {benchmark.samples.map((sample) => <p key={sample.id}><Link href={`/processes/${sample.process_id}`}>{sample.publication_date}</Link> · {unitPrice(sample.unit_price, benchmark.currency)}</p>)}
    </div> : null}
  </Section>;
}
