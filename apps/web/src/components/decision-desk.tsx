"use client";

import { useEffect, useState } from "react";
import { apiFetch, downloadApiFile } from "@/lib/api";
import { Lookup, type Selection } from "./decision-lookup";
import { athensInstant, bidLabel, deadline, goToControl, lotName } from "@/lib/bid-display";
import { Market } from "./decision-market";
import { Timeline } from "./decision-timeline";
import { Assessment } from "./decision-assessment";
import { Preflight } from "./decision-preflight";
import { Network } from "./decision-network";
import styles from "./decision-desk.module.css";

type Values = Record<string, string | number | boolean | null>;
type Entry = { seq: number; recorded_at: string; kind: string; payload: Values };
type FileRef = { id: string; title: string; sha256?: string; text_extraction_status?: string };
type Desk = {
  official: {
    lot_estimates: { lot: string; title: string; estimated_value: number | null; currency: string }[];
    acts: { id: string; kind: string; observed: string; title: string; lots: string[] }[];
    notice: string;
    closed: boolean;
    deadline: string;
    issues: string[];
    lots: string[];
    files: FileRef[];
    version: string;
  };
  scoring_sources: {
    document: string;
    page: number;
    technical_weight: number;
    price_weight: number;
    excerpt: string;
  }[];
  alternatives: {
    seq: number;
    issues: string[];
    per_hour: number;
    combined_score: number;
    partner: string;
    offer: number;
  }[];
  routes: Values[];
  awards: Values[];
  reconciliation: string;
  sections: FileRef[];
  forecast: null | {
    status: string;
    lots: number;
    processes: number;
    minimum: number;
    probability_pct: number | null;
    expected_profit?: number;
    holdout?: number;
    brier?: number;
    baseline?: number;
    windows?: Values[];
    calibration?: Values[];
  };
  technical: { weight: number; score: number | null; failed: string[] };
  terms: Values[];
  capabilities: Values[];
  company: string;
  lots: string[];
  entries: Entry[];
  portfolio: {
    submitted: number;
    resolved: number;
    won: number;
    rejected: number;
    win_pct: number | null;
    profit_per_hour: number | null;
  };
  /** Bids where the owner set aside a Skip on the odds, and how they turned out. */
  against_the_odds?: { overrides: number; submitted: number; resolved: number; won: number; win_pct: number | null };
};
type Field = [name: string, label: string, type?: string | string[], optional?: boolean];
type Form = { title: string; fields: Field[] };
const forms: Record<string, Form> = {
  ACCESS: {
    title: "Δικαίωμα συμμετοχής",
    fields: [
      ["check", "Προϋπόθεση", ["INVITATION", "FRAMEWORK", "JOINT"]],
      ["status", "Τεκμηρίωση", ["UNKNOWN", "CONFIRMED", "REFUSED"]],
    ],
  },
  BINDING: {
    title: "Αντιστοίχιση συνημμένων και ενοτήτων στο τμήμα",
    fields: [
      ["target", "Συνημμένο ή ενότητα"],
      ["status", "Χρήση στο τμήμα", ["PENDING", "INCLUDE", "EXCLUDE"]],
      ["note", "Αιτιολογία και σχετικός όρος"],
    ],
  },
  PARTICIPATION: {
    title: "Προσφορά ανταγωνιστή ή υποψήφιος συνεργάτης",
    fields: [
      ["company", "Εταιρεία"],
      [
        "role",
        "Ρόλος",
        [
          "INVITED",
          "BIDDER",
          "LOST",
          "EXCLUDED",
          "WINNER",
          "CONSORTIUM_MEMBER",
          "SUBCONTRACTOR",
          "PARTNER_CANDIDATE",
        ],
      ],
      ["price_net", "Τιμή χωρίς ΦΠΑ (€)", "number", true],
      ["rank", "Κατάταξη", "number", true],
      ["occurred", "Ημερομηνία πράξης", "date", true],
      ["page", "Σελίδα", "number", true],
      ["principal", "Κύριος ανάδοχος για υπεργολαβία", "text", true],
      ["detail", "Πρακτικό, λόγος αποκλεισμού ή κενό που καλύπτει"],
    ],
  },
  CRITERION: {
    title: "Κριτήριο τεχνικής αξιολόγησης · κλίμακα 0–100",
    fields: [
      ["title", "Κριτήριο (ίδιο όνομα για αλλαγή)"],
      ["weight", "Δημοσιευμένη βαρύτητα %", "number"],
      ["minimum", "Κατώφλι", "number"],
      ["score", "Εκτιμώμενη επίδοση", "number"],
    ],
  },
  SCENARIO: {
    title: "Σενάριο τιμής και περιθωρίου · χωρίς ΦΠΑ",
    fields: [
      ["budget_net", "Προϋπολογισμός (€)", "number"],
      ["offer_net", "Προσφορά (€)", "number"],
      ["delivery_cost", "Κόστος εκτέλεσης χωρίς συνεργάτη (€)", "number"],
      ["partner_cost", "Κόστος συνεργάτη (€)", "number"],
      ["prep_cost", "Κόστος προετοιμασίας (€)", "number"],
      ["partner", "Συνεργάτης", "text", true],
      ["other_cost", "Χρηματοδότηση και λοιπά έξοδα (€)", "number", true],
      ["hours", "Ώρες προετοιμασίας", "number", true],
      ["available_hours", "Διαθέσιμες ώρες", "number", true],
      ["formula", "Τρόπος βαθμολόγησης", ["UNVERIFIED", "PRICE_ONLY", "WEIGHTED"], true],
      ["technical_weight", "Βαρύτητα τεχνικής προσφοράς %", "number", true],
      ["lowest_offer", "Χαμηλότερη συγκρίσιμη τιμή (€)", "number", true],
      ["partner_id", "Εταιρεία συνεργάτη", "text", true],
      ["commitment", "Έγγραφη δέσμευση και διαθεσιμότητα", "text", true],
      ["family", "Κοινός κωδικός για συναφείς διαδικασίες", "text", true],
      ["assumed_win_pct", "Δική σας υπόθεση νίκης %", "number", true],
    ],
  },
  EVENT: {
    title: "Γεγονός και σύγκριση με ομοειδείς φορείς",
    fields: [
      [
        "category",
        "Είδος",
        [
          "ELECTION",
          "ADMINISTRATION",
          "APPOINTMENT",
          "TRANSFER",
          "FORMATION",
          "REGULATION",
          "FUNDING",
          "EMERGENCY",
        ],
      ],
      ["context", "Αλλαγές αγοράς και άλλες πιθανές εξηγήσεις", "text", true],
      ["title", "Δημόσιο γεγονός"],
      ["occurred", "Ημερομηνία", "date"],
      ["days", "Ημέρες ανά περίοδο (30–730)", "number"],
      ["company", "Προμηθευτής"],
    ],
  },
  LINK: {
    title: "Καταχώριση σχέσης με πηγή",
    fields: [
      ["subject_id", "Πρόσωπο ή εταιρεία από την πηγή"],
      ["subject", "Όνομα από την πηγή"],
      [
        "relation",
        "Ρόλος",
        [
          "OWNS",
          "CONTROLS",
          "DIRECTOR",
          "REPRESENTS",
          "SPECIFICATIONS",
          "EVALUATES",
          "SIGNS",
          "ACCEPTS_DELIVERY",
          "PUBLIC_OFFICE",
          "DELEGATION",
          "VOTE",
          "COMMITTEE",
          "RECUSAL",
          "PAYMENT_APPROVAL",
          "MEDIA_CONTROL",
          "OPERATING_SITE",
          "DELIVERY_PROBLEM",
          "SUBCONTRACTS",
          "BUSINESS_INTEREST",
        ],
      ],
      ["company", "Συνδεδεμένη εταιρεία", "text", true],
      ["share_pct", "Ποσοστό ιδιοκτησίας", "number", true],
      ["act", "Πράξη τεκμηρίωσης", "text", true],
      ["page", "Σελίδα", "number", true],
      ["locality", "Περιοχή δραστηριότητας", "text", true],
      ["start", "Έναρξη", "date"],
      ["end", "Λήξη", "date", true],
      ["state", "Τεκμηρίωση", ["CANDIDATE", "DOCUMENTED", "RETRACTED"]],
    ],
  },
  CAPABILITY: {
    title: "Τεκμήριο εταιρείας · νέο ή ανανέωση με ίδιο τίτλο",
    fields: [
      [
        "category",
        "Κατηγορία",
        [
          "CERTIFICATE",
          "TURNOVER",
          "STAFF",
          "REFERENCE",
          "GUARANTEE",
          "INSURANCE",
          "REGISTRATION",
          "EQUIPMENT",
          "DECLARATION",
          "OTHER",
        ],
      ],
      ["amount_eur", "Τεκμηριωμένο ποσό (€)", "number", true],
      ["period_year", "Οικονομικό έτος", "number", true],
      ["available_hours", "Διαθέσιμες ώρες", "number", true],
      ["role", "Ρόλος έργου", "text", true],
      ["completed_on", "Οριστική παραλαβή", "date", true],
      ["partner_id", "Εταιρεία συνεργάτη εάν αφορά τρίτο", "text", true],
      ["title", "Τίτλος"],
      ["value", "Περιγραφή / ποσό και μονάδα"],
      ["valid_from", "Από", "date"],
      ["expires", "Λήξη", "date", true],
    ],
  },
  REVIEW: {
    title: "Έλεγχος υποχρεωτικού όρου",
    fields: [
      ["term", "Όρος"],
      ["status", "Έλεγχος", ["MET", "PARTIAL", "MISSING", "NOT_APPLICABLE", "UNREVIEWED"]],
      ["additional_proofs", "Πρόσθετα τεκμήρια", "text", true],
      ["minimum_eur", "Ελάχιστο ποσό όρου (€)", "number", true],
      ["basis", "Βάση ορίου", ["EACH", "AVERAGE"], true],
      ["through_year", "Τελευταίο οικονομικό έτος", "number", true],
      ["required_count", "Αριθμός τεκμηρίων ή ετών", "number", true],
      ["required_role", "Απαιτούμενος ρόλος", "text", true],
      ["hours", "Απαιτούμενες ώρες", "number", true],
      ["since", "Παραλαβή έργου από", "date", true],
      ["proof", "Τεκμήριο κάλυψης", "number", true],
      ["rationale", "Αιτιολόγηση κάλυψης"],
    ],
  },
  PURSUIT: {
    title: "Απόφαση ομάδας ή αποχή",
    fields: [
      ["choice", "Πορεία", ["BID", "NO_BID", "ABSTAIN", "REVIEW"]],
      ["scenario", "Σενάριο · προεπιλογή το τελευταίο", "number", true],
      ["rationale", "Αιτιολόγηση και αποκλίσεις από τη σύσταση"],
    ],
  },
  CORRECTION: {
    title: "Διόρθωση υποβολής ή αποτελέσματος",
    fields: [
      ["replaces", "Εγγραφή προς διόρθωση", "number"],
      ["rationale", "Αιτιολογία διόρθωσης"],
    ],
  },
  SUBMISSION: {
    title: "Καταγραφή υποβολής",
    fields: [
      ["submitted_at", "Υποβλήθηκε", "datetime-local"],
      ["price_net", "Τιμή χωρίς ΦΠΑ (€)", "number"],
      ["prep_cost", "Κόστος προσφοράς (€)", "number"],
      ["hours", "Ώρες", "number"],
      ["partner_id", "Εταιρεία συνεργάτη", "text", true],
      ["partner", "Συνεργάτης", "text", true],
      ["rationale", "Γιατί συμμετείχαμε"],
    ],
  },
  OUTCOME: {
    title: "Καταγραφή αποτελέσματος",
    fields: [
      ["decided_at", "Ημερομηνία απόφασης", "datetime-local"],
      ["result", "Έκβαση", ["WON", "LOST", "REJECTED", "CANCELLED", "WITHDRAWN"]],
      ["reason", "Αιτιολογία"],
      ["winning_net", "Τιμή νικητή χωρίς ΦΠΑ (€)", "number", true],
      ["realised_profit", "Πραγματικό κέρδος πριν το κόστος προσφοράς (€)", "number", true],
    ],
  },
};
const evidence: Field = ["source", "Πηγή / αριθμός εγγράφου ή απόδειξης"];
const show = (v: unknown) => (v == null ? "—" : String(v));
/** The register's reading of a term, when the review has not overridden it. */
const factCheck = (t: Values) => {
  const check = (t as unknown as { fact_check?: { reason?: string; action?: string | null } }).fact_check;
  return !check?.reason || t.review ? "" : [check.reason, check.action].filter(Boolean).join(" ");
};

