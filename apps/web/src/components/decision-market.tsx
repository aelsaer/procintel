"use client";
import { useState } from "react";
import { apiFetch } from "@/lib/api";

type MarketData = {
  units?: {
    lines: {
      line_id: string;
      description: string;
      controlled_n: number;
      controlled_median: number | null;
      quantity: number;
      comparisons: { process: string; day: string; price: number; quantity: number }[];
    }[];
  };
  available: boolean;
  scope: { cpv: string; nuts: string; cutoff: string; refreshed_at: string };
  prices: { n: number; discounts: number[] | null };
  unit_summary: string;
  partners: { id: string; name: string; wins: number; local_wins: number; buyer_wins: number; example: string }[];
  field: {
    tenders_with_bidders: number;
    pairs: { winner_name: string; loser_name: string; times: number; last_process_id: string }[];
  };
};
export function Market({ url, lot }: { url: string; lot: string }) {
  const [data, setData] = useState<MarketData>();
  const [error, setError] = useState("");
  return (
    <details
      onToggle={(e) => {
        if (e.currentTarget.open && !data)
          apiFetch<MarketData>(url + "/market?lot=" + encodeURIComponent(lot))
            .then(setData)
            .catch((e) => setError(e.message));
      }}
    >
      <summary>Τιμές, ανταγωνισμός και δυνητικοί συνεργάτες</summary>
      {error ||
        (!data ? (
          "Φόρτωση…"
        ) : !data.available ? (
          "Δεν υπάρχει ακόμη αντιστοίχιση CPV."
        ) : (
          <>
            <p>
              CPV {data.scope.cpv} · {data.scope.nuts || "άγνωστη περιοχή"} · ενημέρωση{" "}
              {data.scope.refreshed_at.slice(0, 10)}
            </p>
            <p>
              Εκπτώσεις ίδιας διαδικασίας και περιοχής · διετία πριν τις {data.scope.cutoff} · {data.prices.n}{" "}
              αναθέσεις ·
              {data.prices.discounts
                ? " 25ο / διάμεσος / 75ο " + data.prices.discounts.map((n) => n.toFixed(1) + "%").join(" / ")
                : " ανεπαρκές δείγμα"}
            </p>
            <p>
              {data.unit_summary || "Χωρίς συγκρίσιμες τιμές μονάδας."} Ελέγξτε ποσότητα, προδιαγραφές και όρους
              παράδοσης.
            </p>
            {data.units?.lines.map((l) => (
              <details key={l.line_id}>
                <summary>
                  {l.description} · ποσότητα {l.quantity} · {l.controlled_n} συγκρίσεις με ίδιους όρους παράδοσης
                  και παρόμοια ποσότητα · διάμεσος {l.controlled_median ?? "—"}
                </summary>
                {l.comparisons.map((c) => (
                  <div key={c.process}>
                    {c.day} · {c.quantity} × {c.price} · <a href={"/processes/" + c.process}>Διαγωνισμός</a>
                  </div>
                ))}
              </details>
            ))}
            <p>
              Σύνολο ιστορικού με γνωστούς συμμετέχοντες · {data.field.tenders_with_bidders}. Η κάλυψη είναι μερική.
            </p>
            {data.field.pairs.map((row) => (
              <div key={row.last_process_id + row.loser_name}>
                {row.winner_name} κέρδισε έναντι {row.loser_name} · {row.times} φορές ·{" "}
                <a href={"/processes/" + row.last_process_id}>Διαγωνισμός</a>
              </div>
            ))}
            <h4>Υποψήφιοι από παλαιότερες αναθέσεις στο ίδιο CPV</h4>
            <p>Επιβεβαιώστε την κάλυψη του όρου, τη διαθεσιμότητα και τη δυνατότητα κοινής προσφοράς.</p>
            {data.partners.map((p) => (
              <article key={p.id}>
                <b>{p.name}</b> · {p.wins} αναθέσεις · {p.local_wins} στην περιοχή · {p.buyer_wins} στον φορέα
                <div>
                  <a href={"/companies/" + p.id}>Προφίλ εταιρείας</a> ·{" "}
                  <a href={"/processes/" + p.example}>Παράδειγμα</a>
                </div>
              </article>
            ))}
          </>
        ))}
    </details>
  );
}
