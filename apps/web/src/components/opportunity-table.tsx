"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import { Bookmark, ExternalLink, ThumbsDown, ThumbsUp } from "lucide-react";
import { INVITATION_CHOICES, VerdictLabel } from "@/components/tender-verdict";
import type { InvitationStatus, OpportunityIntelligenceResponse, RelevanceFeedbackResponse, VerdictValue } from "@/lib/api";

type VerdictFilter = "WORTH" | VerdictValue | "ALL";
type InvitationFilter = "ALL" | "OPEN" | InvitationStatus;

/** Direct awards only: has the owner said whether the buyer asked for an offer? */
const INVITATION_FILTERS: Array<{ key: InvitationFilter; label: string; matches: (item: OpportunityIntelligenceResponse) => boolean }> = [
  { key: "ALL", label: "Όλοι", matches: () => true },
  { key: "OPEN", label: "Χωρίς απάντηση", matches: (item) => !!item.asks_invitation && !item.invitation },
  { key: "CONFIRMED", label: "Μας ζήτησαν προσφορά", matches: (item) => item.invitation === "CONFIRMED" },
  { key: "REFUSED", label: "Δεν μας ζήτησαν", matches: (item) => item.invitation === "REFUSED" },
  { key: "UNKNOWN", label: "Δεν ξέρουμε ακόμη", matches: (item) => item.invitation === "UNKNOWN" },
];
type SortKey = "match" | "deadline" | "amount";

const FILTERS: Array<{ key: VerdictFilter; label: string; matches: (verdict: VerdictValue | null) => boolean }> = [
  { key: "WORTH", label: "Για αξιολόγηση", matches: (verdict) => verdict !== "SKIP" && verdict !== "WATCH" && verdict !== "CHECK_INVITATION" },
  { key: "GO", label: "Ναι", matches: (verdict) => verdict === "GO" },
  { key: "GO_WITH_PARTNER", label: "Με συνεργάτη", matches: (verdict) => verdict === "GO_WITH_PARTNER" },
  { key: "CONSIDER", label: "Θέλει σκέψη", matches: (verdict) => verdict === "CONSIDER" },
  { key: "WATCH", label: "Προς παρακολούθηση", matches: (v) => v === "WATCH" },
  { key: "CHECK_INVITATION", label: "Πρόσκληση", matches: (v) => v === "CHECK_INVITATION" },
  { key: "SKIP", label: "Όχι", matches: (verdict) => verdict === "SKIP" },
  { key: "ALL", label: "Όλοι", matches: () => true },
];

const SORTS: Array<{ key: SortKey; label: string }> = [
  { key: "match", label: "Καλύτερη ταίριαση" },
  { key: "deadline", label: "Πλησιέστερη προθεσμία" },
  { key: "amount", label: "Μεγαλύτερη αξία" },
];

const PAGE = 25;

function amountOf(item: OpportunityIntelligenceResponse): number | null {
  const value = item.amount === null ? null : Number(item.amount);
  return value === null || Number.isNaN(value) ? null : value;
}

function money(value: number | null, currency = "EUR"): string {
  if (value === null) return "—";
  return new Intl.NumberFormat("el-GR", { style: "currency", currency, maximumFractionDigits: 2 }).format(value);
}

function day(value: string): string {
  return new Intl.DateTimeFormat("el-GR", { timeZone:"Europe/Athens", day: "numeric", month: "short", year: "numeric" }).format(new Date(value));
}

/** The tenders worth a look as one table: the verdict first, then what it is, its value
 * and deadline. Filters by verdict and sorts by match, deadline or value. */