export type LotContext = {
  active: boolean;
  lot: string;
  selectLot: (value: string) => void;
  estimate: { value: string; detail?: string };
  budgetNet?: string;
};
type Context = LotContext & { processId: string; revision: string };
type Draft = { fields: Record<string, string>; choices: Record<string, Selection | undefined> };
type Edit = (kind: string, next?: Draft) => void;
export type AuxiliaryDraft = { values: Record<string, string>; update: (values?: Record<string, string>) => void };
const empty: Draft = { fields: {}, choices: {} };

export function DecisionDesk(props: Context) {
  // Keep financial drafts in this workspace's memory only. Browser history
  // contains navigation state, never offer values or personal details.
  const [drafts, setDrafts] = useState<Map<string, Record<string, Draft>>>(() => new Map());
  const dirty = drafts.size > 0;
  useEffect(() => {
    if (!dirty) return;
    function warn(e: BeforeUnloadEvent) {
      e.preventDefault();
      e.returnValue = true;
    }
    function leaving(e: MouseEvent) {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
      const link = e.target instanceof Element ? e.target.closest("a") : null;
      if (
        !link ||
        link.target === "_blank" ||
        link.hasAttribute("download") ||
        link.pathname === location.pathname ||
        link.origin !== location.origin
      )
        return;
      if (!window.confirm("Έχετε πρόχειρα προσφοράς. Να φύγετε χωρίς αποθήκευση;")) {
        e.preventDefault();
        e.stopPropagation();
      }
    }
    window.addEventListener("beforeunload", warn);
    document.addEventListener("click", leaving, true);
    return () => {
      window.removeEventListener("beforeunload", warn);
      document.removeEventListener("click", leaving, true);
    };
  }, [dirty]);
  const edit: Edit = (kind, next) =>
    setDrafts((previous) => {
      const all = new Map(previous);
      const current = { ...all.get(props.lot) };
      if (next) current[kind] = next;
      else delete current[kind];
      if (Object.keys(current).length) all.set(props.lot, current);
      else all.delete(props.lot);
      return all;
    });
  return (
    <>
      {dirty && (
        <small className={styles.draft} role="status">
          Πρόχειρα μόνο σε αυτή τη σελίδα · {[...drafts.keys()].map(lotName).join(", ")}. Αποθηκεύστε πριν φύγετε.
        </small>
      )}
      <LotDesk key={props.lot} {...props} drafts={drafts.get(props.lot) ?? {}} edit={edit} />
    </>
  );
}

