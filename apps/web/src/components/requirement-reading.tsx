"use client";

import { useEffect, useRef, useState } from "react";
import { useCustom } from "@refinedev/core";
import { AlertTriangle, FileSearch, Loader2, RefreshCw } from "lucide-react";
import { Badge, getErrorMessage } from "@/components/procurement-ui";
import { apiFetch, type ReadingRequirement, type RequirementReading } from "@/lib/api";
import { formatDate } from "@/lib/format";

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

function Term({ item }: { item: ReadingRequirement }) {
  const status = COMPANY_STATUS[item.company_status];
  const where = [item.document_title ? `«${item.document_title}»` : null, item.page_number ? `σελ. ${item.page_number}` : null]
    .filter(Boolean)
    .join(", ");
  return (
    <li className={`reading-term is-${item.company_status.toLowerCase()}`}>
      <div className="reading-term-head">
        <Badge tone={status.tone}>{status.label}</Badge>
        <span>{item.requirement}</span>
      </div>
      {item.threshold && <strong className="reading-threshold">{item.threshold}</strong>}
      {item.reserved_to && item.company_status !== "MET" && (
        <strong className="reading-reserved">
          <AlertTriangle size={13} aria-hidden="true" /> Μάλλον μόνο για «{item.reserved_to}»: ο όρος ταιριάζει σε μία εταιρεία.
        </strong>
      )}
      <small className="reading-reason">{item.company_reason}</small>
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

function ReadTerms({ reading }: { reading: RequirementReading }) {
  const groups = KIND_ORDER.map((kind) => [kind, reading.requirements.filter((item) => item.kind === kind)] as const)
    .filter(([, items]) => items.length > 0);
  const toConfirm = reading.requirements.filter((item) => item.company_status !== "MET").length;
  return (
    <>
      <p className="reading-summary">
        {reading.requirements.length === 0
          ? "Δεν βρέθηκαν όροι συμμετοχής στα έγγραφα που διαβάσαμε."
          : `${reading.requirements.length === 1 ? "1 όρος συμμετοχής" : `${reading.requirements.length} όροι συμμετοχής`}· ${toConfirm === 0 ? "κανένας δεν θέλει" : toConfirm === 1 ? "1 θέλει" : `${toConfirm} θέλουν`} επιβεβαίωση από εσάς.`}
      </p>
      <KeyFacts reading={reading} />
      {groups.map(([kind, items]) => (
        <section key={kind} className="reading-group" aria-label={KIND_LABEL[kind]}>
          <h3>{KIND_LABEL[kind]}</h3>
          <ul>
            {items.map((item, index) => <Term key={`${kind}-${index}`} item={item} />)}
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
    body = <ReadTerms reading={data} />;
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
