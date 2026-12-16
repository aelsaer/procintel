"use client";

import { useState } from "react";
import Link from "next/link";
import { useCustom } from "@refinedev/core";
import {
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  Download,
  FileCheck2,
  FileWarning,
  Loader2,
  ShieldCheck,
  Target,
  UsersRound,
  X,
} from "lucide-react";
import {
  downloadApiFile,
  type BidReportResponse,
  type BidWinnability,
} from "@/lib/api";
import { Badge, ErrorState, LoadingState, getErrorMessage } from "@/components/procurement-ui";
import { formatAmount, formatDate } from "@/lib/format";

function text(record: Record<string, unknown>, key: string, fallback = "—") {
  const value = record[key];
  return typeof value === "string" || typeof value === "number" ? String(value) : fallback;
}

const WINNABILITY: Record<BidWinnability, { label: string; tone: "green" | "amber" | "red" | "neutral" }> = {
  OPEN: { label: "Ανοιχτή αγορά", tone: "green" },
  CONTESTED: { label: "Ανταγωνιστική αγορά", tone: "amber" },
  LOCKED: { label: "Κλειστή αγορά", tone: "red" },
  UNKNOWN: { label: "Ανεπαρκή στοιχεία", tone: "neutral" },
};

const SIGNAL_LABELS: Record<string, string> = {
  "W-01": "Υφιστάμενος ανάδοχος",
  "W-02": "Ανοιχτότητα αγοράς",
  "W-03": "Νίκες νέων προμηθευτών",
  "W-04": "Αριθμός προσφορών",
  "W-06": "Πιθανοί ανταγωνιστές",
  "B-01": "Συγκέντρωση φορέα",
  "B-02": "Διαδικασίες του φορέα",
  "B-03": "Ταχύτητα πληρωμής",
  "B-05": "Ακυρώσεις διαγωνισμών",
  "B-06": "Συνήθης προθεσμία φορέα",
  "B-07": "Νέοι προμηθευτές στον φορέα",
  "P-01": "Έκπτωση νικητών",
  "T-01": "Προθεσμία υποβολής",
};

const REGIONAL: Record<string, { label: string; tone: "red" | "amber" | "neutral" }> = {
  STRONG: { label: "Ισχυρή τοπική παρουσία", tone: "red" },
  MODERATE: { label: "Μέτρια τοπική παρουσία", tone: "amber" },
  WEAK: { label: "Ασθενής τοπική παρουσία", tone: "neutral" },
  NONE: { label: "Χωρίς τοπική παρουσία", tone: "neutral" },
};

