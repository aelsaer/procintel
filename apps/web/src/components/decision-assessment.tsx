"use client";
import type { AuxiliaryDraft } from "./decision-desk";
import { athensInstant, bidLabel } from "@/lib/bid-display";
import { useState, useEffect } from "react";
import { apiFetch } from "@/lib/api";
import { VerdictLabel } from "./tender-verdict";
import type { VerdictValue } from "@/lib/api";
import styles from "./decision-desk.module.css";

type Advice = {
  eligibility: string;
  feasibility: string;
  action: VerdictValue | "SUBMITTED";
  reason: string;
  steps: string[];
  eligible_terms: number;
  mandatory_terms: number;
  compared: number;
  as_of: string | null;
  dimensions: {
    eligibility: string;
    market: string;
    competition: string;
    technical: { score: number | null; weight: number; failed: string[] };
    financial: { payment: string; economics: { profit: number; break_even_pct: number | null } | null };
    relationships: { subjects_in_journal: number; events: number };
  };
};

export function Assessment({ url, lot, values, update }: { url: string; lot: string } & AuxiliaryDraft) {
  const [data, setData] = useState<Advice>();
  const [error, setError] = useState("");
  const [assigned, setAssigned] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const d = data?.dimensions;
  useEffect(() => {
    let active = true;
    apiFetch<Advice>(url + "/assessment?lot=" + encodeURIComponent(lot))
      .then((result) => {
        if (active) setData(result);
      })
      .catch((e) => {
        if (active) setError(String(e));
      });
    return () => {
      active = false;
    };
  }, [url, lot]);
  return (
    <article>
      <button
        className="button button-primary"
        type="button"
        disabled={busy}
        onClick={async () => {
          setError("");
          setBusy(true);
          try {
            setData(await apiFetch<Advice>(url + "/assessment?lot=" + encodeURIComponent(lot)));
          } catch (e) {
            setData(undefined);
            setError(String(e));
          } finally {
            setBusy(false);
          }
        }}
      >
        Υπολογισμός απόφασης τμήματος
      </button>
      {error && <p role="alert">{error}</p>}
      {data && d && (
        <>
          <p>
            {data.action === "SUBMITTED" ? "Υποβλήθηκε" : <VerdictLabel verdict={data.action} />} ·{" "}
            {data.mandatory_terms
              ? data.eligible_terms + "/" + data.mandatory_terms + " όροι"
              : "Δεν έχουν ελεγχθεί οι όροι"}{" "}
            · {data.compared} συγκρίσεις · {data.as_of}
          </p>
          <p>{data.reason}</p>
          <details>
            <summary>
              Επιλεξιμότητα · {bidLabel(data.eligibility)} · Εφικτότητα · {bidLabel(data.feasibility)}
            </summary>
            <ol>
              <li>Όροι · {d.eligibility}</li>
              <li>
                Τεχνική επίδοση · {d.technical.score ?? "—"}/100 · βάρη {d.technical.weight}% ·{" "}
                {d.technical.failed.join(", ")}
              </li>
              <li>Πρόσβαση στην αγορά · {d.market}</li>
              <li>Ανταγωνισμός · {d.competition}</li>
              <li>
                Οικονομικά · κέρδος εκτέλεσης {d.financial.economics?.profit ?? "—"} € · όριο κάλυψης{" "}
                {d.financial.economics?.break_even_pct ?? "—"}% · {d.financial.payment}
              </li>
              <li>
                Δίκτυο · {d.relationships.subjects_in_journal} πρόσωπα στο ιστορικό του τμήματος ·{" "}
                {d.relationships.events} γεγονότα. Δεν επηρεάζουν την πρόβλεψη.
              </li>
            </ol>
          </details>
          {data.steps.map((step) => (
            <div key={step}>{step}</div>
          ))}
          {data.steps.length > 0 && data.action !== "SUBMITTED" && (
            <form
              className={styles.grid}
              onSubmit={async (event) => {
                event.preventDefault();
                const form = new FormData(event.currentTarget);
                const step = String(form.get("step"));
                setError("");
                setBusy(true);
                try {
                  await apiFetch(url + "/follow-up", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ lot, step, due_at: athensInstant(String(form.get("due"))) }),
                  });
                  update();
                  setAssigned((old) => [...old, step]);
                } catch (e) {
                  setError(String(e));
                } finally {
                  setBusy(false);
                }
              }}
            >
              <label>
                Επόμενη ενέργεια
                <select
                  name="step"
                  required
                  value={values.step ?? ""}
                  onChange={(e) => update({ ...values, step: e.target.value })}
                >
                  <option value="">Επιλογή</option>
                  {data.steps.map((step) => (
                    <option disabled={assigned.includes(step)} key={step}>
                      {step}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Προθεσμία · ώρα Ελλάδας
                <input
                  name="due"
                  required
                  type="datetime-local"
                  value={values.due ?? ""}
                  onChange={(e) => update({ ...values, due: e.target.value })}
                />
              </label>
              <button disabled={busy}>Ανάθεση σε εμένα</button>
            </form>
          )}
          {assigned.length > 0 && <small>Δημιουργήθηκαν {assigned.length} εργασίες στην προσφορά.</small>}
        </>
      )}
    </article>
  );
}