function LotDesk({
  processId,
  active,
  lot,
  selectLot,
  estimate,
  budgetNet,
  revision,
  drafts,
  edit,
}: Context & {
  drafts: Record<string, Draft>;
  edit: Edit;
}) {
  const [pending, setPending] = useState(lot);
  const [version, setVersion] = useState(0);
  const [data, setData] = useState<Desk>();
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [saveError, setSaveError] = useState("");
  const [lastKind, setLastKind] = useState("");
  const [busy, setBusy] = useState(false);
  const [loaded, setLoaded] = useState("");
  const url = "/v1/decisions/" + processId;
  function auxiliary(kind: string): AuxiliaryDraft {
    return {
      values: drafts[kind]?.fields ?? {},
      update: (fields) => edit(kind, fields ? { fields, choices: {} } : undefined),
    };
  }
  const refresh = revision + "-" + version;
  const ready = loaded === refresh;
  const changed = pending.trim() !== lot;
  useEffect(() => {
    if (!active) return;
    let current = true;
    apiFetch<Desk>(url + "?lot=" + encodeURIComponent(lot))
      .then((result) => {
        if (current) {
          setData(result);
          setLoaded(refresh);
          setError("");
        }
      })
      .catch((e) => {
        if (current) setError(String(e));
      });
    return () => {
      current = false;
    };
  }, [active, url, lot, refresh]);
  const official = data?.official;
  const lots = official?.lots ?? [];
  const invalid = lots.length > 0 && lot !== "ALL" && !lots.includes(lot);
  const disabled = busy || !ready || changed || invalid;
  const estimateLot = official?.lot_estimates?.find((x) => x.lot === lot);
  const needsLot = lots.length > 0 && lot === "ALL";
  const netDefault = lot === "ALL" && !lots.length ? budgetNet : undefined;
  const p = data?.portfolio;
  const has = (kind: string) => data?.entries.some((e) => e.kind === kind);
  const missing = data?.terms.filter((t) => t.mandatory && t.status !== "MET") ?? [];
  const remedy = !data?.terms.length
    ? ["bid-requirements", "Προσθήκη απαιτήσεων"]
    : missing.length
      ? ["form-REVIEW", "Έλεγχος όρου · " + missing[0].title]
      : !has("SCENARIO") && !has("SUBMISSION")
        ? ["form-SCENARIO", "Υπολογισμός κόστους"]
        : !has("PURSUIT")
          ? ["form-PURSUIT", "Απόφαση ομάδας"]
          : ["preflight", "Έλεγχος φακέλου"];
  function switchTo(value: string) {
    if (value && value !== lot && !busy) selectLot(value);
  }
  async function save(kind: string, body: Record<string, unknown>) {
    if (disabled) return;
    setBusy(true);
    setSaveError("");
    setError("");
    setNotice("");
    setLastKind(kind);
    try {
      await apiFetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...body, lot, kind }),
      });
      edit(kind);
      setNotice("Αποθηκεύτηκε · " + lotName(lot) + " · " + forms[kind].title);
      setVersion((v) => v + 1);
    } catch (e) {
      setSaveError(e instanceof Error ? e.message : "Αποτυχία εγγραφής");
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className={"bid-section " + styles.desk} aria-label="Απόφαση ανά τμήμα">
      <h3>Απόφαση ανά τμήμα {data && "· ΑΦΜ " + data.company}</h3>
      <form
        className={styles.grid}
        onSubmit={(e) => {
          e.preventDefault();
          switchTo(pending.trim());
        }}
      >
        <label>
          Τμήμα προσφοράς
          {lots.length ? (
            <select name="lot" value={lot} disabled={busy} onChange={(e) => switchTo(e.target.value)}>
              <option value="ALL">Σύνολο διαγωνισμού</option>
              {invalid && (
                <option value={lot} disabled>
                  Μη διαθέσιμο · {lot}
                </option>
              )}
              {lots.map((id) => (
                <option key={id} value={id}>
                  {lotName(id)}
                </option>
              ))}
            </select>
          ) : (
            <input
              list="bid-lots"
              name="lot"
              disabled={busy}
              value={pending}
              onChange={(e) => setPending(e.target.value)}
              maxLength={80}
            />
          )}
        </label>
        <datalist id="bid-lots">
          {["ALL", ...(data?.lots ?? []).filter((l) => l !== "ALL")].map((id) => (
            <option key={id} value={id}>
              {lotName(id)}
            </option>
          ))}
        </datalist>
        {!lots.length && <button disabled={busy || !changed || !pending.trim()}>Άνοιγμα τμήματος</button>}
        <button
          type="button"
          disabled={busy || changed}
          onClick={() => {
            setError("");
            setVersion((v) => v + 1);
          }}
        >
          Ανανέωση στοιχείων
        </button>
      </form>
      {changed && <p role="alert">Ανοίξτε το νέο τμήμα πριν καταχωρίσετε στοιχεία. Τα πρόχειρα διατηρούνται.</p>}
      {invalid && <p role="alert">Επιλέξτε διαθέσιμο τμήμα της τρέχουσας διακήρυξης.</p>}
      {error && (
        <p role="alert" className="form-error">
          {error}
        </p>
      )}
      {notice && (lastKind === "SUBMISSION" || lastKind === "OUTCOME") && (
        <p role="status" className={styles.success}>
          {notice}
        </p>
      )}
      {!ready && !error && <small role="status">Ενημέρωση στοιχείων…</small>}
      {data && (
        <fieldset className={styles.content} disabled={changed || invalid || !ready || busy}>
          <legend>
            {needsLot ? "Σύνολο διαγωνισμού" : lotName(lot)} ·{" "}
            {data.official.closed
              ? "Έχει ολοκληρωθεί"
              : data.official.notice
                ? "Προθεσμία · " + deadline(data.official.deadline)
                : "Χωρίς ανακοίνωση"}
          </legend>
          <div>
            Σύνολο διαγωνισμού · {estimate.value} {estimate.detail}
          </div>
          {estimateLot && (
            <div>
              {estimateLot.title} · Εκτίμηση τμήματος ·{" "}
              {estimateLot.estimated_value == null
                ? "—"
                : Number(estimateLot.estimated_value).toLocaleString("el-GR") +
                  " " +
                  (estimateLot.currency ?? "") +
                  " · άγνωστη βάση ΦΠΑ"}
            </div>
          )}
          {data.official.issues.map((issue) => (
            <p key={issue}>{issue}</p>
          ))}
          <nav className={styles.steps} aria-label="Στάδια προσφοράς">
            {!needsLot &&
              [
                ["coverage", "1. Όροι"],
                [has("SUBMISSION") ? "costs" : "form-SCENARIO", "2. Κοστολόγηση"],
                ["form-PURSUIT", "3. Απόφαση"],
                ["preflight", "4. Φάκελος"],
                ["bid-tasks", "Εργασίες"],
              ].map(([id, title]) => (
                <button type="button" key={id} onClick={() => goToControl(id)}>
                  {title}
                </button>
              ))}
          </nav>
          <div className={styles.next}>
            <strong>Επόμενο βήμα</strong>
            {lots.length > 0 && lot === "ALL" ? (
              <button
                type="button"
                onClick={() => document.querySelector<HTMLSelectElement>('select[name="lot"]')?.focus()}
              >
                Επιλογή τμήματος
              </button>
            ) : (
              <button type="button" onClick={() => goToControl(remedy[0])}>
                {remedy[1]}
              </button>
            )}
            {active && <Assessment key={loaded} url={url} lot={lot} {...auxiliary("FOLLOW_UP")} />}
          </div>
          <button
            className="button"
            type="button"
            onClick={() =>
              void downloadApiFile(
                "/v1/bid-reports/" + processId + "/pdf?lot=" + encodeURIComponent(lot),
                "report.pdf",
              ).catch((e) => setError(e.message))
            }
          >
            Αναφορά τμήματος PDF
          </button>
          <details>
            <summary>
              Πηγές και επαλήθευση · {data.official.files.length} συνημμένα · {bidLabel(data.reconciliation)}
            </summary>
            {p && (
              <p>
                Σύνολο εταιρείας · {p.submitted} υποβολές · {p.resolved} κρίθηκαν · {p.won} νίκες ({show(p.win_pct)}
                %) · {p.rejected} αποκλεισμοί · {show(p.profit_per_hour)} €/ώρα
              </p>
            )}
            {data.against_the_odds && data.against_the_odds.overrides > 0 && (
              <p>
                Παρά την εκτίμηση · {data.against_the_odds.overrides} παρακάμψεις · {data.against_the_odds.submitted}{" "}
                υποβολές · {data.against_the_odds.won} νίκες από {data.against_the_odds.resolved} (
                {show(data.against_the_odds.win_pct)}%)
              </p>
            )}
            {data.official.acts.map((a) => (
              <div key={a.id}>
                {bidLabel(a.kind)} · {a.title} · Τμήματα {a.lots.join(", ") || "—"} · καταγραφή{" "}
                {a.observed.slice(0, 10)}
              </div>
            ))}
            {data.official.files.map((f) => (
              <article key={f.id}>
                {f.title} · {bidLabel(f.text_extraction_status)}
                <details>
                  <summary>Αναγνωριστικό αρχείου</summary>
                  <code>{f.sha256}</code>
                </details>
              </article>
            ))}
            {!data.official.files.length && (
              <p>Δεν υπάρχουν συνδεδεμένα αρχεία. Ελέγξτε την πρωτότυπη διακήρυξη και τα παραρτήματα.</p>
            )}
            {data.awards.map((a, i) => (
              <div key={i}>
                {show(a.day)} · ΑΦΜ {show(a.afm)} · {show(a.id)}
              </div>
            ))}
            {data.routes.map((r) => (
              <p key={show(r.route)}>
                {bidLabel(String(r.route))} · Συμμετοχή {show(r.go_pct)}% · {r.abstained} αποχές · {r.skipped}{" "}
                απορρίψεις ομάδας · {r.won}/{r.resolved} νίκες · {show(r.profit_per_hour)} €/ώρα
              </p>
            ))}
            <label>
              Εισαγωγή αρχείου CRM με λίστα υποβολών και αποτελεσμάτων JSON
              <input
                type="file"
                accept=".json"
                onChange={async (event) => {
                  const file = event.target.files?.[0];
                  if (!file) return;
                  try {
                    const entries = JSON.parse(await file.text());
                    if (!Array.isArray(entries) || !entries.every((item) => (item.lot ?? "ALL") === lot))
                      throw new Error("Ελέγξτε τα τμήματα του αρχείου.");
                    await apiFetch(url + "/history", {
                      method: "POST",
                      headers: { "Content-Type": "application/json" },
                      body: JSON.stringify(entries),
                    });
                    setVersion((v) => v + 1);
                  } catch (e) {
                    setError(String(e));
                  }
                }}
              />
            </label>
          </details>
          {data.scoring_sources.map((h) => (
            <details key={h.document + h.page}>
              <summary>
                Πιθανή στάθμιση · τεχνική {h.technical_weight}% · τιμή {h.price_weight}%
              </summary>
              <p>
                Ελέγξτε τον τύπο στη σελ. {h.page} του {h.document} πριν επιλέξετε σενάριο.
              </p>
              <blockquote>{h.excerpt}</blockquote>
            </details>
          ))}
          <p id="costs">
            Τεχνική βαθμολογία {show(data.technical.score)}/100 · βάρη {data.technical.weight}% · αποτυχίες{" "}
            {data.technical.failed.join(", ") || "—"}
          </p>
          {data.entries
            .filter((e) => e.kind === "SCENARIO")
            .slice(-3)
            .map((e) => {
              const s = e.payload.economics as unknown as {
                profit: number;
                margin_pct: number;
                discount_pct: number;
                break_even_pct: number;
                expected_profit: number;
                blockers: string[];
              };
              return (
                <article key={e.seq}>
                  #{e.seq} · {e.payload.offer_net} € · έκπτωση {s.discount_pct}% · κέρδος εκτέλεσης {s.profit} € (
                  {s.margin_pct}%) · ελάχιστη πιθανότητα κάλυψης {show(s.break_even_pct)}% · αναμενόμενο καθαρό με
                  δική σας υπόθεση {show(s.expected_profit)} € <b>{s.blockers.join(" · ")}</b>
                </article>
              );
            })}
          {data.alternatives.map((a) => (
            <div key={a.seq}>
              #{a.seq} · {a.partner || "Αυτόνομα"} · {a.offer} € · υπόθεση {show(a.per_hour)} €/ώρα · βαθμός{" "}
              {show(a.combined_score)} · {a.issues.join(" · ")}
            </div>
          ))}
          {data.forecast && (
            <article>
              <b>
                Πιθανότητα νίκης με υποβολή ·{" "}
                {data.forecast.probability_pct == null
                  ? "δεν εκδίδεται εκτίμηση"
                  : data.forecast.probability_pct + "%"}
              </b>
              <div>
                {bidLabel(data.forecast.status)} · {data.forecast.lots} επιλέξιμα αποτελέσματα ·{" "}
                {data.forecast.processes}/{data.forecast.minimum} διαδικασίες
              </div>
              <details>
                <summary>Έλεγχος αξιοπιστίας πρόβλεψης</summary>
                <div>
                  Χρονικός έλεγχος σε {show(data.forecast.holdout)} τμήματα · Brier {show(data.forecast.brier)}{" "}
                  έναντι {show(data.forecast.baseline)} · αναμενόμενο καθαρό {show(data.forecast.expected_profit)} €
                </div>
                {data.forecast.windows?.map((w) => (
                  <div key={show(w.cutoff)}>
                    {show(w.cutoff).slice(0, 10)} · {w.n} περιπτώσεις · Brier {w.brier} / {w.baseline}
                  </div>
                ))}
                {data.forecast.calibration
                  ?.filter((b) => b.n)
                  .map((b) => (
                    <div key={show(b.lower)}>
                      Πρόβλεψη {show(b.mean)} · παρατήρηση {show(b.observed)} · διάστημα 95%{" "}
                      {show(b.observed_interval)}
                    </div>
                  ))}
              </details>
              <small>
                Καταχωρίστε το τελικό σενάριο πριν την υποβολή. Η πρόβλεψη αφορά το τελευταίο σενάριο και δεν
                παρακάμπτει τα κριτήρια συμμετοχής.
              </small>
            </article>
          )}
          <Market url={url} lot={lot} />
          <Network url={url} />
          {data.entries
            .filter((e) => e.kind === "EVENT")
            .map((e) => (
              <Timeline
                key={e.seq}
                url={url + "/events/" + e.seq}
                title={show(e.payload.occurred) + " · " + show(e.payload.title)}
              />
            ))}
          <details id="coverage">
            <summary>
              Κάλυψη απαιτήσεων ·{" "}
              {!data.terms.some((t) => t.mandatory)
                ? "Δεν έχουν ελεγχθεί οι όροι"
                : missing.length + " εκκρεμότητες"}
            </summary>
            <button type="button" className="button" onClick={() => goToControl("bid-requirements")}>
              Διαχείριση απαιτήσεων
            </button>
            {!data.terms.length && (
              <p>Προσθέστε τους όρους της διακήρυξης στις απαιτήσεις. Δεν υπάρχει ακόμη έλεγχος.</p>
            )}
            {data.terms.map((t) => (
              <article key={show(t.term)}>
                <b>
                  {show(t.title)} · {bidLabel(String(t.status))}
                </b>{" "}
                {t.expired && "Απαιτείται ανανέωση"}
                <div>
                  {t.problem} ·{" "}
                  {show((t.matching as unknown as Values).categories)
                    .split(",")
                    .map(bidLabel)
                    .join(", ")}{" "}
                  · υποψήφια τεκμήρια {show((t.matching as unknown as Values).candidates) || "—"}
                </div>
                <div>
                  {show(t.source_excerpt)} · σελ. {show(t.evidence_page)} · τεκμήριο {show(t.proof)}
                </div>
                {factCheck(t) && <div>Στοιχεία εταιρείας · {factCheck(t)}</div>}
              </article>
            ))}
            {data.capabilities.map((c) => (
              <div key={show(c.seq)}>
                #{show(c.seq)} · {show(c.title)} · {show(c.value)} · {show(c.source)} ·{" "}
                {c.valid ? "Σε ισχύ" : "Εκτός ισχύος"}
              </div>
            ))}
          </details>
          {Object.entries(forms).map(([kind, spec]) => {
            if (needsLot && !["LINK", "EVENT", "CAPABILITY"].includes(kind)) return null;
            if ((kind === "SCENARIO" || kind === "SUBMISSION") && has("SUBMISSION")) return null;
            if (kind === "OUTCOME" && (!has("SUBMISSION") || has("OUTCOME"))) return null;
            if (kind === "CORRECTION" && !has("SUBMISSION")) return null;
            return (
              <JournalForm
                key={kind}
                {...{ kind, spec, url, lot, data, netDefault, disabled, save, edit }}
                feedback={lastKind === kind ? saveError || notice : ""}
                failed={!!saveError}
                draft={drafts[kind]}
              />
            );
          })}
          {!needsLot && <Preflight url={url} lot={lot} revision={loaded} {...auxiliary("CONTROL")} />}
          <details>
            <summary>Ιστορικό ({data.entries.length})</summary>
            {[...data.entries].reverse().map((e) => (
              <article key={e.seq}>
                <b>
                  #{e.seq} · {forms[e.kind]?.title ?? bidLabel(e.kind)} · {deadline(e.recorded_at)}
                </b>
                {[...(forms[e.kind]?.fields ?? []), evidence].map(([key, title, type]) => {
                  const value = e.payload[key];
                  if (value == null) return null;
                  const label = Array.isArray(type)
                    ? bidLabel(String(value))
                    : type === "datetime-local"
                      ? deadline(String(value))
                      : show(value);
                  if (["company", "act", "principal", "partner_id", "subject_id", "term", "target"].includes(key))
                    return (
                      <details key={key}>
                        <summary>{title} · στοιχεία ταυτοποίησης</summary>
                        {label}
                      </details>
                    );
                  return (
                    <div key={key}>
                      {title} · {label}
                    </div>
                  );
                })}
              </article>
            ))}
          </details>
        </fieldset>
      )}
    </section>
  );
}

