"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import { useCustom } from "@refinedev/core";
import { Archive, Check, ClipboardList, Loader2, Plus, RefreshCw } from "lucide-react";
import { Badge, getErrorMessage } from "@/components/procurement-ui";
import {
  apiFetch,
  type CompanyFact,
  type CompanyFactCategory,
  type CompanyFactsRegister,
  type FactMatch,
} from "@/lib/api";
import { externalHref, formatAmount, formatDate } from "@/lib/format";

const CATEGORY_LABEL: Record<CompanyFactCategory, string> = {
  REGISTRATION: "Εγγραφή σε μητρώο",
  TURNOVER: "Κύκλος εργασιών",
  CERTIFICATE: "Πιστοποιήσεις",
  GUARANTEE: "Όριο εγγυητικών επιστολών",
  INSURANCE: "Ασφάλιση",
  REFERENCE: "Έργα και συμβάσεις",
  STAFF: "Προσωπικό",
  EQUIPMENT: "Εξοπλισμός",
  DECLARATION: "Δηλώσεις",
  OTHER: "Άλλα",
};
const CATEGORIES = Object.keys(CATEGORY_LABEL) as CompanyFactCategory[];
const SOURCE_LABEL: Record<CompanyFact["source"], string> = {
  MANUAL: "Καταχώριση",
  GEMI_REGISTRY: "ΓΕΜΗ",
  GEMI_FINANCIALS: "Ισολογισμός στο ΓΕΜΗ",
  KHMDHS_CONTRACT: "ΚΗΜΔΗΣ",
  CERTIFICATE_LIBRARY: "Βιβλιοθήκη πιστοποιητικών",
};
// The checks compare these with the tender's threshold.
const NEEDS_AMOUNT = new Set<CompanyFactCategory>(["TURNOVER", "GUARANTEE", "INSURANCE"]);
const PLACEHOLDER: Partial<Record<CompanyFactCategory, { title: string; value: string }>> = {
  CERTIFICATE: { title: "π.χ. ISO 27001:2022", value: "π.χ. φορέας πιστοποίησης, αριθμός, πεδίο" },
  REFERENCE: { title: "π.χ. ERP για τον Δήμο Χ", value: "π.χ. οικονομική διαχείριση ΟΤΑ, Δήμος Χ" },
  // A role is enough; the register needs no names.
  STAFF: { title: "π.χ. Υπεύθυνος έργου Α (χωρίς όνομα)", value: "π.χ. ΠΕ Πληροφορικής, MSc, PMP" },
};

/** "1.234.567,89", "250.000" or "1234567.89" as a number string the API accepts, or null. */
export function amount(text: string): string | null {
  let value = text.trim().replace(/[\s€]/g, "");
  if (!value) return null;
  if (/,\d{1,2}$/.test(value)) value = value.replace(/\./g, "").replace(",", ".");
  else if (/\.\d{1,2}$/.test(value)) value = value.replace(/,/g, "");
  else value = value.replace(/[.,]/g, "");
  return /^\d+(\.\d{1,2})?$/.test(value) ? value : null;
}

