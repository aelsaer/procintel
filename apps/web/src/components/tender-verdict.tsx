"use client";

import { useEffect, useState } from "react";
import { useCustom } from "@refinedev/core";
import Link from "next/link";
import { Badge } from "@/components/procurement-ui";
import { api } from "@/lib/api";
import type { InvitationStatus, TenderVerdict, VerdictCertainty, VerdictTone, VerdictValue } from "@/lib/api";

const VERDICT: Record<VerdictValue, { label: string; tone: "green" | "amber" | "red" }> = {
  WATCH: { label: "Παρακολούθηση", tone: "amber" },
  CHECK_INVITATION: { label: "Έλεγχος πρόσκλησης", tone: "amber" },
  GO: { label: "Ναι, προχωρήστε", tone: "green" },
  GO_WITH_PARTNER: { label: "Ναι, με συνεργάτη", tone: "green" },
  CONSIDER: { label: "Θέλει σκέψη", tone: "amber" },
  SKIP: { label: "Όχι, προσπεράστε", tone: "red" },
};

const CERTAINTY: Record<VerdictCertainty, string> = {
  HIGH: "Υψηλή βεβαιότητα",
  MEDIUM: "Μέτρια βεβαιότητα",
  LOW: "Χαμηλή βεβαιότητα",
};

const TONE_TEXT: Record<VerdictTone, string> = {
  GOOD: "θετικό",
  WARN: "προσοχή",
  BAD: "αρνητικό",
  INFO: "πληροφορία",
  UNKNOWN: "άγνωστο ακόμη",
};

/** The verdict in a list: two or three words, coloured like the full card. */
export function VerdictLabel({ verdict }: { verdict: VerdictValue | null }) {
  if (!verdict) return <span className="verdict-label is-pending">Σε εξέταση</span>;
  return <span className={`verdict-label verdict-${verdict.toLowerCase()}`}>{VERDICT[verdict].label}</span>;
}

// A sentence ends at . ! or ; (the Greek question mark) after a lower-case letter, digit, % or a closing mark,
// and the next one starts with a capital. "σελ. 2" and "Ε.Ε. (2 νίκες)" stay whole.
const SENTENCE_END = /(?<=[a-zα-ωάέήίόύώϊϋΐΰς0-9%»)\]])[.!;]\s+(?=[A-ZΑ-ΩΆΈΉΊΌΎΏ«])/u;

/** The first sentence of an answer and the rest, so the card reads in one line per question. */
export function splitFirstSentence(text: string): [string, string] {
  const match = SENTENCE_END.exec(text);
  if (!match) return [text, ""];
  const end = match.index + 1;
  return [text.slice(0, end), text.slice(end).trim()];
}

function AnswerText({ text, full }: { text: string; full: boolean }) {
  const [open, setOpen] = useState(false);
  const [first, rest] = splitFirstSentence(text);
  if (full || !rest) return <>{text}</>;
  return (
    <>
      {first}
      {open ? ` ${rest}` : null}{" "}
      <button className="verdict-more" type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? "λιγότερα" : "περισσότερα"}
      </button>
    </>
  );
}

/** Bid or skip, the sentence that explains it, and the owner's questions answered one by one.
 * On the tender page each answer shows its first sentence; `full` (the decision report) shows all of it. */
export function VerdictCard({ data, full = false }: { data: TenderVerdict; full?: boolean }) {
  const verdict = VERDICT[data.verdict];
  return (
    <section className={`tender-verdict verdict-${data.verdict.toLowerCase()}`} aria-label="Να συμμετάσχω;">
      <header>
        <strong className="tender-verdict-label">{verdict.label}</strong>
        <Badge tone={data.certainty === "LOW" ? "neutral" : verdict.tone}>{CERTAINTY[data.certainty]}</Badge>
      </header>
      <p className="tender-verdict-headline">{data.headline}</p>
      <dl>
        {data.answers.map((answer) => (
          <div key={answer.key} className={`tone-${answer.tone.toLowerCase()}`}>
            <dt>
              <i aria-hidden="true" />
              {answer.question}
              <span className="sr-only"> ({TONE_TEXT[answer.tone]})</span>
            </dt>
            <dd><AnswerText text={answer.answer} full={full} /></dd>
          </div>
        ))}
      </dl>
      <footer className="tender-verdict-figures">
        <Link href="/help#figures">Πώς και πότε μετρήθηκαν τα ποσοστά</Link>
      </footer>
    </section>
  );
}

export const INVITATION_CHOICES: Array<[InvitationStatus, string]> = [
  ["CONFIRMED", "Ναι"],
  ["REFUSED", "Όχι"],
  ["UNKNOWN", "Δεν ξέρω ακόμη"],
];

function shortDay(value: string): string {
  return new Intl.DateTimeFormat("el-GR", { timeZone: "Europe/Athens", day: "numeric", month: "short" }).format(new Date(value));
}

