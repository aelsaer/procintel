"use client";
import type { AuxiliaryDraft } from "./decision-desk";
import { bidLabel, goToControl, lotName } from "@/lib/bid-display";
import { useRef, useState } from "react";
import { apiFetch, downloadApiFile } from "@/lib/api";
import styles from "./decision-desk.module.css";

const controls = {
  TERMS: "Πληρότητα όρων, αλλαγές και επιλεξιμότητα",
  ANNEXES: "Παραρτήματα και δικαιολογητικά",
  SIGNATURES: "Υπογραφές και εξουσιοδοτήσεις",
  ESPD: "ΕΕΕΣ",
  CLARIFICATIONS: "Εκκρεμείς διευκρινίσεις",
  PRICE: "Συμφωνία οικονομικής προσφοράς και τμήματος",
};
type Report = {
  revision: string;
  blockers: string[];
  pending: string[];
  ready: boolean;
  checks: Record<string, { status: string; note: string; source: string }>;
};

function remedy(message: string) {
  if (message.includes("BID")) return "bid-command";
  if (/συνημμένο|έγγραφο του όρου/.test(message)) return "form-BINDING";
  if (/πίνακας απαιτήσεων/.test(message)) return "bid-requirements";
  if (/ενότητα|παραπομπή/.test(message)) return "bid-proposal";
  if (/τεκμηρίωσης|όρου/.test(message)) return "form-REVIEW";
  if (/πρόσκλησ|συμφωνία πλαίσιο/.test(message)) return "form-ACCESS";
  if (/απόφαση|επιλογή σεναρίου/.test(message)) return "form-PURSUIT";
  if (/τιμ|σενάριο|κόστος/.test(message))
    return document.getElementById("form-SCENARIO") ? "form-SCENARIO" : "costs";
  return "coverage";
}
export function Preflight({
  url,
  lot,
  revision,
  values,
  update,
}: { url: string; lot: string; revision: string } & AuxiliaryDraft) {
  const checkChoice = useRef<HTMLSelectElement>(null);
  const [saved, setSaved] = useState(0);
  const [checked, setChecked] = useState("");
  const [report, setReport] = useState<Report>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const query = "?lot=" + encodeURIComponent(lot);
  async function check(form?: HTMLFormElement) {
    setBusy(true);
    setError("");
    try {
      if (form && report) {
        const inputs = new FormData(form);
        if (!inputs.get("checked_net")) inputs.delete("checked_net");
        const body = { ...Object.fromEntries(inputs), kind: "CONTROL", revision: report.revision, lot };
        await apiFetch(url, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        update();
        setSaved((s) => s + 1);
      }
      setReport(await apiFetch<Report>(url + "/preflight" + query));
      setChecked(revision);
    } catch (e) {
      setError(String(e));
      setChecked("");
    } finally {
      setBusy(false);
    }
  }
  return (
    <details id="preflight">
      <summary>Τελικός έλεγχος φακέλου{Object.keys(values).length > 0 && " · Πρόχειρο"}</summary>
      <p>
        Εσωτερικό αντίγραφο με πρόταση και πρακτικό ελέγχου. Επισυνάψτε τα πρωτότυπα, υπογράψτε και υποβάλετε στην
        επίσημη πλατφόρμα. Οι επιβεβαιώσεις αφορούν τη συγκεκριμένη έκδοση.
      </p>
      <button className="button" disabled={busy} onClick={() => void check()}>
        Ανανέωση ελέγχου
      </button>
      {error && <p role="alert">{error}</p>}
      {report && (
        <>
          {checked !== revision && <p role="alert">Τα στοιχεία άλλαξαν. Ανανεώστε τον έλεγχο.</p>}
          <ul>
            {report.blockers.map((b, i) => (
              <li key={i}>
                <button type="button" className={styles.remedy} onClick={() => goToControl(remedy(b))}>
                  {b.replace("BID", "συμμετοχής")}
                </button>
              </li>
            ))}
          </ul>
          {Object.entries(controls).map(([k, v]) => (
            <div key={k}>
              <button
                type="button"
                className={styles.remedy}
                onClick={() => {
                  update({ ...values, check: k });
                  checkChoice.current?.focus();
                }}
              >
                {v}
              </button>{" "}
              · {report.pending.includes(k) ? "Σε εκκρεμότητα" : bidLabel(report.checks[k]?.status)} ·{" "}
              {report.checks[k]?.note}
            </div>
          ))}
          <form
            key={saved}
            className={styles.grid}
            onChange={(e) =>
              update(Object.fromEntries(Array.from(new FormData(e.currentTarget)).map(([k, v]) => [k, String(v)])))
            }
            onSubmit={(e) => {
              e.preventDefault();
              void check(e.currentTarget);
            }}
          >
            <label>
              Έλεγχος
              <select
                required
                ref={checkChoice}
                name="check"
                value={values.check ?? ""}
                onChange={(event) => update({ ...values, check: event.target.value })}
              >
                <option value="">Επιλογή</option>
                {Object.entries(controls).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Αξιολόγηση
              <select name="status" defaultValue={values.status ?? "BLOCKED"}>
                {["BLOCKED", "CONFIRMED", "NOT_APPLICABLE"].map((code) => (
                  <option key={code} value={code}>
                    {bidLabel(code)}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Για οικονομικό έλεγχο · τιμή φακέλου χωρίς ΦΠΑ (€)
              <input type="number" step="0.01" name="checked_net" defaultValue={values.checked_net ?? ""} />
            </label>
            <label>
              Σημείωση / κατάλογος εγγράφων
              <input required name="note" defaultValue={values.note ?? ""} maxLength={500} />
            </label>
            <label>
              Παραπομπή
              <input required name="source" defaultValue={values.source ?? ""} maxLength={500} />
            </label>
            <button disabled={busy || checked !== revision}>Καταχώριση ελέγχου · {lotName(lot)}</button>
          </form>
          {report.ready && checked === revision && (
            <button
              className="button"
              disabled={busy}
              onClick={() =>
                void downloadApiFile(
                  url + "/review.zip" + query + "&revision=" + report.revision,
                  "review.zip",
                ).catch((e) => setError(e.message))
              }
            >
              Λήψη εσωτερικού φακέλου
            </button>
          )}
        </>
      )}
    </details>
  );
}