function post<T>(path: string, body?: unknown): Promise<T> {
  return apiFetch<T>(`/v1/company-facts${path}`, {
    method: "POST",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

function today(): string {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60_000).toISOString().slice(0, 10);
}

function grouped(facts: CompanyFact[]): [CompanyFactCategory, CompanyFact[]][] {
  return CATEGORIES.map((category) => [category, facts.filter((fact) => fact.category === category)] as [
    CompanyFactCategory,
    CompanyFact[],
  ]).filter(([, items]) => items.length > 0);
}

function FactLine({ fact }: { fact: CompanyFact }) {
  const link = externalHref(fact.source_url);
  const money = fact.amount_eur == null ? null : formatAmount(Number(fact.amount_eur));
  const dates = [
    fact.category === "TURNOVER" ? null : `από ${formatDate(fact.valid_from)}`,
    fact.expires ? `λήγει ${formatDate(fact.expires)}` : null,
    fact.completed_on ? `ολοκληρώθηκε ${formatDate(fact.completed_on)}` : null,
    fact.role ? `ρόλος: ${fact.role}` : null,
    fact.share_pct == null ? null : `μερίδιο ${fact.share_pct}%`,
    fact.public_client ? "δημόσιος φορέας" : null,
    fact.experience_years == null ? null : `${fact.experience_years} έτη εμπειρίας`,
  ].filter(Boolean);
  return (
    <div className="fact-line">
      <strong>{fact.title}</strong>
      <span>{fact.value}</span>
      <small>
        {SOURCE_LABEL[fact.source]}
        {money && fact.category !== "TURNOVER" ? ` · ${money}` : ""}
        {dates.length > 0 ? ` · ${dates.join(" · ")}` : ""}
        {link && (
          <>
            {" · "}
            <a href={link} target="_blank" rel="noreferrer">πηγή</a>
          </>
        )}
      </small>
    </div>
  );
}

function ReferenceDetails({ fact, onConfirm, busy }: {
  fact: CompanyFact;
  onConfirm: (seq: number, extra: Record<string, string>) => void;
  busy: boolean;
}) {
  return (
    <details className="fact-extra">
      <summary>Με ημερομηνία ολοκλήρωσης, ρόλο και μερίδιο</summary>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          const form = new FormData(event.currentTarget);
          const extra: Record<string, string> = {};
          for (const key of ["completed_on", "role"]) {
            const value = String(form.get(key) ?? "").trim();
            if (value) extra[key] = value;
          }
          const share = amount(String(form.get("share_pct") ?? ""));
          if (share) extra.share_pct = share;
          onConfirm(fact.seq, extra);
        }}
      >
        <label className="field-control">
          <span>Ολοκλήρωση (παραλαβή)</span>
          <input type="date" name="completed_on" max={today()} />
        </label>
        <label className="field-control">
          <span>Ρόλος της εταιρείας</span>
          <input name="role" maxLength={500} defaultValue={fact.role ?? ""} placeholder="π.χ. ανάδοχος, μέλος ένωσης" />
        </label>
        <label className="field-control">
          <span>Μερίδιο σε ένωση (%)</span>
          <input name="share_pct" inputMode="decimal" placeholder="π.χ. 40" />
        </label>
        <button className="button button-secondary" type="submit" disabled={busy}>
          <Check size={15} aria-hidden="true" /> Επιβεβαίωση
        </button>
      </form>
    </details>
  );
}

