"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useCustom } from "@refinedev/core";
import { AlertTriangle, Check, FileSearch, Loader2, RefreshCw, Undo2 } from "lucide-react";
import { viewHref } from "@/components/app-sidebar";
import { Badge, getErrorMessage } from "@/components/procurement-ui";
import { ScrollTable } from "@/components/scroll-table";
import {
  apiFetch,
  type CompanyFact,
  type CompanyFactsRegister,
  type LotPlan,
  type ReadLot,
  type ReadingRequirement,
  type RequirementReading,
  type TermCheck,
} from "@/lib/api";
import { formatAmount, formatDate } from "@/lib/format";

const KIND_LABEL: Record<ReadingRequirement["kind"], string> = {
  REGISTRATION: "Εγγραφή σε μητρώο",
  TURNOVER: "Οικονομική επάρκεια",
  EXPERIENCE: "Εμπειρία",
  STAFF: "Ομάδα έργου",
  CERTIFICATE: "Πιστοποιήσεις",
  INSURANCE: "Ασφάλιση",
  GUARANTEE: "Εγγυήσεις",
  OTHER: "Άλλοι όροι",
};
const KIND_ORDER = Object.keys(KIND_LABEL) as ReadingRequirement["kind"][];

const COMPANY_STATUS: Record<ReadingRequirement["company_status"], { label: string; tone: "green" | "amber" | "red" }> = {
  MET: { label: "Το καλύπτετε", tone: "green" },
  UNKNOWN: { label: "Επιβεβαιώστε", tone: "amber" },
  NOT_MET: { label: "Μάλλον όχι", tone: "red" },
};

type Shown = { label: string; tone: "green" | "amber" | "red" | "neutral"; css: string };

// The verdict's own status for the term. Still open: the model's view, as a hint.
const CHECK_STATUS: Record<Exclude<TermCheck["status"], "UNREVIEWED">, Shown> = {
  MET: { label: "Το καλύπτετε", tone: "green", css: "met" },
  MISSING: { label: "Δεν το καλύπτετε", tone: "red", css: "not_met" },
  PARTIAL: { label: "Εν μέρει", tone: "red", css: "not_met" },
  NOT_APPLICABLE: { label: "Δεν σας αφορά", tone: "neutral", css: "met" },
};
const OPEN_STATUS: Record<ReadingRequirement["company_status"], Shown> = {
  MET: { label: "Μάλλον ναι · επιβεβαιώστε", tone: "amber", css: "unknown" },
  UNKNOWN: { label: "Επιβεβαιώστε", tone: "amber", css: "unknown" },
  NOT_MET: { label: "Μάλλον όχι · επιβεβαιώστε", tone: "red", css: "not_met" },
};
const FACTS_HREF = `${viewHref("home")}#company-facts`;

function shown(item: ReadingRequirement): Shown {
  if (!item.check) {
    const status = COMPANY_STATUS[item.company_status];
    return { ...status, css: item.company_status.toLowerCase() };
  }
  return item.check.status === "UNREVIEWED" ? OPEN_STATUS[item.company_status] : CHECK_STATUS[item.check.status];
}

/** Still for the owner to confirm, counted as the verdict counts it. */
function isOpen(item: ReadingRequirement): boolean {
  return item.check ? item.check.status === "UNREVIEWED" : item.company_status !== "MET";
}

const PENDING = new Set(["QUEUED", "RUNNING"]);
const POLL_MS = 4_000;

