import { codeLabel } from "./labels";

const terms: Record<string, string> = {
  NEEDS_CHANGES: "Χρειάζονται αλλαγές",
  OPEN: "Ανοικτή διαδικασία",
  NOT_APPLICABLE: "Δεν εφαρμόζεται",
  MISSING: "Λείπει",
  EVIDENCED: "Τεκμηριωμένη",
  WORKSPACE: "Καταχώριση ομάδας",
  DISCOVERED: "Εντοπίστηκε",
  QUALIFYING: "Αξιολόγηση",
  PREPARING: "Προετοιμασία",
  REVIEW: "Προς έλεγχο",
  SUBMITTED: "Υποβλήθηκε",
  WON: "Κερδίσαμε",
  LOST: "Απώλεια",
  ARCHIVED: "Αρχειοθετήθηκε",
  BID: "Συμμετοχή",
  PENDING: "Εκκρεμεί",
  CONDITIONAL: "Υπό όρους",
  NO_BID: "Αποχή",
  ABSTAIN: "Αποχή από απόφαση",
  BLOCKED: "Εμπόδιο",
  INVITATION: "Πρόσκληση",
  FRAMEWORK: "Συμφωνία πλαίσιο",
  JOINT: "Κοινή προσφορά",
  CONFIRMED: "Επιβεβαιώθηκε",
  REFUSED: "Απορρίφθηκε",
  INCLUDE: "Να συμπεριληφθεί",
  EXCLUDE: "Να εξαιρεθεί",
  INVITED: "Προσκλήθηκε",
  EXCLUDED: "Αποκλείστηκε",
  WINNER: "Ανάδοχος",
  SUBCONTRACTOR: "Υπεργολάβος",
  CONSORTIUM_MEMBER: "Μέλος κοινοπραξίας",
  PARTNER_CANDIDATE: "Υποψήφιος συνεργάτης",
  UNVERIFIED: "Ανεπιβεβαίωτη",
  PRICE_ONLY: "Μόνο τιμή",
  WEIGHTED: "Σταθμισμένη βαθμολογία",
  ELECTION: "Εκλογές",
  ADMINISTRATION: "Αλλαγή διοίκησης",
  APPOINTMENT: "Διορισμός",
  TRANSFER: "Μεταβίβαση",
  FORMATION: "Σύσταση",
  REGULATION: "Ρύθμιση",
  EMERGENCY: "Έκτακτη ανάγκη",
  OWNS: "Ιδιοκτησία",
  CONTROLS: "Έλεγχος",
  DIRECTOR: "Διοίκηση",
  REPRESENTS: "Εκπροσώπηση",
  SPECIFICATIONS: "Σύνταξη προδιαγραφών",
  EVALUATES: "Αξιολόγηση προσφορών",
  SIGNS: "Υπογραφή",
  ACCEPTS_DELIVERY: "Παραλαβή",
  PUBLIC_OFFICE: "Δημόσιο αξίωμα",
  DELEGATION: "Ανάθεση αρμοδιοτήτων",
  VOTE: "Ψήφος",
  COMMITTEE: "Επιτροπή",
  RECUSAL: "Εξαίρεση από απόφαση",
  PAYMENT_APPROVAL: "Έγκριση πληρωμής",
  MEDIA_CONTROL: "Έλεγχος μέσων ενημέρωσης",
  OPERATING_SITE: "Τόπος λειτουργίας",
  DELIVERY_PROBLEM: "Πρόβλημα παράδοσης",
  SUBCONTRACTS: "Υπεργολαβία",
  BUSINESS_INTEREST: "Επιχειρηματικό συμφέρον",
  CANDIDATE: "Ανεπιβεβαίωτη",
  DOCUMENTED: "Τεκμηριωμένη",
  RETRACTED: "Ανακληθείσα",
  REGISTRY: "Μητρώο",
  OFFICIAL: "Επίσημη πηγή",
  TURNOVER: "Κύκλος εργασιών",
  STAFF: "Προσωπικό",
  REFERENCE: "Προηγούμενο έργο",
  GUARANTEE: "Εγγύηση",
  INSURANCE: "Ασφάλιση",
  REGISTRATION: "Εγγραφή",
  EQUIPMENT: "Εξοπλισμός",
  DECLARATION: "Δήλωση",
  EACH: "Κάθε έτος",
  AVERAGE: "Μέσος όρος",
  REJECTED: "Απόρριψη",
  WITHDRAWN: "Απόσυρση",
  CHECK_WIN: "Επαληθεύστε την ανάθεση",
  CONFLICT: "Ασυμφωνία",
  MATCH: "Συμφωνία στοιχείων",
  VERIFY_CONSORTIUM: "Ελέγξτε την κοινοπραξία",
  UNKNOWN: "Άγνωστο",
  PASS: "Καλύπτεται",
  FAIL: "Δεν καλύπτεται",
  INSUFFICIENT_HISTORY: "Δεν υπάρχουν αρκετά αποτελέσματα για εκτίμηση",
  FAILED_VALIDATION: "Η εκτίμηση δεν πέρασε τον έλεγχο αξιοπιστίας",
  NEEDS_SCENARIO: "Χρειάζεται σενάριο τιμής",
  NEW_BUYER_UNVALIDATED: "Ανεπαρκής επαλήθευση για νέο φορέα",
  OUT_OF_RANGE: "Εκτός εύρους προηγούμενων προσφορών",
  VALIDATED: "Επαληθευμένη εκτίμηση",
  SHARED_DIRECTOR: "Κοινή διοίκηση",
  LOST_THEN_SUBCONTRACT: "Από αποτυχία σε υπεργολαβία",
  REPEATED_SUBCONTRACT: "Επαναλαμβανόμενη υπεργολαβία",
  WINNER_CHANGES: "Εναλλαγές αναδόχων",
  MEDIA_ADVERTISING_REVIEW: "Δαπάνη προβολής προς διερεύνηση",
  AWARD_AFTER_DELIVERY_ISSUE: "Ανάθεση μετά από πρόβλημα παράδοσης",
  REPEATED_GROUP_ROLE: "Επαναλαμβανόμενος ρόλος με τον ίδιο όμιλο",
  GROUP_AWARDS: "Αναθέσεις σε όμιλο",
  LOWER_MEDIAN_DISCOUNT: "Χαμηλότερη διάμεση έκπτωση",
  CONTROL: "Έλεγχος φακέλου",
  AWARDED: "Ανάθεση",
  ELIGIBILITY: "Δικαίωμα συμμετοχής",
  LEGAL: "Νομικά",
  OTHER: "Λοιπά",
  DELIVERABLE: "Παραδοτέο",
  TECHNICAL: "Τεχνικά",
  FINANCIAL: "Οικονομικά",
  DEADLINE: "Προθεσμία",
  CERTIFICATE: "Πιστοποιητικό",
  DIRECT: "Απευθείας ανάθεση",
  PARTNER: "Με συνεργάτη",
  SOLO: "Αυτόνομα",
  ALL: "Ενιαία προσφορά",
};
export function bidLabel(code?: string | null) {
  return code && Object.hasOwn(terms, code) ? terms[code] : codeLabel(code);
}
export function lotName(lot: string) {
  return lot === "ALL" ? "Ενιαία προσφορά" : "Τμήμα " + lot;
}