export function OpportunityTable({
  opportunities,
  savedIds,
  feedback,
  onSave,
  onFeedback,
  onInvitation,
}: {
  opportunities: OpportunityIntelligenceResponse[];
  savedIds: Set<string>;
  feedback: Map<string, RelevanceFeedbackResponse["label"]>;
  onSave: (item: OpportunityIntelligenceResponse) => void;
  onFeedback: (item: OpportunityIntelligenceResponse, label: RelevanceFeedbackResponse["label"]) => void;
  /** Resolves when the list holds the tender's new verdict; rejects with the reason it was not saved. */
  onInvitation: (item: OpportunityIntelligenceResponse, status: InvitationStatus) => Promise<void>;
}) {
  const [filter, setFilter] = useState<VerdictFilter>("WORTH");
  const [invitation, setInvitation] = useState<InvitationFilter>("ALL");
  const [saving, setSaving] = useState<string | null>(null);
  const [failed, setFailed] = useState<{ id: string; message: string } | null>(null);
  const [sort, setSort] = useState<SortKey>("match");
  const [shown, setShown] = useState(PAGE);
  const [now] = useState(() => Date.now());

  const counts = useMemo(
    () => new Map(FILTERS.map(({ key, matches }) => [key, opportunities.filter((item) => matches(item.verdict)).length])),
    [opportunities],
  );
  const asked = useMemo(() => opportunities.some((item) => item.asks_invitation), [opportunities]);
  const rows = useMemo(() => {
    const matches = FILTERS.find((item) => item.key === filter)?.matches ?? (() => true);
    const invited = INVITATION_FILTERS.find((item) => item.key === invitation)?.matches ?? (() => true);
    const kept = opportunities.filter((item) => matches(item.verdict) && invited(item));
    if (sort === "deadline") {
      return [...kept].sort((left, right) => {
        const a = left.deadline ? new Date(left.deadline).getTime() : Number.POSITIVE_INFINITY;
        const b = right.deadline ? new Date(right.deadline).getTime() : Number.POSITIVE_INFINITY;
        return a - b;
      });
    }
    if (sort === "amount") {
      // Do not compare gross with net or assume an exchange rate.
      const group = (item: OpportunityIntelligenceResponse) =>
        amountOf(item) == null ? "3" : (item.amount_basis === "NET" ? "0" : item.amount_basis === "GROSS" ? "1" : "2") + (item.currency || "EUR");
      return [...kept].sort((a, b) => group(a).localeCompare(group(b)) || (amountOf(b) ?? 0) - (amountOf(a) ?? 0));
    }
    return kept;
  }, [opportunities, filter, invitation, sort]);

  async function answer(item: OpportunityIntelligenceResponse, status: InvitationStatus) {
    setSaving(item.process_id);
    setFailed(null);
    try {
      await onInvitation(item, status);
    } catch (error) {
      setFailed({ id: item.process_id, message: error instanceof Error ? error.message : "Δεν αποθηκεύτηκε." });
    } finally {
      setSaving(null);
    }
  }

  return (
    <section className="opportunity-table-panel" aria-label="Διαγωνισμοί για την εταιρεία σας">
      <div className="opportunity-table-tools">
        <label className="compact-verdict">Απόφαση
          <select value={filter} onChange={event => { setFilter(event.target.value as VerdictFilter); setShown(PAGE); }}>
            {FILTERS.map(({key,label}) => <option value={key} key={key}>{label} ({counts.get(key)})</option>)}
          </select>
        </label>
        <div className="verdict-filters" role="group" aria-label="Φίλτρο απόφασης">
          {FILTERS.filter(({ key }) => key === "WORTH" || key === "ALL" || (counts.get(key) ?? 0) > 0).map(({ key, label }) => (
            <button
              key={key}
              type="button"
              className={filter === key ? "is-active" : ""}
              aria-pressed={filter === key}
              onClick={() => { setFilter(key); setShown(PAGE); }}
            >
              {label} <span className="filter-count">{counts.get(key) ?? 0}</span>
            </button>
          ))}
        </div>
        {asked && (
          <label className="opportunity-sort">
            <span>Πρόσκληση</span>
            <select value={invitation} onChange={(event) => { setInvitation(event.target.value as InvitationFilter); setShown(PAGE); }}>
              {INVITATION_FILTERS.map(({ key, label }) => <option key={key} value={key}>{label}</option>)}
            </select>
          </label>
        )}
        <label className="opportunity-sort">
          <span>Ταξινόμηση</span>
          <select value={sort} onChange={(event) => setSort(event.target.value as SortKey)}>
            {SORTS.map(({ key, label }) => <option key={key} value={key}>{label}</option>)}
          </select>
        </label>
      </div>

      {sort === "amount" && <small>Καθαρή αξία πρώτα, μετά ποσά με ΦΠΑ και άγνωστης βάσης. Ξεχωριστή κατάταξη ανά νόμισμα.</small>}
      {rows.length === 0 ? (
        <p className="opportunity-list-note">
          {filter === "WORTH"
            ? "Δεν υπάρχουν ανοιχτοί διαγωνισμοί για αξιολόγηση με αυτά τα φίλτρα."
            : "Κανένας διαγωνισμός με αυτή την απόφαση."}
        </p>
      ) : (
        <table className="opportunity-table">
          <caption className="sr-only">
            Διαγωνισμοί για την εταιρεία σας, {rows.length} με το φίλτρο «{FILTERS.find((item) => item.key === filter)?.label}»
          </caption>
          <thead>
            <tr>
              <th scope="col">Απόφαση</th>
              <th scope="col">Διαγωνισμός</th>
              <th scope="col" className="is-number">Αξία</th>
              <th scope="col">Λήξη</th>
              <th scope="col"><span className="sr-only">Ενέργειες</span></th>
            </tr>
          </thead>
          <tbody>
            {rows.slice(0, shown).map((item) => {
              const mark = feedback.get(item.process_id);
              const saved = savedIds.has(item.process_id);
              const expired = item.deadline !== null && new Date(item.deadline).getTime() < now;
              return (
                <tr key={item.process_id}>
                  <td data-label="Απόφαση"><VerdictLabel verdict={item.verdict} /></td>
                  <td className="opportunity-cell">
                    <Link className="opportunity-title" href={`/processes/${item.process_id}`}>{item.title ?? "Χωρίς τίτλο"}</Link>
                    <span className="opportunity-buyer">{item.buyer_name ?? "Άγνωστος φορέας"}</span>
                    {item.verdict_headline && <span className="opportunity-reason">{item.verdict_headline}</span>}
                    {item.asks_invitation && (
                      <span className="opportunity-invitation" role="group" aria-label={`Σας ζήτησε προσφορά ο φορέας; ${item.title ?? ""}`}>
                        <span>Σας ζήτησε προσφορά;</span>
                        <span className="verdict-filters">
                          {INVITATION_CHOICES.map(([status, label]) => (
                            <button
                              key={status}
                              type="button"
                              className={item.invitation === status ? "is-active" : ""}
                              aria-pressed={item.invitation === status}
                              disabled={saving === item.process_id}
                              onClick={() => void answer(item, status)}
                            >
                              {label}
                            </button>
                          ))}
                        </span>
                        {failed?.id === item.process_id && <span role="alert" className="verdict-owner-error">{failed.message}</span>}
                      </span>
                    )}
                    {item.verdict_computed_at && <small>Αξιολόγηση {day(item.verdict_computed_at)}</small>}
                  </td>
                  <td className="is-number" data-label="Αξία">{money(amountOf(item), item.currency)}
                    {amountOf(item) != null && <small className="amount-basis">{item.amount_basis === "NET" ? "χωρίς ΦΠΑ" : item.amount_basis === "GROSS" ? "με ΦΠΑ" : "άγνωστη βάση ΦΠΑ"}</small>}</td>
                  <td data-label="Λήξη">
                    {item.deadline
                      ? <span className={expired ? "deadline is-expired" : "deadline"}>{expired ? "Έληξε " : ""}{day(item.deadline)}</span>
                      : <span className="deadline is-none">Χωρίς προθεσμία</span>}
                  </td>
                  <td className="opportunity-row-actions">
                    <button
                      className={`icon-button ${mark === "RELEVANT" ? "is-selected" : ""}`}
                      type="button"
                      onClick={() => onFeedback(item, "RELEVANT")}
                      aria-pressed={mark === "RELEVANT"}
                      aria-label={`Σχετικός: ${item.title ?? "διαγωνισμός"}`}
                      title="Σχετικός για την εταιρεία"
                    >
                      <ThumbsUp size={16} aria-hidden="true" fill={mark === "RELEVANT" ? "currentColor" : "none"} />
                    </button>
                    <button
                      className={`icon-button ${mark === "IRRELEVANT" ? "is-selected is-danger" : ""}`}
                      type="button"
                      onClick={() => onFeedback(item, "IRRELEVANT")}
                      aria-pressed={mark === "IRRELEVANT"}
                      aria-label={`Άσχετος: ${item.title ?? "διαγωνισμός"}`}
                      title="Άσχετος για την εταιρεία"
                    >
                      <ThumbsDown size={16} aria-hidden="true" fill={mark === "IRRELEVANT" ? "currentColor" : "none"} />
                    </button>
                    <button
                      className="icon-button"
                      type="button"
                      onClick={() => onSave(item)}
                      disabled={saved}
                      aria-label={saved ? "Στη λίστα παρακολούθησης" : `Παρακολούθηση: ${item.title ?? "διαγωνισμός"}`}
                      title={saved ? "Στη λίστα παρακολούθησης" : "Προσθήκη στη λίστα παρακολούθησης"}
                    >
                      <Bookmark size={16} aria-hidden="true" fill={saved ? "currentColor" : "none"} />
                    </button>
                    {item.official_url && (
                      <a
                        className="icon-button"
                        href={item.official_url}
                        target="_blank"
                        rel="noreferrer"
                        aria-label={`Επίσημη εγγραφή: ${item.title ?? "διαγωνισμός"}`}
                        title="Επίσημη εγγραφή"
                      >
                        <ExternalLink size={16} aria-hidden="true" />
                      </a>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {rows.length > shown && (
        <button className="button button-secondary opportunity-more" type="button" onClick={() => setShown(shown + PAGE)}>
          Εμφάνιση {Math.min(PAGE, rows.length - shown)} ακόμη (από {rows.length - shown})
        </button>
      )}
    </section>
  );
}