function AddFact({ onSaved, busy, setBusy }: { onSaved: () => void; busy: boolean; setBusy: (busy: boolean) => void }) {
  const [category, setCategory] = useState<CompanyFactCategory>("CERTIFICATE");
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const formElement = event.currentTarget;
    const form = new FormData(formElement);
    const text = (key: string) => String(form.get(key) ?? "").trim();
    const money = amount(text("amount_eur"));
    if (NEEDS_AMOUNT.has(category) && money === null) {
      setError("Δηλώστε το ποσό σε ευρώ, π.χ. 250.000,00.");
      return;
    }
    const share = amount(text("share_pct"));
    if (text("share_pct") && share === null) {
      setError("Δηλώστε το μερίδιο ως αριθμό, π.χ. 40.");
      return;
    }
    const body: Record<string, unknown> = {
      category,
      title: text("title"),
      value: text("value"),
      valid_from: text("valid_from") || today(),
      expires: text("expires") || null,
      amount_eur: money,
      period_year: text("period_year") ? Number(text("period_year")) : null,
      source_url: text("source_url") || null,
    };
    if (category === "REFERENCE") {
      body.completed_on = text("completed_on") || null;
      body.role = text("role") || null;
      body.share_pct = share;
      body.public_client = form.get("public_client") === "on";
    }
    if (category === "STAFF") {
      body.role = text("role") || null;
      body.experience_years = text("experience_years") ? Number(text("experience_years")) : null;
    }
    setBusy(true);
    setError(null);
    try {
      await apiFetch("/v1/company-facts", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      formElement.reset();
      onSaved();
    } catch (failure) {
      setError(getErrorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="fact-add">
      <summary><Plus size={15} aria-hidden="true" /> Προσθήκη στοιχείου</summary>
      <form onSubmit={(event) => void submit(event)}>
        <label className="field-control">
          <span>Τι είναι</span>
          <select value={category} onChange={(event) => setCategory(event.target.value as CompanyFactCategory)}>
            {CATEGORIES.map((item) => <option key={item} value={item}>{CATEGORY_LABEL[item]}</option>)}
          </select>
        </label>
        <label className="field-control">
          <span>{category === "STAFF" ? "Θέση στην ομάδα" : category === "REFERENCE" ? "Έργο" : "Τίτλος"}</span>
          <input name="title" required maxLength={500} placeholder={PLACEHOLDER[category]?.title ?? ""} />
        </label>
        <label className="field-control">
          <span>{category === "STAFF" ? "Σπουδές και πιστοποιήσεις" : category === "REFERENCE" ? "Αντικείμενο και πελάτης" : "Περιγραφή"}</span>
          <input
            name="value"
            required
            maxLength={500}
            placeholder={PLACEHOLDER[category]?.value ?? "π.χ. φορέας πιστοποίησης, αριθμός, πεδίο"}
          />
        </label>
        {category === "REFERENCE" && (
          <>
            <label className="field-control">
              <span>Αξία χωρίς ΦΠΑ</span>
              <input name="amount_eur" inputMode="decimal" placeholder="π.χ. 250.000,00" />
            </label>
            <label className="field-control">
              <span>Ολοκλήρωση (παραλαβή)</span>
              <input type="date" name="completed_on" max={today()} />
            </label>
            <label className="field-control">
              <span>Ρόλος της εταιρείας</span>
              <input name="role" maxLength={500} placeholder="π.χ. ανάδοχος, μέλος ένωσης" />
            </label>
            <label className="field-control">
              <span>Μερίδιο σε ένωση (%)</span>
              <input name="share_pct" inputMode="decimal" placeholder="κενό αν ήταν μόνη της" />
            </label>
            <label className="fact-check">
              <input type="checkbox" name="public_client" /> Πελάτης δημόσιος φορέας
            </label>
          </>
        )}
        {category === "STAFF" && (
          <>
            <label className="field-control">
              <span>Ειδικότητα</span>
              <input name="role" maxLength={500} placeholder="π.χ. μηχανικός λογισμικού" />
            </label>
            <label className="field-control">
              <span>Έτη εμπειρίας</span>
              <input name="experience_years" type="number" min={0} max={70} />
            </label>
          </>
        )}
        {NEEDS_AMOUNT.has(category) && (
          <label className="field-control">
            <span>Ποσό σε ευρώ</span>
            <input name="amount_eur" inputMode="decimal" required placeholder="π.χ. 250.000,00" />
          </label>
        )}
        {category === "TURNOVER" && (
          <label className="field-control">
            <span>Χρήση (έτος)</span>
            <input name="period_year" type="number" min={1990} max={2100} required />
          </label>
        )}
        <label className="field-control">
          <span>Ισχύει από</span>
          <input name="valid_from" type="date" defaultValue={today()} />
        </label>
        <label className="field-control">
          <span>{category === "STAFF" ? "Διαθέσιμος έως (αν το ξέρετε)" : "Λήγει (αν λήγει)"}</span>
          <input name="expires" type="date" />
        </label>
        <label className="field-control">
          <span>Σύνδεσμος πηγής (προαιρετικά)</span>
          <input name="source_url" type="url" maxLength={2000} placeholder="https://…" />
        </label>
        <button className="button button-primary" type="submit" disabled={busy}>
          {busy ? <Loader2 className="spin" size={15} aria-hidden="true" /> : <Plus size={15} aria-hidden="true" />} Αποθήκευση
        </button>
        {error && <p className="reading-error" role="alert">{error}</p>}
      </form>
    </details>
  );
}

function Matches({ facts, busy, onRetire }: {
  facts: CompanyFact[];
  busy: boolean;
  onRetire: (seq: number) => void;
}) {
  const matches = useCustom<FactMatch[]>({
    url: "/v1/company-facts/matches",
    method: "get",
    queryOptions: { retry: 0 },
  });
  const rows = matches.query.isSuccess ? matches.result.data : [];
  if (rows.length === 0) return null;
  const titles = new Map(facts.map((fact) => [fact.seq, fact.title]));
  return (
    <section className="fact-group" aria-label="Επιλογές για όρους εμπειρίας και ομάδας έργου">
      <h3>Τι καλύπτει όρους εμπειρίας και ομάδας έργου</h3>
      <ul className="fact-category">
        {rows.map((match) => (
          <li key={match.seq} className="fact-item is-confirmed">
            <div className="fact-line">
              <strong>{match.requirement.length > 160 ? `${match.requirement.slice(0, 159)}…` : match.requirement}</strong>
              <span>{match.facts.map((seq) => titles.get(seq) ?? `#${seq}`).join(" · ")}</span>
              <small>
                {match.kind === "STAFF" ? "Ομάδα έργου" : "Εμπειρία"} · επιλέχθηκε {formatDate(match.confirmed_at)}
                {match.tender_title ? ` στο «${match.tender_title}»` : ""}· ισχύει και για τον ίδιο όρο σε άλλους
                διαγωνισμούς
              </small>
            </div>
            <div className="fact-actions">
              <button
                className="button button-ghost"
                type="button"
                disabled={busy}
                onClick={() => {
                  onRetire(match.seq);
                  void matches.query.refetch();
                }}
              >
                <Archive size={15} aria-hidden="true" /> Ανάκληση
              </button>
            </div>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** The company facts register: what the company has, confirmed once, for the checks of every tender. */
export function CompanyFacts({ afm }: { afm: string }) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const suggested = useRef<string | null>(null);
  const register = useCustom<CompanyFactsRegister>({
    url: "/v1/company-facts",
    method: "get",
    // The register belongs to the saved ΑΦΜ: a new one loads its own.
    config: { query: { afm } },
    queryOptions: { retry: 0, enabled: Boolean(afm) },
  });
  const data = register.query.isSuccess ? register.result.data : undefined;
  const refetch = register.query.refetch;

  async function run<T>(action: () => Promise<T>, done: string | ((result: T) => string)) {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const result = await action();
      setMessage(typeof done === "string" ? done : done(result));
      await refetch();
    } catch (failure) {
      setError(getErrorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  const rescored = "Αποθηκεύτηκε. Οι ευκαιρίες σας ξαναελέγχονται με τα νέα στοιχεία· παίρνει μερικά λεπτά.";

  // An empty register asks the public records once per company.
  useEffect(() => {
    if (!data || data.facts.length > 0 || suggested.current === data.company_afm) return;
    suggested.current = data.company_afm;
    post("/suggest").then(() => refetch()).catch(() => undefined);
  }, [data, refetch]);

  const suggestions = data?.facts.filter((fact) => fact.status === "SUGGESTED") ?? [];
  const confirmed = data?.facts.filter((fact) => fact.status === "CONFIRMED") ?? [];

  let body;
  if (!afm) {
    body = <p className="reading-wait">Συμπληρώστε και αποθηκεύστε το ΑΦΜ της εταιρείας για να φέρουμε τα στοιχεία της.</p>;
  } else if (register.query.isLoading) {
    body = <p className="reading-wait">Φορτώνουμε…</p>;
  } else if (register.query.isError || !data) {
    body = <p className="reading-wait">{getErrorMessage(register.query.error) || "Τα στοιχεία δεν είναι διαθέσιμα."}</p>;
  } else {
    body = (
      <>
        <p className="reading-summary">
          {data.confirmed === 0 ? "Κανένα επιβεβαιωμένο στοιχείο ακόμη." : `${data.confirmed} επιβεβαιωμένα στοιχεία.`}
          {data.suggested > 0 && ` ${data.suggested} προτάσεις από δημόσιες πηγές περιμένουν τον έλεγχό σας.`}
        </p>
        {suggestions.length > 0 && (
          <section className="fact-group" aria-label="Προτάσεις">
            <h3>Προτάσεις από ΓΕΜΗ, ΚΗΜΔΗΣ και τη βιβλιοθήκη πιστοποιητικών</h3>
            {grouped(suggestions).map(([category, items]) => (
              <div key={category} className="fact-category">
                <div className="fact-category-head">
                  <h4>{CATEGORY_LABEL[category]}</h4>
                  {items.length > 1 && (
                    <button
                      className="button button-secondary"
                      type="button"
                      disabled={busy}
                      onClick={() => void run(() => post("/confirm", { seqs: items.map((fact) => fact.seq) }), rescored)}
                    >
                      <Check size={15} aria-hidden="true" /> Επιβεβαίωση όλων ({items.length})
                    </button>
                  )}
                </div>
                <ul>
                  {items.map((fact) => (
                    <li key={fact.seq} className="fact-item is-suggested">
                      <FactLine fact={fact} />
                      <div className="fact-actions">
                        <button
                          className="button button-secondary"
                          type="button"
                          disabled={busy}
                          onClick={() => void run(() => post(`/${fact.seq}/confirm`), rescored)}
                        >
                          <Check size={15} aria-hidden="true" /> Ισχύει
                        </button>
                        <button
                          className="button button-ghost"
                          type="button"
                          disabled={busy}
                          onClick={() => void run(() => post(`/${fact.seq}/retire`), "Η πρόταση απορρίφθηκε.")}
                        >
                          Δεν ισχύει
                        </button>
                      </div>
                      {fact.category === "REFERENCE" && (
                        <ReferenceDetails
                          fact={fact}
                          busy={busy}
                          onConfirm={(seq, extra) => void run(() => post(`/${seq}/confirm`, extra), rescored)}
                        />
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </section>
        )}
        {confirmed.length > 0 && (
          <section className="fact-group" aria-label="Επιβεβαιωμένα στοιχεία">
            <h3>Επιβεβαιωμένα</h3>
            {grouped(confirmed).map(([category, items]) => (
              <div key={category} className="fact-category">
                <h4>{CATEGORY_LABEL[category]}</h4>
                <ul>
                  {items.map((fact) => (
                    <li key={fact.seq} className={`fact-item ${fact.in_force ? "is-confirmed" : "is-lapsed"}`}>
                      <FactLine fact={fact} />
                      <div className="fact-actions">
                        {!fact.in_force && <Badge tone="amber">Εκτός ισχύος σήμερα</Badge>}
                        <button
                          className="button button-ghost"
                          type="button"
                          disabled={busy}
                          onClick={() => void run(() => post(`/${fact.seq}/retire`), rescored)}
                        >
                          <Archive size={15} aria-hidden="true" /> Απόσυρση
                        </button>
                      </div>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </section>
        )}
        <Matches
          facts={data.facts}
          busy={busy}
          onRetire={(seq) => void run(() => post(`/matches/${seq}/retire`), rescored)}
        />
        <div className="fact-tools">
          <button
            className="button button-secondary"
            type="button"
            disabled={busy}
            onClick={() =>
              void run(
                () => post<{ added: number }>("/suggest"),
                ({ added }) => added === 0 ? "Τίποτα νέο στις δημόσιες πηγές." : `${added} νέες προτάσεις.`,
              )
            }
          >
            <RefreshCw size={15} aria-hidden="true" /> Νέος έλεγχος στις δημόσιες πηγές
          </button>
        </div>
        <AddFact onSaved={() => { setMessage(rescored); void refetch(); }} busy={busy} setBusy={setBusy} />
      </>
    );
  }

  return (
    <section id="company-facts" className="requirement-reading company-facts" aria-labelledby="company-facts-title">
      <header>
        <ClipboardList size={18} aria-hidden="true" />
        <h2 id="company-facts-title">Στοιχεία εταιρείας για τους όρους συμμετοχής</h2>
      </header>
      <p className="reading-footnote">
        Κύκλος εργασιών, πιστοποιήσεις, εγγραφή στο ΓΕΜΗ, όριο εγγυητικών, ασφάλιση, έργα και στελέχη, μία φορά για
        όλους τους διαγωνισμούς. Μετράνε μόνο όσα επιβεβαιώσετε· με αυτά ελέγχουμε αυτόματα τους όρους κάθε
        διακήρυξης, όπου η απάντηση είναι σαφής. Για τους όρους εμπειρίας και ομάδας έργου επιλέγετε στον διαγωνισμό
        ποια έργα ή στελέχη τους καλύπτουν· η επιλογή ισχύει και όπου ξαναβρεθεί ο ίδιος όρος.
      </p>
      {body}
      {message && <p className="reading-footnote" role="status">{message}</p>}
      {error && <p className="reading-error" role="alert">{error}</p>}
    </section>
  );
}
