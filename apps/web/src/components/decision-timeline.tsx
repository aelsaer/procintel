"use client";
import { useState } from "react";
import { apiFetch } from "@/lib/api";

type Window = {
  matched: number;
  matched_pct: number;
  own: boolean;
  after_event: boolean;
  processes: number;
  buyers: number;
  identified: number;
  valued: number;
  wins: number;
  spend_pct: number;
  dependence_pct: number;
  direct_pct: number;
  mean_days: number;
  mean_bids: number;
  with_bids: number;
  supplier_net: number;
  total_net: number;
  discount_pct: number;
};
type Comparison = {
  matched_change_pp: number | null;
  context: string;
  available: boolean;
  windows: Window[];
  scope: { cpv: string; nuts: string };
  start: string;
  pivot: string;
  until_exclusive: string;
  partial: boolean;
  relative_change_pp: number | null;
};
const n = (v: number | null) => (v == null ? "—" : Number(v).toLocaleString("el-GR", { maximumFractionDigits: 2 }));

export function Timeline({ url, title }: { url: string; title: string }) {
  const [data, setData] = useState<Comparison>();
  const [error, setError] = useState("");
  return (
    <details
      onToggle={(e) => {
        if (e.currentTarget.open && !data)
          apiFetch<Comparison>(url)
            .then(setData)
            .catch((e) => setError(e.message));
      }}
    >
      <summary>{title}</summary>
      {error ||
        (!data ? (
          "Φόρτωση…"
        ) : !data.available ? (
          "Λείπει φορέας, CPV ή περιοχή έργου."
        ) : (
          <>
            <p>
              CPV {data.scope.cpv} · {data.scope.nuts} · {data.start} έως πριν τις {data.until_exclusive}{" "}
              {data.partial && "· περίοδος σε εξέλιξη"}
            </p>
            {data.windows.map((w, i) => (
              <article key={i}>
                <b>
                  {w.own ? "Φορέας" : "Λοιποί φορείς (" + w.buyers + ")"} · {w.after_event ? "μετά" : "πριν"}
                </b>
                <div>
                  {w.wins} νίκες · γνωστοί ανάδοχοι {w.identified}/{w.processes} · γνωστή αξία {w.valued}/
                  {w.processes}
                </div>
                <div>
                  {n(w.supplier_net)} από {n(w.total_net)} € · μερίδιο {n(w.spend_pct)}% · ποσοστό παρατηρούμενων
                  δημόσιων εσόδων στο CPV {n(w.dependence_pct)}%
                </div>
                <div>
                  Ίδια διαδικασία, κοινά τρίμηνα και αξία από ½ έως 2 φορές της υπόθεσης · {w.matched} περιπτώσεις ·{" "}
                  {n(w.matched_pct)}%
                </div>
                <div>
                  Απευθείας {n(w.direct_pct)}% · μέση έκπτωση {n(w.discount_pct)}% · προθεσμία {n(w.mean_days)}{" "}
                  ημέρες · {n(w.mean_bids)} προσφορές ({w.with_bids} γνωστές περιπτώσεις)
                </div>
              </article>
            ))}
            <p>
              Μεταβολή με αντιστοίχιση · {n(data.matched_change_pp)} π.μ. · {data.context}
            </p>
            <p>
              {data.relative_change_pp == null
                ? "Ανεπαρκή στοιχεία για σύγκριση μεταβολών."
                : "Διαφορά μεταβολών μεριδίου " + n(data.relative_change_pp) + " ποσοστιαίες μονάδες."}{" "}
              Η χρονική σύμπτωση δεν τεκμηριώνει αιτιότητα. Ελέγξτε κάλυψη και εποχικότητα.
            </p>
          </>
        ))}
    </details>
  );
}