function JournalForm({
  kind,
  spec,
  url,
  lot,
  data,
  netDefault,
  disabled,
  save,
  draft,
  edit,
  feedback,
  failed,
}: {
  kind: string;
  spec: Form;
  url: string;
  lot: string;
  data: Desk;
  netDefault?: string;
  disabled: boolean;
  draft?: Draft;
  feedback: string;
  failed: boolean;
  save: (kind: string, body: Record<string, unknown>) => Promise<void>;
  edit: Edit;
}) {
  const { fields, choices } = draft ?? empty;
  const [message, setMessage] = useState("");
  const correction = data.entries.find((e) => String(e.seq) === fields.replaces);
  const replacement = kind === "CORRECTION" && correction ? forms[correction.kind] : null;
  const inputs: Field[] = [
    ...spec.fields,
    ...(replacement ? replacement.fields.map(([name, ...rest]) => ["new_" + name, ...rest] as Field) : []),
    evidence,
  ];
  function update(key: string, value: string) {
    setMessage("");
    const next = { ...fields, [key]: value };
    if (key === "replaces") {
      for (const field of Object.keys(next)) if (field.startsWith("new_")) delete next[field];
      edit(kind, { fields: next, choices: {} });
    } else edit(kind, { fields: next, choices });
  }
  function options(name: string): Array<[string, string]> | undefined {
    switch (name) {
      case "target":
        return [...data.official.files, ...data.sections].map((f) => [
          f.id,
          (f.sha256 ? "Αρχείο" : "Ενότητα") + " · " + (f.title || "Χωρίς τίτλο"),
        ]);
      case "term":
        return data.terms.map((t) => [String(t.term), String(t.title)]);
      case "act":
        return data.official.acts.map((a) => [
          a.id,
          bidLabel(a.kind) + " · " + a.title + " · " + a.observed.slice(0, 10),
        ]);
      case "proof":
      case "additional_proofs":
        return data.capabilities.map((c) => [String(c.seq), show(c.title) + " · " + show(c.source)]);
      case "scenario":
        return data.entries
          .filter((e) => e.kind === "SCENARIO")
          .map((e) => [
            String(e.seq),
            "#" + e.seq + " · " + e.payload.offer_net + " € · " + (e.payload.partner || "Αυτόνομα"),
          ]);
      case "replaces":
        return data.entries
          .filter((e) => ["SUBMISSION", "OUTCOME"].includes(e.kind))
          .map((e) => [String(e.seq), forms[e.kind].title + " · " + deadline(e.recorded_at)]);
    }
  }
  function submit() {
    if (disabled) return;
    const body: Record<string, unknown> = {};
    const corrected: Record<string, unknown> = { kind: correction?.kind, lot, source: fields.source };
    try {
      for (const [key, label, type, optional] of inputs) {
        const name = key.replace(/^new_/, "");
        const value = (choices[key]?.id ?? fields[key] ?? (key === "budget_net" ? netDefault : "") ?? "").trim();
        if (!value) {
          if (!optional) throw new Error("Συμπληρώστε το πεδίο «" + label + "».");
          continue;
        }
        const values = options(name);
        if (
          values &&
          !value.split(",").every((id) => values.some(([v]) => v === id)) &&
          !values.some(([v]) => v === value)
        )
          throw new Error("Ελέγξτε ξανά το πεδίο «" + label + "».");
        const dest = key.startsWith("new_") ? corrected : body;
        dest[name] =
          name === "additional_proofs"
            ? value.split(",").map(Number)
            : type === "datetime-local"
              ? athensInstant(value)
              : value;
      }
      if (replacement) body.replacement = corrected;
      setMessage("");
      void save(kind, body);
    } catch (e) {
      setMessage(e instanceof Error ? e.message : String(e));
    }
  }
  return (
    <details id={"form-" + kind} className={styles.form}>
      <summary>
        {spec.title}
        {draft && " · Πρόχειρο"}
      </summary>
      {kind === "SCENARIO" && <small>{lotName(lot)} · Επιβεβαιώστε την καθαρή αξία στην επίσημη διακήρυξη.</small>}
      <form
        className={styles.grid}
        onSubmit={(event) => {
          event.preventDefault();
          submit();
        }}
      >
        {inputs.map(([key, label, type, optional]) => {
          const name = key.replace(/^new_/, "");
          const value = fields[key] ?? (key === "budget_net" ? netDefault : "") ?? "";
          const title =
            (key.startsWith("new_") ? "Νέα τιμή · " : "") +
            label +
            (type === "datetime-local" ? " · ώρα Ελλάδας" : "") +
            (optional ? " (προαιρετικό)" : "");
          if (["subject_id", "company", "principal", "partner_id"].includes(name))
            return (
              <Lookup
                key={key}
                url={url}
                title={title}
                subject={name === "subject_id"}
                optional={optional}
                value={choices[key]}
                onSelect={(choice) =>
                  edit(kind, {
                    choices: { ...choices, [key]: choice },
                    fields: name === "subject_id" ? { ...fields, subject: choice?.name ?? "" } : fields,
                  })
                }
              />
            );
          const values = Array.isArray(type) ? type.map((v) => [v, bidLabel(v)]) : options(name);
          const multiple = name === "additional_proofs";
          return (
            <label key={key}>
              {title}
              {values ? (
                <select
                  required={!optional}
                  name={key}
                  multiple={multiple}
                  value={multiple ? value.split(",") : value}
                  onChange={(e) =>
                    update(
                      key,
                      multiple
                        ? Array.from(e.target.selectedOptions)
                            .map((o) => o.value)
                            .join(",")
                        : e.target.value,
                    )
                  }
                >
                  {!multiple && <option value="">{values.length ? "Επιλογή" : "Δεν υπάρχουν εγγραφές"}</option>}
                  {values.map(([id, text]) => (
                    <option key={id} value={id}>
                      {text}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  name={key}
                  type={typeof type === "string" ? type : "text"}
                  value={value}
                  onChange={(e) => update(key, e.target.value)}
                  list={name === "source" ? "sources-" + kind : undefined}
                  step={type === "number" ? "any" : undefined}
                  required={!optional}
                  maxLength={500}
                />
              )}
            </label>
          );
        })}
        <datalist id={"sources-" + kind}>
          {[...data.official.acts, ...data.official.files].map((f) => (
            <option key={f.id} value={f.title} />
          ))}
        </datalist>
        <button disabled={disabled}>
          Αποθήκευση {lot === "ALL" ? "στην ενιαία προσφορά" : "στο τμήμα " + lot}
        </button>
        {draft && (
          <button
            type="button"
            disabled={disabled}
            onClick={() => {
              if (window.confirm("Απόρριψη αυτού του πρόχειρου;")) edit(kind);
            }}
          >
            Απόρριψη πρόχειρου
          </button>
        )}
        {message && <small role="alert">{message}</small>}
        {feedback && (
          <small role={failed ? "alert" : "status"} className={failed ? "form-error" : styles.success}>
            {feedback}
          </small>
        )}
      </form>
    </details>
  );
}