function websiteLink(value: unknown): { href: string; label: string } | null {
  if (typeof value !== "string" || !value.trim()) return null;
  const raw = value.trim();
  try {
    const url = new URL(/^https?:\/\//i.test(raw) ? raw : `https://${raw}`);
    if (!["http:", "https:"].includes(url.protocol) || !url.hostname.includes(".")) return null;
    return { href: url.toString(), label: url.hostname.replace(/^www\./, "") };
  } catch {
    return null;
  }
}

/** What the web says about a rival (W-06): verified own site, certifications, press. */
function rivalWebBadges(rival: Record<string, unknown>) {
  const certifications = Array.isArray(rival.certifications) ? (rival.certifications as unknown[]).map(String) : [];
  const media = rival.media && typeof rival.media === "object" ? (rival.media as Record<string, unknown>) : {};
  const mentions = Number(media.mentions ?? 0);
  const disputes = Number(media.disputes ?? 0);
  const badges: Array<{ key: string; label: string; tone: "green" | "blue" | "red" | "neutral"; title?: string }> = [];
  if (rival.website_verified) badges.push({ key: "site", label: "επιβεβαιωμένος ιστότοπος", tone: "green" });
  if (certifications.length) {
    const shown = certifications.slice(0, 2).join(", ");
    badges.push({
      key: "certs",
      label: certifications.length > 2 ? `${shown} +${certifications.length - 2}` : shown,
      tone: "blue",
      title: certifications.join(", "),
    });
  }
  if (disputes > 0) badges.push({ key: "disputes", label: `${disputes} ${disputes === 1 ? "διαφορά" : "διαφορές"} στον Τύπο`, tone: "red" });
  if (mentions > 0) badges.push({ key: "media", label: `${mentions} ${mentions === 1 ? "αναφορά" : "αναφορές"} στον Τύπο`, tone: "neutral" });
  return badges;
}

function recommendationTone(value: BidReportResponse["recommendation"]) {
  if (value === "BID") return "green" as const;
  if (value === "NO_BID") return "red" as const;
  return "amber" as const;
}

export function BidReportPanel({
  processId,
  onClose,
}: {
  processId: string;
  onClose: () => void;
}) {
  const [downloading, setDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const report = useCustom<BidReportResponse>({
    url: `/v1/bid-reports/${processId}`,
    method: "get",
    queryOptions: { retry: 1 },
  });
  const data = report.query.isSuccess ? report.result.data : null;

  async function download() {
    setDownloading(true);
    setDownloadError(null);
    try {
      await downloadApiFile(`/v1/bid-reports/${processId}/pdf`, `procintel-bid-report-${processId}.pdf`);
    } catch (error) {
      setDownloadError(getErrorMessage(error));
    } finally {
      setDownloading(false);
    }
  }

  return (
    <div className="bid-report-backdrop" role="presentation" onMouseDown={(event) => {
      if (event.currentTarget === event.target) onClose();
    }}>
      <section className="bid-report-drawer" role="dialog" aria-modal="true" aria-labelledby="bid-report-title">
        <header className="bid-report-header">
          <div>
            <span className="eyebrow">Committee report</span>
            <h2 id="bid-report-title">BID / NO-BID</h2>
          </div>
          <div>
            <button className="button button-secondary" type="button" onClick={() => void download()} disabled={!data || downloading}>
              {downloading ? <Loader2 className="spin" size={15} /> : <Download size={15} />}
              PDF
            </button>
            <button className="icon-button" type="button" onClick={onClose} aria-label="Κλείσιμο report"><X size={18} /></button>
          </div>
        </header>

        <div className="bid-report-body">
          {report.query.isLoading && <LoadingState label="Σύνθεση τεκμηριωμένης απόφασης" />}
          {report.query.isError && <ErrorState title="Δεν δημιουργήθηκε το BID / NO-BID report" error={report.query.error} />}
          {downloadError && <div className="form-error" role="alert">{downloadError}</div>}
          {data && (
            <>
              <section className={`bid-report-verdict verdict-${data.recommendation.toLocaleLowerCase()}`}>
                <div className="bid-report-verdict-score">
                  <strong>{Math.round(data.confidence)}</strong>
                  <span>confidence</span>
                </div>
                <div>
                  <Badge tone={recommendationTone(data.recommendation)}>{data.recommendation.replace("_", " ")}</Badge>
                  <h3>{data.title}</h3>
                  <p>{data.buyer_name ?? "Μη ταυτοποιημένος φορέας"} · {formatAmount(data.budget === null ? null : Number(data.budget), data.currency)} · {formatDate(data.deadline)}</p>
                </div>
              </section>

              <section className="bid-report-rationale">
                {data.recommendation_reasons.map((reason) => <p key={reason}><ShieldCheck size={15} />{reason}</p>)}
              </section>

              {data.bid_signals && (
                <section className="bid-report-signals" aria-labelledby="bid-report-signals-title">
                  <header>
                    <BarChart3 size={16} />
                    <h3 id="bid-report-signals-title">Μπορώ να κερδίσω;</h3>
                    <Badge tone={WINNABILITY[data.bid_signals.winnability].tone}>
                      {WINNABILITY[data.bid_signals.winnability].label}
                    </Badge>
                  </header>
                  <p className="bid-report-signals-scope">
                    Ομάδα σύγκρισης{" "}
                    {data.bid_signals.group_cpv ? (
                      <Link href={data.bid_signals.group_nuts
                        ? `/markets/${data.bid_signals.group_cpv}?nuts=${data.bid_signals.group_nuts}`
                        : `/markets/${data.bid_signals.group_cpv}`}>
                        {data.bid_signals.group}
                      </Link>
                    ) : data.bid_signals.group} · {data.bid_signals.group_size} αναθέσεις
                    από {formatDate(data.bid_signals.period_from)} έως {formatDate(data.bid_signals.as_of)} ·
                    ιστορικό {data.bid_signals.history_months} μηνών
                  </p>
                  <ul>
                    {data.bid_signals.signals.map((signal) => {
                      const rivals = signal.code === "W-06" && Array.isArray(signal.value.competitors)
                        ? (signal.value.competitors as Array<Record<string, unknown>>)
                        : null;
                      return (
                        <li key={signal.code} className={signal.status === "COMPUTABLE" ? undefined : "is-insufficient"}>
                          <span>{SIGNAL_LABELS[signal.code] ?? signal.code}</span>
                          {rivals ? (
                            <div>
                              <p>Συχνότεροι νικητές συγκρίσιμων διαγωνισμών (όχι επιβεβαιωμένοι προσφέροντες):</p>
                              <ol className="bid-report-rivals">
                                {rivals.map((rival) => {
                                  const regional = REGIONAL[String(rival.regional_rating)];
                                  const site = websiteLink(rival.website);
                                  const reasons = Array.isArray(rival.regional_reasons)
                                    ? (rival.regional_reasons as unknown[]).map(String)
                                    : [];
                                  return (
                                    <li key={String(rival.supplier_id)}>
                                      <strong>
                                        <Link href={`/companies/${encodeURIComponent(String(rival.supplier_id))}`}>
                                          {String(rival.supplier_name)}
                                        </Link>
                                      </strong>
                                      <small>
                                        {String(rival.wins)} νίκες · τελευταία {formatDate(String(rival.last_win))}
                                      </small>
                                      {regional ? <Badge tone={regional.tone}>{regional.label}</Badge> : null}
                                      {rival.won_at_buyer ? <Badge tone="amber">έχει κερδίσει εδώ</Badge> : null}
                                      {site ? <a href={site.href} target="_blank" rel="noreferrer nofollow">{site.label}</a> : null}
                                      {rivalWebBadges(rival).map((badge) => (
                                        <span key={badge.key} title={badge.title}>
                                          <Badge tone={badge.tone}>{badge.label}</Badge>
                                        </span>
                                      ))}
                                      {reasons.length ? <small className="bid-report-rival-why">{reasons.join(" · ")}</small> : null}
                                    </li>
                                  );
                                })}
                              </ol>
                            </div>
                          ) : (
                            <p>{signal.explanation}</p>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                </section>
              )}

              <section className="bid-report-fit" aria-label="Παράγοντες καταλληλότητας">
                {Object.entries(data.fit).map(([key, value]) => (
                  <div key={key}>
                    <span>{key}</span>
                    <strong>{Math.round(value)}</strong>
                    <i><b style={{ width: `${Math.max(2, value)}%` }} /></i>
                  </div>
                ))}
              </section>

              <div className="bid-report-columns">
                <section>
                  <header><AlertTriangle size={16} /><h3>Κίνδυνοι και blockers</h3><Badge tone={data.risks.length ? "amber" : "green"}>{data.risks.length}</Badge></header>
                  <div className="bid-report-list">
                    {data.risks.map((risk, index) => (
                      <div key={`${text(risk, "code")}-${index}`}>
                        <FileWarning size={14} />
                        <span><strong>{text(risk, "label")}</strong><small>{text(risk, "code")}</small></span>
                      </div>
                    ))}
                    {!data.risks.length && <p className="bid-report-clear"><CheckCircle2 size={15} />Δεν εντοπίστηκαν blockers.</p>}
                  </div>
                </section>
                <section>
                  <header><FileCheck2 size={16} /><h3>Υποχρεωτικές απαιτήσεις</h3><Badge>{data.mandatory_requirements.length}</Badge></header>
                  <div className="bid-report-list">
                    {data.mandatory_requirements.slice(0, 12).map((requirement, index) => (
                      <div key={`${text(requirement, "id")}-${index}`}>
                        <span className={`requirement-dot status-${text(requirement, "status").toLocaleLowerCase()}`} />
                        <span><strong>{text(requirement, "title")}</strong><small>{text(requirement, "requirement_type")} · {text(requirement, "status")}</small></span>
                        {requirement.evidence_page ? <Badge>p. {String(requirement.evidence_page)}</Badge> : null}
                      </div>
                    ))}
                  </div>
                </section>
              </div>

              <div className="bid-report-columns">
                <section>
                  <header><FileWarning size={16} /><h3>Πιστοποιητικά που λείπουν</h3><Badge tone={data.missing_certificates.length ? "red" : "green"}>{data.missing_certificates.length}</Badge></header>
                  <div className="bid-report-list">
                    {data.missing_certificates.map((certificate, index) => (
                      <div key={`${text(certificate, "id")}-${index}`}><FileWarning size={14} /><span><strong>{text(certificate, "title")}</strong><small>{text(certificate, "status")}</small></span></div>
                    ))}
                    {!data.missing_certificates.length && <p className="bid-report-clear"><CheckCircle2 size={15} />Δεν λείπει ταυτοποιημένο πιστοποιητικό.</p>}
                  </div>
                </section>
                <section>
                  <header><UsersRound size={16} /><h3>Incumbent και ανταγωνιστές</h3><Badge>{data.competitors.length}</Badge></header>
                  <div className="bid-report-list">
                    {data.competitors.map((competitor, index) => (
                      <div key={`${text(competitor, "name")}-${index}`}><UsersRound size={14} /><span><strong>{text(competitor, "name")}</strong><small>{text(competitor, "role")} · {Math.round(Number(competitor.confidence ?? 0) * 100)}%</small></span></div>
                    ))}
                  </div>
                </section>
              </div>

              <section className="bid-report-actions">
                <header><Target size={16} /><h3>Επόμενες ενέργειες</h3></header>
                <ol>
                  {data.next_actions.map((action, index) => (
                    <li key={`${action.type}-${index}`}><span>{index + 1}</span><strong>{action.label}</strong><Badge tone={action.priority === "URGENT" || action.priority === "HIGH" ? "amber" : "neutral"}>{action.priority}</Badge></li>
                  ))}
                </ol>
              </section>

              <section className="bid-report-evidence">
                <header><ShieldCheck size={16} /><h3>Επίσημα τεκμήρια</h3><Badge tone="blue">{data.evidence.length}</Badge></header>
                <div>
                  {data.evidence.map((evidence, index) => (
                    evidence.url ? (
                      <a key={`${text(evidence, "document_id")}-${index}`} href={String(evidence.url)} target="_blank" rel="noreferrer">
                        <FileCheck2 size={14} /><span><strong>{text(evidence, "label")}</strong><small>{text(evidence, "source_system")}</small></span>
                      </a>
                    ) : (
                      <span key={`${text(evidence, "document_id")}-${index}`}><FileCheck2 size={14} />{text(evidence, "label")}</span>
                    )
                  ))}
                </div>
              </section>

              <footer className="bid-report-limitations">
                {data.limitations.map((limitation) => <p key={limitation}>{limitation}</p>)}
                <time>Δημιουργήθηκε {new Intl.DateTimeFormat("el-GR", { dateStyle: "medium", timeStyle: "short" }).format(new Date(data.generated_at))}</time>
              </footer>
            </>
          )}
        </div>
      </section>
    </div>
  );
}
