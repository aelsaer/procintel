"use client";

import { useMemo, useState } from "react";
import { useCustom } from "@refinedev/core";
import Link from "next/link";
import {
  ArrowUpRight,
  BellOff,
  BellPlus,
  Building2,
  CalendarClock,
  ExternalLink,
  Network,
  RefreshCw,
  Route,
  UsersRound,
} from "lucide-react";

import { Badge, EmptyState, ErrorState, LoadingState, MetricCard } from "@/components/procurement-ui";
import {
  activeCpvPrefixes,
  activeKeywords,
  taxonomyMatchMode,
  workspaceFilterQuery,
  type BusinessScope,
} from "@/lib/business-scope";
import { api, type FrameworkListResponse, type FrameworkResponse } from "@/lib/api";
import { formatAmount } from "@/lib/format";

type FrameworkMode = "all" | "active" | "reopening" | "watched";
type FrameworkScopeMode = "profile" | "market";

const statusLabels: Record<FrameworkResponse["status"], string> = {
  ACTIVE: "Ενεργή",
  REOPENING: "Λήγει σύντομα",
  EXPIRED: "Έληξε",
  UNKNOWN: "Άγνωστη λήξη",
};

export function FrameworksWorkspace({ profile }: { profile: BusinessScope }) {
  const [mode, setMode] = useState<FrameworkMode>("all");
  const [noticeDays, setNoticeDays] = useState(90);
  const [emailAlerts, setEmailAlerts] = useState(false);
  const [scopeMode, setScopeMode] = useState<FrameworkScopeMode>("profile");
  const [pendingId, setPendingId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const query = useCustom<FrameworkListResponse>({
    url: "/v1/frameworks",
    method: "get",
    config: {
      query: {
        cpv_prefixes: activeCpvPrefixes(profile).join(","),
        keywords: activeKeywords(profile).join(","),
        taxonomy_match: taxonomyMatchMode(profile),
        excluded_cpv_prefixes: profile.excludedCpvPrefixes.join(","),
        excluded_keywords: profile.excludedKeywords.join(","),
        ...workspaceFilterQuery(profile),
        limit: 80,
      },
    },
    queryOptions: { retry: 1 },
  });
  const marketQuery = useCustom<FrameworkListResponse>({
    url: "/v1/frameworks",
    method: "get",
    config: {
      query: {
        ...workspaceFilterQuery(profile),
        limit: 80,
      },
    },
    queryOptions: {
      retry: 1,
      enabled: scopeMode === "market"
        || (query.query.isSuccess && query.result.data.frameworks.length === 0),
    },
  });
  const scopedResponse = query.query.isSuccess ? query.result.data : null;
  const marketResponse = marketQuery.query.isSuccess ? marketQuery.result.data : null;
  const showingMarketFallback = scopeMode === "profile"
    && scopedResponse !== null
    && scopedResponse.frameworks.length === 0;
  const response = scopeMode === "market" || showingMarketFallback
    ? marketResponse
    : scopedResponse;
  const frameworks = useMemo(() => {
    const rows = response?.frameworks ?? [];
    if (mode === "active") return rows.filter((item) => item.status === "ACTIVE");
    if (mode === "reopening") return rows.filter((item) => item.status === "REOPENING");
    if (mode === "watched") return rows.filter((item) => item.watched);
    return rows;
  }, [mode, response]);

  async function toggleWatch(item: FrameworkResponse) {
    setPendingId(item.act_id);
    setActionError(null);
    try {
      if (item.watched) await api.unwatchFramework(item.act_id);
      else await api.watchFramework(item.act_id, noticeDays, emailAlerts);
      await query.query.refetch();
      if (scopeMode === "market" || showingMarketFallback) {
        await marketQuery.query.refetch();
      }
    } catch (error) {
      setActionError(error instanceof Error ? error.message : "Η παρακολούθηση δεν ενημερώθηκε.");
    } finally {
      setPendingId(null);
    }
  }

  async function refreshFrameworks() {
    await query.query.refetch();
    if (scopeMode === "market" || showingMarketFallback) {
      await marketQuery.query.refetch();
    }
  }

  return (
    <div className="view-stack framework-view">
      <div className="view-heading">
        <div>
          <span className="eyebrow">Συμφωνίες-πλαίσιο</span>
          <h1>Συμφωνίες-πλαίσιο</h1>
        </div>
        <button className="icon-button" type="button" onClick={() => void refreshFrameworks()} title="Ανανέωση" aria-label="Ανανέωση συμφωνιών-πλαίσιο">
          <RefreshCw size={17} aria-hidden="true" />
        </button>
      </div>

      <section className="framework-summary" aria-label="Μετρήσεις συμφωνιών-πλαίσιο">
        <MetricCard label="Συμφωνίες" value={response?.summary.framework_count ?? "—"} icon={Route} tone="blue" />
        <MetricCard label="Λήγουν σύντομα" value={response?.summary.reopening_count ?? "—"} icon={CalendarClock} tone="amber" />
        <MetricCard label="Δαπάνη εκτελεστικών συμβάσεων" value={formatAmount(Number(response?.summary.realized_spend ?? 0))} icon={Network} tone="green" />
        <MetricCard label="Ανάδοχοι στη συμφωνία" value={response?.summary.supplier_count ?? "—"} icon={UsersRound} />
      </section>

      <div className="framework-toolbar">
        <label>Ειδοποίηση πριν τη λήξη <select value={noticeDays} onChange={(event) => setNoticeDays(Number(event.target.value))}>
          {[30, 60, 90, 180, 365].map((days) => <option key={days} value={days}>{days} ημέρες</option>)}
        </select></label>
        <label><input type="checkbox" checked={emailAlerts} onChange={(event) => setEmailAlerts(event.target.checked)} /> Email για νέες παρακολουθήσεις</label>
        <div className="segmented-control" aria-label="Φίλτρα συμφωνιών">
          <button type="button" className={scopeMode === "profile" ? "is-active" : ""} onClick={() => setScopeMode("profile")}>Για το προφίλ</button>
          <button type="button" className={scopeMode === "market" ? "is-active" : ""} onClick={() => setScopeMode("market")}>Όλη η αγορά</button>
        </div>
        <div className="segmented-control" aria-label="Κατάσταση συμφωνιών">
          {([
            ["all", "Όλες"],
            ["active", "Ενεργές"],
            ["reopening", "Λήγουν"],
            ["watched", "Παρακολουθώ"],
          ] as Array<[FrameworkMode, string]>).map(([value, label]) => (
            <button type="button" key={value} className={mode === value ? "is-active" : ""} onClick={() => setMode(value)}>
              {label}
            </button>
          ))}
        </div>
        <p><strong>Ανώτατο ποσό:</strong> {formatAmount(Number(response?.summary.ceiling_value ?? 0))} · δεν προσμετράται ως δαπάνη</p>
      </div>

      {actionError ? <p className="form-error" role="alert">{actionError}</p> : null}
      {showingMarketFallback && response?.frameworks.length ? <p className="scope-fallback-note" role="status">Δεν βρέθηκε συμφωνία για τους κωδικούς και τις λέξεις του προφίλ. Προβάλλονται οι συμφωνίες της επιλεγμένης περιόδου και περιοχής για διερεύνηση.</p> : null}
      {(query.query.isLoading || marketQuery.query.isLoading) && !response ? <LoadingState label="Ανάλυση συμφωνιών-πλαίσιο" /> : null}
      {scopeMode === "profile" && query.query.isError ? <ErrorState error={query.query.error} title="Δεν είναι διαθέσιμες οι συμφωνίες-πλαίσιο" /> : null}
      {(scopeMode === "market" || showingMarketFallback) && marketQuery.query.isError ? <ErrorState error={marketQuery.query.error} title="Δεν είναι διαθέσιμες οι συμφωνίες-πλαίσιο" /> : null}
      {response && !frameworks.length ? (
        <EmptyState title="Δεν βρέθηκαν συμφωνίες με αυτά τα φίλτρα" detail="Άλλαξε περίοδο ή περιοχή. Η ισχύς της συμφωνίας πρέπει να τέμνει το κοινό χρονικό διάστημα." />
      ) : null}

      {frameworks.length ? (
        <div className="framework-list">
          {frameworks.map((item) => (
            <article className="framework-row" key={item.act_id}>
              <div className="framework-score">
                <strong>{Math.round(item.relevance_score)}</strong>
                <small>ταίριασμα</small>
              </div>
              <div className="framework-main">
                <div className="badge-row">
                  <Badge tone={item.status === "REOPENING" ? "amber" : item.status === "ACTIVE" ? "green" : "neutral"}>
                    {statusLabels[item.status]}
                  </Badge>
                  {item.cpv_codes.slice(0, 3).map((code) => <Badge tone="blue" key={code}>CPV {code}</Badge>)}
                </div>
                <h2>{item.title}</h2>
                <p><Building2 size={14} />{item.buyer_name ?? "Μη ταυτοποιημένος φορέας"}</p>
                <div className="framework-economics">
                  <span><small>Πραγματική δαπάνη</small><strong>{formatAmount(Number(item.realized_spend))}</strong></span>
                  <span><small>Ανώτατο ποσό</small><strong>{formatAmount(Number(item.ceiling_amount ?? 0))}</strong></span>
                  <span><small>Εκτελεστικές συμβάσεις</small><strong>{item.call_off_count}</strong></span>
                  <span><small>Λήξη</small><strong>{item.valid_until ?? "—"}</strong></span>
                </div>
                <div className="framework-suppliers">
                  <small>Ανάδοχοι στη συμφωνία</small>
                  <div>
                    {item.suppliers.slice(0, 6).map((supplier) => (
                      <Link href={`/companies/${supplier.entity_id}`} key={`${supplier.entity_id}-${supplier.lot_identifier ?? ""}`}>
                        {supplier.name}
                      </Link>
                    ))}
                    {!item.suppliers.length ? <span>Δεν έχουν δημοσιευτεί ανάδοχοι</span> : null}
                    {item.suppliers.length > 6 ? <span>+{item.suppliers.length - 6}</span> : null}
                  </div>
                </div>
              </div>
              <div className="framework-actions">
                <button
                  className={`icon-button ${item.watched ? "is-active" : ""}`}
                  type="button"
                  onClick={() => void toggleWatch(item)}
                  disabled={pendingId === item.act_id}
                  title={item.watched ? "Αφαίρεση από την παρακολούθηση" : "Ειδοποίηση πριν τη λήξη"}
                  aria-label={item.watched ? `Αφαίρεση ${item.title} από την παρακολούθηση` : `Παρακολούθηση ${item.title}`}
                >
                  {item.watched ? <BellOff size={16} /> : <BellPlus size={16} />}
                </button>
                {item.official_url ? <a className="icon-button" href={item.official_url} target="_blank" rel="noreferrer" title="Επίσημη εγγραφή"><ExternalLink size={16} /></a> : null}
                {item.process_id ? <Link className="icon-button" href={`/processes/${item.process_id}`} title="Άνοιγμα διαδικασίας"><ArrowUpRight size={16} /></Link> : null}
              </div>
            </article>
          ))}
        </div>
      ) : null}

      {response ? <div className="framework-methodology">{response.methodology.map((line) => <span key={line}>{line}</span>)}</div> : null}
    </div>
  );
}