/** The owner's answers on the tender page: whether the buyer asked for an offer (a direct award goes only
 * to the companies it asks) and, where the Skip rests on measured odds, bidding anyway with a reason. */
function OwnerAnswers({ data, onChanged }: { data: TenderVerdict; onChanged: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [writing, setWriting] = useState(false);
  const [reason, setReason] = useState("");
  const marks = data.marks;
  if (!data.asks_invitation && !data.overridable && !marks?.override) return null;

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    try {
      await action();
      setWriting(false);
      setReason("");
      onChanged();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Δεν αποθηκεύτηκε.");
    } finally {
      setBusy(false);
    }
  }

  // An answer for an earlier version of the notice, and none for this one (here or on the decision desk).
  const earlier = !data.invitation && marks?.invitation && !marks.invitation_current && marks.invitation_at
    ? INVITATION_CHOICES.find(([status]) => status === marks.invitation)?.[1]
    : null;
  return (
    <div className="verdict-owner">
      {data.asks_invitation && (
        <div className="verdict-owner-row" role="group" aria-labelledby={`invited-${data.process_id}`}>
          <span id={`invited-${data.process_id}`}>Σας ζήτησε ο φορέας προσφορά;</span>
          <div className="verdict-filters">
            {INVITATION_CHOICES.map(([status, label]) => (
              <button
                key={status}
                type="button"
                className={data.invitation === status ? "is-active" : ""}
                aria-pressed={data.invitation === status}
                disabled={busy}
                onClick={() => void run(() => api.markInvitation(data.process_id, status))}
              >
                {label}
              </button>
            ))}
          </div>
          {earlier && marks?.invitation_at && (
            <small>
              Απαντήσατε «{earlier}» στις {shortDay(marks.invitation_at)}, πριν αλλάξει ο διαγωνισμός. Απαντήστε ξανά.
            </small>
          )}
        </div>
      )}
      {marks?.override ? (
        <div className="verdict-owner-row">
          <span>
            Προχωράτε παρά την εκτίμηση{marks.override_at ? ` (από ${shortDay(marks.override_at)})` : ""}: «{marks.override}».
          </span>
          <button
            type="button"
            className="button button-secondary"
            disabled={busy}
            onClick={() => void run(() => api.withdrawOverride(data.process_id))}
          >
            Ανάκληση
          </button>
        </div>
      ) : data.overridable && !writing ? (
        <div className="verdict-owner-row">
          <span>Η εκτίμηση βασίζεται σε μέτρηση, όχι σε όρο του διαγωνισμού.</span>
          <button type="button" className="button button-secondary" disabled={busy} onClick={() => setWriting(true)}>
            Έχω σαφές πλεονέκτημα
          </button>
        </div>
      ) : data.overridable ? (
        <form
          className="verdict-owner-form"
          onSubmit={(event) => {
            event.preventDefault();
            void run(() => api.overrideVerdict(data.process_id, reason.trim()));
          }}
        >
          <label>
            Τι σας δίνει πλεονέκτημα σε αυτόν τον φορέα;
            <textarea
              value={reason}
              onChange={(event) => setReason(event.target.value)}
              minLength={10}
              maxLength={500}
              rows={3}
              required
            />
          </label>
          <small>
            Κρατάμε τον λόγο και, όταν καταγράψετε το αποτέλεσμα, το συγκρίνουμε με την εκτίμηση που παρακάμψατε.
          </small>
          <div className="term-match-actions">
            <button type="submit" className="button button-primary" disabled={busy || reason.trim().length < 10}>
              Προχωράω παρά την εκτίμηση
            </button>
            <button type="button" className="button button-secondary" disabled={busy} onClick={() => setWriting(false)}>
              Άκυρο
            </button>
          </div>
        </form>
      ) : null}
      {error && <p className="verdict-owner-error" role="alert">{error}</p>}
    </div>
  );
}

/** `refreshKey` changes when something the verdict reads has changed, e.g. the terms were just read. */
export function TenderVerdictSection({ processId, refreshKey = 0 }: { processId: string; refreshKey?: number }) {
  const verdict = useCustom<TenderVerdict>({
    url: `/v1/bid-reports/${processId}/verdict`,
    method: "get",
    queryOptions: { retry: 1 },
  });
  const refetch = verdict.query.refetch;
  useEffect(() => {
    if (refreshKey > 0) void refetch();
  }, [refreshKey, refetch]);
  if (verdict.query.isLoading) {
    return <section className="tender-verdict is-loading" aria-busy="true"><p>Ελέγχουμε αν αξίζει…</p></section>;
  }
  if (verdict.query.isError || !verdict.query.isSuccess) {
    return (
      <section className="tender-verdict is-loading" role="status">
        <p>Η εκτίμηση δεν είναι διαθέσιμη αυτή τη στιγμή.</p>
      </section>
    );
  }
  return (
    <>
      <VerdictCard data={verdict.result.data} />
      <OwnerAnswers data={verdict.result.data} onChanged={() => void refetch()} />
    </>
  );
}