export const athens = "Europe/Athens";
const clock = new Intl.DateTimeFormat("sv-SE", {
  timeZone: athens,
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});
export function localDateTime(value?: string | null) {
  return value ? clock.format(new Date(value)).replace(" ", "T") : "";
}
export function deadline(value?: string | null) {
  return value
    ? new Date(value).toLocaleString("el-GR", {
        timeZone: athens,
        dateStyle: "medium",
        timeStyle: "short",
        hourCycle: "h23",
      }) + " ώρα Ελλάδας"
    : "—";
}

// A wall time in Athens may be skipped or occur twice on a clock-change day.
export function athensInstant(input: string) {
  const possible = ["+02:00", "+03:00"]
    .map((offset) => new Date(input + offset))
    .filter((date) => Number.isFinite(date.getTime()) && localDateTime(date.toISOString()) === input.slice(0, 16));
  if (possible.length !== 1)
    throw new Error("Η ώρα δεν είναι μοναδική ή δεν υπάρχει λόγω αλλαγής ώρας στην Ελλάδα. Επιλέξτε άλλη ώρα.");
  return possible[0].toISOString();
}

export function goToControl(id: string) {
  const target = document.getElementById(id);
  if (!target) return;
  for (let parent: HTMLElement | null = target; parent; parent = parent.parentElement) {
    if (parent instanceof HTMLDetailsElement) parent.open = true;
  }
  const control =
    target.querySelector<HTMLElement>("input:not([type=hidden]),select,textarea,button,summary") ?? target;
  control.focus({ preventScroll: true });
  target.scrollIntoView({ block: "start" });
}