function KeyFacts({ reading }: { reading: RequirementReading }) {
  const facts: [string, string | null][] = [
    ["Εγγύηση συμμετοχής", reading.participation_guarantee],
    ["Κύκλος εργασιών", reading.turnover],
    ["Ενώσεις και στήριξη σε τρίτους", reading.joint_bids],
    ["Τμήματα", reading.lots],
    ["Κριτήριο ανάθεσης", reading.award_criterion],
  ];
  const shown = facts.filter((fact): fact is [string, string] => Boolean(fact[1]));
  if (shown.length === 0) return null;
  return (
    <dl className="reading-facts">
      {shown.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

const LOT_STATUS: Record<LotPlan["combinations"][number]["status"], { label: string; tone: "green" | "amber" | "red" }> = {
  MET: { label: "Το καλύπτετε", tone: "green" },
  OPEN: { label: "Επιβεβαιώστε", tone: "amber" },
  NOT_MET: { label: "Δεν το καλύπτετε", tone: "red" },
};
// Singles, pairs, ... in that order; the rest on request.
const LOT_ROWS = 12;

function lotName(lot: ReadLot | undefined, id: string): string {
  return lot?.title ? `${id} · ${lot.title}` : id;
}

function LotRow({ combo, byId }: { combo: LotPlan["combinations"][number]; byId: Map<string, ReadLot> }) {
  const status = LOT_STATUS[combo.status];
  return (
    <tr>
      <td>{combo.lots.map((id) => lotName(byId.get(id), id)).join(" + ")}</td>
      <td>{combo.net !== null ? formatAmount(combo.net) : combo.gross !== null ? `${formatAmount(combo.gross)} με ΦΠΑ` : "—"}</td>
      <td><Badge tone={status.tone}>{status.label}</Badge></td>
      <td>{combo.reasons[0] ?? ""}</td>
    </tr>
  );
}

/** A tender in lots: which lots, alone or together, the company's confirmed facts cover. */
function LotPlanPanel({ reading }: { reading: RequirementReading }) {
  const plan = reading.lot_plan;
  const lots = reading.lot_list ?? [];
  if (!plan || lots.length < 2) return null;
  const byId = new Map(lots.map((lot) => [lot.id, lot]));
  const first = plan.combinations.slice(0, LOT_ROWS);
  const rest = plan.combinations.slice(LOT_ROWS);
  const head = (
    <thead>
      <tr><th>Τμήματα</th><th>Αξία χωρίς ΦΠΑ</th><th>Οικονομικοί όροι</th><th>Γιατί</th></tr>
    </thead>
  );
  return (
    <section className="reading-lots" aria-labelledby="reading-lots-title">
      <h3 id="reading-lots-title">Τμήματα</h3>
      <p className="reading-lots-sentence">{plan.sentence}</p>
      <ScrollTable label="Συνδυασμοί τμημάτων">
        <table className="data-table">
          {head}
          <tbody>{first.map((combo) => <LotRow key={combo.lots.join("+")} combo={combo} byId={byId} />)}</tbody>
        </table>
      </ScrollTable>
      {rest.length > 0 && (
        <details className="reading-lots-more">
          <summary>Όλοι οι συνδυασμοί ({plan.combinations.length})</summary>
          <ScrollTable label="Υπόλοιποι συνδυασμοί τμημάτων">
            <table className="data-table">
              {head}
              <tbody>{rest.map((combo) => <LotRow key={combo.lots.join("+")} combo={combo} byId={byId} />)}</tbody>
            </table>
          </ScrollTable>
        </details>
      )}
      <small className="reading-lots-note">
        Ελέγχουμε τον κύκλο εργασιών, την εγγύηση και την ασφάλιση με τα επιβεβαιωμένα στοιχεία της εταιρείας, για
        κάθε συνδυασμό τμημάτων{plan.max_lots ? ` έως ${plan.max_lots}` : ""}. Η εγγύηση και η ασφάλιση δεν
        αποκλείουν ποτέ μόνες τους: το όριο της τράπεζας μπορεί να αυξηθεί.
      </small>
    </section>
  );
}

function CheckReason({ check }: { check: TermCheck }) {
  if (check.by === "REVIEW") {
    return (
      <small className="reading-check">
        Ελέγχθηκε στην απόφαση ανά τμήμα{check.reason ? `: ${check.reason}` : "."}
      </small>
    );
  }
  if (!check.reason) return null;
  return (
    <small className="reading-check">
      {check.by === "FACTS" ? "Από τα στοιχεία της εταιρείας: " : ""}
      {check.reason}
      {check.action && <> {check.action}</>}{" "}
      {check.status !== "MET" && <Link href={FACTS_HREF}>Στοιχεία εταιρείας</Link>}
    </small>
  );
}

// Experience and staff terms are covered by projects and staff the owner picks once.
const MATCHED_KINDS = new Set(["EXPERIENCE", "STAFF"]);
const MATCH_CATEGORIES = new Set(["REFERENCE", "STAFF"]);

type Matching = {
  processId: string;
  facts: CompanyFact[] | null;
  onChanged: () => void;
};

function postJson<T>(path: string, body?: unknown): Promise<T> {
  return apiFetch<T>(path, {
    method: "POST",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

function factDetail(fact: CompanyFact): string {
  if (fact.category === "STAFF") {
    return fact.experience_years == null ? "χωρίς έτη εμπειρίας" : `${fact.experience_years} έτη εμπειρίας`;
  }
  const parts = [
    fact.completed_on ? `ολοκληρώθηκε ${formatDate(fact.completed_on)}` : "χωρίς ημερομηνία ολοκλήρωσης",
    fact.amount_eur == null ? null : formatAmount(Number(fact.amount_eur)),
    fact.share_pct == null ? null : `μερίδιο ${fact.share_pct}%`,
  ];
  return parts.filter(Boolean).join(" · ");
}

/** Pick the projects or staff that cover the term. The answer counts for every tender with the same term. */
function MatchPicker({ check, matching }: { check: TermCheck; matching: Matching }) {
  const [picked, setPicked] = useState<Set<number>>(() => new Set(check.preselected ?? []));
  const [all, setAll] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pool = (matching.facts ?? []).filter((fact) => fact.status === "CONFIRMED" && MATCH_CATEGORIES.has(fact.category));
  if (!check.term || pool.length === 0) return null;
  const likely = (check.candidates ?? [])
    .map((seq) => pool.find((fact) => fact.seq === seq))
    .filter((fact): fact is CompanyFact => Boolean(fact));
  const shown = all || likely.length === 0 ? pool : likely;

  function toggle(seq: number) {
    setPicked((current) => {
      const next = new Set(current);
      if (next.has(seq)) next.delete(seq);
      else next.add(seq);
      return next;
    });
  }

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      await postJson("/v1/company-facts/matches", {
        process_id: matching.processId,
        term: check.term,
        facts: [...picked],
      });
      matching.onChanged();
    } catch (failure) {
      setError(getErrorMessage(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="term-match" open={picked.size > 0}>
      <summary>Επιλέξτε {check.kind === "STAFF" ? "τα στελέχη" : "τα έργα"} που τον καλύπτουν</summary>
      <fieldset>
        <legend>Από τα επιβεβαιωμένα στοιχεία της εταιρείας</legend>
        {shown.map((fact) => (
          <label key={fact.seq} className="term-match-option">
            <input type="checkbox" checked={picked.has(fact.seq)} onChange={() => toggle(fact.seq)} />
            <span>
              <strong>{fact.title}</strong>
              <small>{factDetail(fact)}</small>
            </span>
          </label>
        ))}
      </fieldset>
      <div className="term-match-actions">
        {!all && likely.length > 0 && likely.length < pool.length && (
          <button className="button button-ghost" type="button" onClick={() => setAll(true)}>
            Όλα τα έργα και στελέχη ({pool.length})
          </button>
        )}
        <button
          className="button button-secondary"
          type="button"
          disabled={busy || picked.size === 0}
          onClick={() => void confirm()}
        >
          {busy ? <Loader2 className="spin" size={15} aria-hidden="true" /> : <Check size={15} aria-hidden="true" />}{" "}
          Τα επιλεγμένα καλύπτουν τον όρο
        </button>
      </div>
      {error && <p className="reading-error" role="alert">{error}</p>}
    </details>
  );
}

function Withdraw({ match, matching }: { match: number; matching: Matching }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function withdraw() {
    setBusy(true);
    setError(null);
    try {
      await postJson(`/v1/company-facts/matches/${match}/retire`);
      matching.onChanged();
    } catch (failure) {
      setError(getErrorMessage(failure));
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <button className="button button-ghost term-match-withdraw" type="button" disabled={busy} onClick={() => void withdraw()}>
        <Undo2 size={14} aria-hidden="true" /> Ανάκληση της επιλογής
      </button>
      {error && <p className="reading-error" role="alert">{error}</p>}
    </>
  );
}

function Term({ item, matching }: { item: ReadingRequirement; matching: Matching }) {
  const status = shown(item);
  const where = [item.document_title ? `«${item.document_title}»` : null, item.page_number ? `σελ. ${item.page_number}` : null]
    .filter(Boolean)
    .join(", ");
  const settled = item.check && item.check.status !== "UNREVIEWED";
  return (
    <li className={`reading-term is-${status.css}`}>
      <div className="reading-term-head">
        <Badge tone={status.tone}>{status.label}</Badge>
        <span>{item.requirement}</span>
      </div>
      {item.threshold && <strong className="reading-threshold">{item.threshold}</strong>}
      {item.reserved_to && !settled && item.company_status !== "MET" && (
        <strong className="reading-reserved">
          <AlertTriangle size={13} aria-hidden="true" /> Μάλλον μόνο για «{item.reserved_to}»: ο όρος ταιριάζει σε μία εταιρεία.
        </strong>
      )}
      {item.check && <CheckReason check={item.check} />}
      {item.check && MATCHED_KINDS.has(item.kind) && item.check.status === "UNREVIEWED" && (
        <MatchPicker
          key={`${item.check.term}-${(item.check.preselected ?? []).join(",")}`}
          check={item.check}
          matching={matching}
        />
      )}
      {item.check?.match != null && item.check.by === "FACTS" && <Withdraw match={item.check.match} matching={matching} />}
      {!settled && <small className="reading-reason">{item.company_reason}</small>}
      <details className="reading-source">
        <summary>
          {where || "Πηγή"}
          {item.quote_found === "MISSING" && (
            <span className="reading-unverified">
              <AlertTriangle size={13} aria-hidden="true" /> το απόσπασμα δεν βρέθηκε στη σελίδα· ελέγξτε το
            </span>
          )}
        </summary>
        <blockquote>{item.quote}</blockquote>
      </details>
    </li>
  );
}

function ReadTerms({ reading, matching }: { reading: RequirementReading; matching: Matching }) {
  const groups = KIND_ORDER.map((kind) => [kind, reading.requirements.filter((item) => item.kind === kind)] as const)
    .filter(([, items]) => items.length > 0);
  const toConfirm = reading.requirements.filter(isOpen).length;
  const fromFacts = reading.requirements.filter((item) => item.check?.by === "FACTS").length;
  return (
    <>
      <p className="reading-summary">
        {reading.requirements.length === 0
          ? "Δεν βρέθηκαν όροι συμμετοχής στα έγγραφα που διαβάσαμε."
          : `${reading.requirements.length === 1 ? "1 όρος συμμετοχής" : `${reading.requirements.length} όροι συμμετοχής`}· ${toConfirm === 0 ? "κανένας δεν θέλει" : toConfirm === 1 ? "1 θέλει" : `${toConfirm} θέλουν`} επιβεβαίωση από εσάς.`}
        {fromFacts > 0 && ` ${fromFacts === 1 ? "1 κρίθηκε" : `${fromFacts} κρίθηκαν`} από τα στοιχεία της εταιρείας.`}
      </p>
      <KeyFacts reading={reading} />
      <LotPlanPanel reading={reading} />
      {groups.map(([kind, items]) => (
        <section key={kind} className="reading-group" aria-label={KIND_LABEL[kind]}>
          <h3>{KIND_LABEL[kind]}</h3>
          <ul>
            {items.map((item, index) => <Term key={`${kind}-${index}`} item={item} matching={matching} />)}
          </ul>
        </section>
      ))}
      <p className="reading-footnote">
        Τα διάβασε μοντέλο AI{reading.finished_at ? ` στις ${formatDate(reading.finished_at)}` : ""}, από{" "}
        {reading.pages_read} από τις {reading.pages_total} σελίδες. Ελέγξτε τους όρους στη διακήρυξη πριν βασιστείτε σε
        αυτούς. Για να τους σημειώσετε έναν-έναν, ανοίξτε τον χώρο προσφοράς και πατήστε «Εξαγωγή απαιτήσεων».
      </p>
    </>
  );
}

/** "Can I bid?": the tender's participation terms, read by the AI model when the page opens. */
export function RequirementReadingSection({ processId, onRead }: { processId: string; onRead?: () => void }) {
  const [asking, setAsking] = useState(false);
  const [askError, setAskError] = useState<string | null>(null);
  const asked = useRef<string | null>(null);
  const lastStatus = useRef<string | null>(null);
  const reading = useCustom<RequirementReading>({
    url: `/v1/requirement-readings/${processId}`,
    method: "get",
    queryOptions: {
      retry: 1,
      refetchInterval: (query) => (PENDING.has(query.state.data?.data?.status ?? "") ? POLL_MS : false),
    },
  });
  const data = reading.query.isSuccess ? reading.result.data : undefined;
  const status = data?.status ?? null;
  const refetch = reading.query.refetch;
  // The register labels the projects and staff an experience or staff term can be matched to.
  const needsFacts = Boolean(data?.requirements?.some((item) => MATCHED_KINDS.has(item.kind) && item.check));
  const register = useCustom<CompanyFactsRegister>({
    url: "/v1/company-facts",
    method: "get",
    queryOptions: { retry: 0, enabled: needsFacts },
  });
  const matching: Matching = {
    processId,
    facts: register.query.isSuccess ? register.result.data.facts : null,
    onChanged: () => {
      void refetch();
      onRead?.();
    },
  };

  async function ask() {
    setAsking(true);
    setAskError(null);
    try {
      await apiFetch<RequirementReading>(`/v1/requirement-readings/${processId}`, { method: "POST" });
      await refetch();
    } catch (error) {
      setAskError(getErrorMessage(error));
    } finally {
      setAsking(false);
    }
  }

  // Opening the tender asks for a reading once; the server reads again only
  // when the documents changed.
  useEffect(() => {
    if (!data || asked.current === processId || !data.can_read) return;
    asked.current = processId;
    if (data.status !== "NONE" && data.status !== "READ") return;
    apiFetch<RequirementReading>(`/v1/requirement-readings/${processId}`, { method: "POST" })
      .then(() => refetch())
      .catch(() => undefined);
  }, [data, processId, refetch]);

  // The verdict reads the terms too: tell the page when a reading has just finished.
  useEffect(() => {
    if (status === "READ" && lastStatus.current !== null && PENDING.has(lastStatus.current)) onRead?.();
    lastStatus.current = status;
  }, [status, onRead]);

  const retry = (
    <button className="button button-secondary" type="button" disabled={asking} onClick={() => void ask()}>
      {asking ? <Loader2 className="spin" size={15} aria-hidden="true" /> : <RefreshCw size={15} aria-hidden="true" />}
      Διαβάστε ξανά
    </button>
  );

  let body;
  if (reading.query.isLoading) {
    body = <p className="reading-wait">Φορτώνουμε…</p>;
  } else if (reading.query.isError || !data) {
    body = <p className="reading-wait">Οι όροι δεν είναι διαθέσιμοι αυτή τη στιγμή.</p>;
  } else if (!data.can_read && data.status === "NONE") {
    body = (
      <p className="reading-wait">
        Δεν υπάρχει διακήρυξη να διαβάσουμε: η διαδικασία δεν έχει προκήρυξη στο ΚΗΜΔΗΣ, π.χ. γιατί είναι αίτημα ή
        απευθείας ανάθεση.
      </p>
    );
  } else if (data.status === "NONE" || PENDING.has(data.status)) {
    body = (
      <p className="reading-wait" role="status">
        <Loader2 className="spin" size={16} aria-hidden="true" /> Κατεβάζουμε και διαβάζουμε τη διακήρυξη. Συνήθως
        παίρνει από 10 δευτερόλεπτα έως ένα λεπτό.
      </p>
    );
  } else if (data.status === "READ") {
    body = <ReadTerms reading={data} matching={matching} />;
  } else if (data.status === "NO_DOCUMENTS") {
    body = (
      <div className="reading-wait">
        <p>
          Η διακήρυξη δεν έχει κείμενο που διαβάζεται: στο ΚΗΜΔΗΣ υπάρχει μόνο περίληψη, ή το αρχείο είναι σαρωμένο ή
          πολύ μεγάλο. Δείτε την από την «Επίσημη σελίδα».
        </p>
        {retry}
      </div>
    );
  } else if (data.status === "NO_MODEL") {
    body = <p className="reading-wait">Δεν έχει ρυθμιστεί μοντέλο AI για την ανάγνωση των όρων.</p>;
  } else {
    body = (
      <div className="reading-wait">
        <p>Η ανάγνωση απέτυχε.{data.error ? ` (${data.error})` : ""}</p>
        {retry}
      </div>
    );
  }

  return (
    <section className="requirement-reading" aria-labelledby="requirement-reading-title">
      <header>
        <FileSearch size={18} aria-hidden="true" />
        <h2 id="requirement-reading-title">Μπορώ να συμμετάσχω; Οι όροι της διακήρυξης</h2>
      </header>
      {body}
      {askError && <p className="reading-error" role="alert">{askError}</p>}
    </section>
  );
}
