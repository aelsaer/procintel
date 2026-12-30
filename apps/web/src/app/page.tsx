"use client";

import { FormEvent, useEffect, useMemo, useRef, useState } from "react";
import { useCustom, useLogout } from "@refinedev/core";
import Link from "next/link";
import dynamic from "next/dynamic";
import { CopilotTable } from "@/components/copilot-table";
import { OpportunityTable } from "@/components/opportunity-table";
import { useSearchParams } from "next/navigation";
import {
  Activity,
  AlertTriangle,
  ArrowUpRight,
  BarChart3,
  BellRing,
  CalendarClock,
  Bot,
  Bookmark,
  Building2,
  CheckCircle2,
  ChevronRight,
  Clock3,
  Database,
  Download,
  Euro,
  ExternalLink,
  FileSearch,
  Filter,
  Home,
  Landmark,
  ListTodo,
  LogOut,
  Globe2,
  MapPinned,
  MessageSquare,
  Plus,
  RefreshCw,
  ReceiptText,
  Search,
  Send,
  Sparkles,
  Target,
  UsersRound,
  X,
} from "lucide-react";
import { CompetitorsWorkspace } from "@/components/competitors-workspace";
import { AlertsWorkspace } from "@/components/alerts-workspace";
import { ExportsPanel } from "@/components/exports-panel";
import { RelationshipExplorer } from "@/components/relationship-explorer";
import { EntityReviewWorkspace } from "@/components/entity-review-workspace";
import { EuropeanIntelligence } from "@/components/european-intelligence";
import { MetricMethodologyDrawer } from "@/components/evidence-drawer";
import { DataCoveragePanel } from "@/components/data-coverage-panel";
import { CompanyFacts } from "@/components/company-facts";
import { OnboardingExperience } from "@/components/onboarding-experience";
import { FrameworksWorkspace } from "@/components/frameworks-workspace";
import { SectorProfilePicker } from "@/components/sector-profile-picker";
import {
  Badge,
  EmptyState,
  ErrorState,
  IconLabel,
  LoadingState,
  MetricCard,
} from "@/components/procurement-ui";
import {
  type AssistantTable,
  type GeocodedLocationAnalyticsResponse,
  type DataFreshnessResponse,
  type BusinessProfileResponse,
  type ProfileTermResponse,
  type MarketDashboardResponse,
  type OpportunityIntelligenceResponse,
  type PipelineItemResponse,
  type ProcurementSignalResponse,
  type SavedSearchResponse,
  type MarketOverviewResponse,
  type RegionActivityResponse,
  type RegionAnalyticsResponse,
  type RelevanceFeedbackResponse,
  type ComingUpResponse,
  type DirectAwardWatchResponse,
  type RiskIndicatorResponse,
  type SearchResponse,
  type SearchResultItem,
  type TopBuyerResponse,
  type TopSupplierResponse,
  api,
} from "@/lib/api";
import {
  activeCpvPrefixes,
  activeKeywords,
  businessScopeFingerprint,
  businessScopeQuery,
  workspaceFilterQuery,
  type BusinessScope,
} from "@/lib/business-scope";
import { codeLabel } from "@/lib/labels";
import { viewHref } from "@/components/app-sidebar";
import { GREEK_REGIONS, nutsName } from "@/lib/regions";

const InteractiveGreeceMap = dynamic(
  () => import("@/components/greece-nuts-map").then((module) => module.GreeceNutsMap),
  {
    ssr: false,
    loading: () => (
      <div className="leaflet-map-shell" data-map-status="loading">
        <div className="leaflet-map-canvas" data-testid="greece-nuts-map" />
        <div className="map-loading">Φόρτωση χάρτη…</div>
      </div>
    ),
  },
);

type HealthResponse = { status: string };
type QueryKind = "ADA" | "ADAM" | "AFM" | "TEXT" | "EMPTY";
type WorkspaceView = "home" | "opportunities" | "alerts" | "competitors" | "frameworks" | "analytics" | "archive";
const WORKSPACE_VIEWS: WorkspaceView[] = ["home", "opportunities", "alerts", "competitors", "frameworks", "analytics", "archive"];
type OpportunityMode = "radar" | "direct" | "coming" | "signals" | "pipeline";
type ProfileUpdatePhase = "idle" | "saving" | "scoring" | "ready" | "error";

type BusinessProfile = BusinessScope;

type ProfileSuggestion = {
  label: string;
  cpvPrefix: string;
  keyword: string;
  evidence: string;
  confidence?: number;
};

type ChatMessage = {
  id: number;
  role: "user" | "system";
  text: string;
  tables?: AssistantTable[];
  suggestions?: string[];
  /** Numbers in the answer no calculation returned; shown as a warning. */
  unverified?: string[];
  /** The rows the answer showed with their ids, sent back so "ο πρώτος" can be found. */
  memory?: string;
};

const COPILOT_WELCOME_ID = 1;
// The server reads the last 8 messages; a few more cost nothing.
const COPILOT_HISTORY = 10;

type MapRegion = {
  code: string;
  name: string;
  shortName: string;
};

const SCOPE_PREFERENCES_KEY = "procintel_workspace_scope_preferences";
const SCOPE_PREFERENCES_VERSION_KEY = "procintel_workspace_scope_version";

function isoDay(day: Date): string {
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${day.getFullYear()}-${pad(day.getMonth() + 1)}-${pad(day.getDate())}`;
}

/** The last 30 days up to today. The calendar month was empty on the 1st; twelve months would be
 * better for "who wins" but competitor and region analytics time out on it (measured 24 Dec). */
function lastThirtyDays(reference = new Date()): { dateFrom: string; dateTo: string } {
  const start = new Date(reference.getFullYear(), reference.getMonth(), reference.getDate() - 29);
  return { dateFrom: isoDay(start), dateTo: isoDay(reference) };
}

/** The workspace filters without the period: the open-tender list is about deadlines, not dates. */
function openTenderFilterQuery(profile: BusinessProfile): Record<string, string | number> {
  const query = workspaceFilterQuery(profile);
  delete query.date_from;
  delete query.date_to;
  return query;
}

/** A whole calendar month, as the old default saved it. */
function isWholeMonth(dateFrom: unknown, dateTo: unknown): boolean {
  if (typeof dateFrom !== "string" || typeof dateTo !== "string" || !/^\d{4}-\d{2}-01$/.test(dateFrom)) return false;
  const [year, month] = dateFrom.split("-").map(Number);
  return dateTo === isoDay(new Date(year, month, 0));
}

const DEFAULT_PERIOD = lastThirtyDays();

const DEFAULT_PROFILE: BusinessProfile = {
  keyword: "",
  keywords: [],
  cpvPrefix: "",
  cpvPrefixes: [],
  excludedCpvPrefixes: [],
  excludedKeywords: [],
  nutsCode: "",
  municipality: "",
  amountMin: "0",
  ...DEFAULT_PERIOD,
  companyAfm: "",
  bidCost: "",
  marginPct: "",
  bidDayRate: "",
};

/** "1.500" and "1500,50" as typed in Greece; null when empty or not a number. */
function parseEuros(value: string | undefined): number | null {
  const text = String(value ?? "").replace(/[\s.€]/g, "").replace(",", ".");
  const parsed = Number(text);
  return text && Number.isFinite(parsed) && parsed >= 0 ? parsed : null;
}

function parsePercent(value: string | undefined): number | null {
  const text = String(value ?? "").replace(/[\s%]/g, "").replace(",", ".");
  const parsed = Number(text);
  return text && Number.isFinite(parsed) && parsed >= 0 && parsed <= 100 ? parsed : null;
}

function savedNumber(value: number | string | null): string {
  return value === null ? "" : String(Number(value));
}

const NUTS_REGIONS: MapRegion[] = GREEK_REGIONS;

function toNumber(value: number | string | null | undefined): number | null {
  if (value === null || value === undefined || value === "") return null;
  const parsed = typeof value === "number" ? value : Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function normalizeText(value: string): string {
  return value
    .toLocaleLowerCase("el-GR")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "");
}

function inferRegionCode(description: string): string {
  const normalized = normalizeText(description);
  const match = NUTS_REGIONS.find((region) => {
    return normalizeText(region.name).split(" ").some((part) => part.length > 4 && normalized.includes(part));
  });
  return match?.code ?? "";
}

function resultHref(item: SearchResultItem): string | null {
  if (item.process_id) return `/processes/${item.process_id}`;
  const identifier = item.identifier_value ?? item.adam;
  return identifier ? `/contracts/${encodeURIComponent(identifier)}` : null;
}

function detectQueryKind(value: string): QueryKind {
  const normalized = value.trim().toUpperCase();
  if (!normalized) return "EMPTY";
  if (/^\d{2}(REQ|PROC|AWRD|SYMV|PAY)[A-Z0-9]{6,}$/.test(normalized)) return "ADAM";
  if (/^[0-9A-ZΑ-Ω]{6,12}-[0-9A-ZΑ-Ω]{3,5}$/u.test(normalized)) return "ADA";
  if (/^\d{9}$/.test(normalized)) return "AFM";
  return "TEXT";
}

function queryKindLabel(kind: QueryKind): string {
  const labels: Record<QueryKind, string> = {
    ADA: "ΑΔΑ",
    ADAM: "ΑΔΑΜ",
    AFM: "ΑΦΜ",
    TEXT: "Λεκτικό τίτλου",
    EMPTY: "Αρχείο",
  };
  return labels[kind];
}

function actTypeLabel(actType: string): string {
  const labels: Record<string, string> = {
    REQUEST: "Αίτημα",
    APPROVED_REQUEST: "Έγκριση",
    NOTICE: "Προκήρυξη",
    AWARD: "Ανάθεση",
    CONTRACT: "Σύμβαση",
    AMENDMENT: "Τροποποίηση",
    CANCELLATION: "Ακύρωση",
    PAYMENT: "Πληρωμή",
    DIAVGEIA_DECISION: "Απόφαση",
    TED_NOTICE: "TED",
  };
  return labels[actType] ?? actType;
}

function shortDate(value: string | null | undefined): string {
  if (!value) return "—";
  const [year, month, day] = value.slice(0, 10).split("-");
  return day && month && year ? `${day}/${month}/${year}` : value;
}

function formatDate(value: string | null | undefined): string {
  if (!value) return "χωρίς ημερομηνία";
  return new Intl.DateTimeFormat("el-GR", { dateStyle: "medium" }).format(new Date(value));
}

// An unknown or not-yet-loaded figure shows as "—", never as a zero that looks like an answer.
function formatNumber(value: number | string | null | undefined): string {
  const numeric = toNumber(value);
  if (numeric === null) return "—";
  return new Intl.NumberFormat("el-GR").format(numeric);
}

function formatCurrency(value: number | string | null | undefined): string {
  const numeric = toNumber(value);
  if (numeric === null) return "—";
  return new Intl.NumberFormat("el-GR", {
    style: "currency",
    currency: "EUR",
    maximumFractionDigits: 0,
  }).format(numeric);
}

function compactCurrency(value: number | string | null | undefined): string {
  const numeric = toNumber(value);
  if (numeric === null) return "—";
  return new Intl.NumberFormat("el-GR", {
    style: "currency",
    currency: "EUR",
    notation: "compact",
    maximumFractionDigits: 1,
  }).format(numeric);
}

function loadScopePreferences(): Partial<BusinessProfile> {
  if (typeof window === "undefined") return {};
  try {
    const preferences = JSON.parse(
      window.localStorage.getItem(SCOPE_PREFERENCES_KEY) ?? "{}",
    ) as Partial<BusinessProfile> & { rollingPeriod?: boolean };
    const version = window.localStorage.getItem(SCOPE_PREFERENCES_VERSION_KEY);
    // Version 3: the default became the last 30 days. A saved calendar month was the old
    // default (saved whenever the scope was applied), so it moves to the new one once.
    const oldDefault = version !== "3" && isWholeMonth(preferences.dateFrom, preferences.dateTo);
    window.localStorage.setItem(SCOPE_PREFERENCES_VERSION_KEY, "3");
    const { rollingPeriod, ...saved } = preferences;
    return oldDefault || rollingPeriod ? { ...saved, ...lastThirtyDays() } : saved;
  } catch {
    return {};
  }
}

function saveScopePreferences(profile: BusinessProfile) {
  if (typeof window === "undefined") return;
  const rolling = lastThirtyDays();
  window.localStorage.setItem(SCOPE_PREFERENCES_KEY, JSON.stringify({
    nutsCode: profile.nutsCode,
    municipality: profile.municipality,
    dateFrom: profile.dateFrom,
    dateTo: profile.dateTo,
    // The default window moves with the days; a period the owner picked stays put.
    rollingPeriod: profile.dateFrom === rolling.dateFrom && profile.dateTo === rolling.dateTo,
    companyAfm: profile.companyAfm,
  }));
  window.localStorage.setItem(SCOPE_PREFERENCES_VERSION_KEY, "3");
}

function marketQuery(profile: BusinessProfile, limit?: number): Record<string, string | number> {
  const query: Record<string, string | number> = {
    ...businessScopeQuery(profile),
    date_from: profile.dateFrom,
    date_to: profile.dateTo,
  };
  if (limit) query.limit = limit;
  return query;
}

function competitorsQuery(profile: BusinessProfile): Record<string, string | number> {
  return {
    ...businessScopeQuery(profile),
    limit: 30,
  };
}

function regionName(code: string): string {
  if (!code) return "Όλη η Ελλάδα";
  const normalized = code.toUpperCase();
  return (
    NUTS_REGIONS.find((region) => normalized === region.code || normalized.startsWith(region.code) || region.code.startsWith(normalized))?.name ?? code
  );
}

function resolveRegionCode(code: string): string {
  if (!code) return "";
  const normalized = code.toUpperCase();
  return (
    NUTS_REGIONS.find((region) => normalized === region.code || normalized.startsWith(region.code) || region.code.startsWith(normalized))?.code ?? normalized
  );
}

function WorkspaceScopeBar({
  profile,
  onApply,
  onEdit,
}: {
  profile: BusinessProfile;
  onApply: (scope: Pick<BusinessProfile, "nutsCode" | "municipality" | "dateFrom" | "dateTo">) => void;
  onEdit: () => void;
}) {
  const cpvPrefixes = activeCpvPrefixes(profile);
  const keywords = activeKeywords(profile);
  const [draft, setDraft] = useState({
    nutsCode: profile.nutsCode,
    municipality: profile.municipality,
    dateFrom: profile.dateFrom,
    dateTo: profile.dateTo,
  });
  // On a phone the filters fold behind one button, so the list is on the first screen.
  const [open, setOpen] = useState(false);
  const invalidRange = Boolean(draft.dateFrom && draft.dateTo && draft.dateFrom > draft.dateTo);
  const changed = (
    draft.nutsCode !== profile.nutsCode
    || draft.municipality !== profile.municipality
    || draft.dateFrom !== profile.dateFrom
    || draft.dateTo !== profile.dateTo
  );

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!invalidRange) onApply(draft);
  }

  return (
    <section className="workspace-scope-bar" aria-label="Ενεργά φίλτρα" data-open={open ? "true" : "false"}>
      <div className="workspace-scope-title">
        <Target size={15} aria-hidden="true" />
        <span><strong>Ενεργό προφίλ</strong><small>ισχύει σε όλες τις σελίδες</small></span>
        <button type="button" className="scope-toggle" aria-expanded={open} aria-controls="workspace-scope-controls" onClick={() => setOpen(!open)}>
          {open ? "Κλείσιμο" : "Φίλτρα"}
        </button>
      </div>
      <div className="workspace-scope-chips">
        {cpvPrefixes.slice(0, 4).map((prefix) => <span key={prefix}>CPV {prefix}</span>)}
        {cpvPrefixes.length > 4 && <span>+{cpvPrefixes.length - 4} CPV</span>}
        {keywords.slice(0, 3).map((keyword) => <span key={keyword}>{keyword}</span>)}
        {!cpvPrefixes.length && !keywords.length && <span>Όλες οι κατηγορίες</span>}
      </div>
      <form id="workspace-scope-controls" className="workspace-scope-controls" onSubmit={submit}>
        <label>
          <span>Περιοχή</span>
          <select
            aria-label="Περιοχή, για όλες τις σελίδες"
            value={resolveRegionCode(draft.nutsCode)}
            onChange={(event) => setDraft({ ...draft, nutsCode: event.target.value, municipality: "" })}
          >
            <option value="">Όλη η Ελλάδα</option>
            {NUTS_REGIONS.map((region) => <option key={region.code} value={region.code}>{region.name}</option>)}
          </select>
        </label>
        <label>
          <span>Δήμος / νομός</span>
          <input
            aria-label="Δήμος ή νομός, για όλες τις σελίδες"
            value={draft.municipality}
            onChange={(event) => setDraft({ ...draft, municipality: event.target.value })}
            placeholder="Προαιρετικά"
          />
        </label>
        <label>
          <span>Από</span>
          <input
            aria-label="Κοινή ημερομηνία από"
            type="date"
            value={draft.dateFrom}
            onChange={(event) => setDraft({ ...draft, dateFrom: event.target.value })}
          />
        </label>
        <label>
          <span>Έως</span>
          <input
            aria-label="Κοινή ημερομηνία έως"
            type="date"
            min={draft.dateFrom || undefined}
            value={draft.dateTo}
            onChange={(event) => setDraft({ ...draft, dateTo: event.target.value })}
          />
        </label>
        <button className="button button-primary workspace-scope-apply" type="submit" disabled={!changed || invalidRange}>
          <CheckCircle2 size={15} aria-hidden="true" />
          Εφαρμογή
        </button>
      </form>
      <button className="workspace-profile-edit" type="button" onClick={onEdit}>Προφίλ</button>
      {invalidRange && <p className="workspace-scope-error" role="alert">Η ημερομηνία λήξης πρέπει να είναι μετά την έναρξη.</p>}
    </section>
  );
}

function suggestionsFromTerms(terms: ProfileTermResponse[], keywordFallback = ""): ProfileSuggestion[] {
  const inferredKeyword = terms.find((term) => term.term_type === "KEYWORD" && term.is_active)?.value ?? keywordFallback;
  return terms
    .filter((term) => term.term_type === "CPV_PREFIX" && term.is_active)
    .map((term) => ({
      label: term.label,
      cpvPrefix: term.value,
      keyword: inferredKeyword || term.label,
      evidence: term.reason,
      confidence: term.confidence,
    }));
}

function suggestionsFromProfile(saved: BusinessProfileResponse): ProfileSuggestion[] {
  const suggestions = suggestionsFromTerms(saved.terms, saved.keywords[0] ?? "");
  const classifiedPrefixes = new Set(suggestions.map((suggestion) => suggestion.cpvPrefix));
  for (const cpvPrefix of saved.cpv_prefixes) {
    if (classifiedPrefixes.has(cpvPrefix)) continue;
    suggestions.push({
      label: `CPV ${cpvPrefix}`,
      cpvPrefix,
      keyword: saved.keywords[0] ?? "",
      evidence: "Αποθηκευμένη στόχευση του εταιρικού προφίλ",
      confidence: 1,
    });
  }
  return suggestions;
}

function SearchResultCard({ item }: { item: SearchResultItem }) {
  const href = resultHref(item);
  const identifierScheme = item.identifier_scheme ?? (item.adam ? "ADAM" : null);
  const identifierValue = item.identifier_value ?? item.adam;
  const isExact = item.match_type === "EXACT_IDENTIFIER";
  const matchLabel = item.match_type === "EXACT_IDENTIFIER"
    ? "Ακριβής ταύτιση"
    : item.match_type === "EXACT_ENTITY_IDENTIFIER"
      ? "Ακριβές ΑΦΜ"
      : item.match_type === "EXACT_PHRASE"
        ? "Ακριβές λεκτικό"
        : "Όλοι οι όροι";

  return (
    <article className="result-card">
      <div className="result-type-icon" aria-hidden="true">
        {item.process_id ? <Landmark size={20} /> : <FileSearch size={20} />}
      </div>
      {href ? (
        <Link className="result-card-body-link" href={href}>
          <div className="result-main">
            <div className="result-badges">
              <Badge tone={isExact ? "green" : "blue"}>{matchLabel}</Badge>
              <Badge>{actTypeLabel(item.act_type)}</Badge>
              {identifierScheme && <Badge tone={identifierScheme === "ADA" ? "amber" : "neutral"}>{identifierScheme}</Badge>}
            </div>
            <h3>{item.title ?? "Χωρίς τίτλο"}</h3>
            <div className="result-meta">
              {identifierValue && <span>{identifierValue}</span>}
              {item.buyer_name && <span>{item.buyer_name}</span>}
              {item.cpv_codes.slice(0, 3).map((code) => <span key={code}>CPV {code}</span>)}
              {item.process_id && <span>Process {item.process_id}</span>}
            </div>
          </div>
        </Link>
      ) : (
        <div className="result-main">
        <div className="result-badges">
          <Badge tone={isExact ? "green" : "blue"}>{matchLabel}</Badge>
          <Badge>{actTypeLabel(item.act_type)}</Badge>
          {identifierScheme && <Badge tone={identifierScheme === "ADA" ? "amber" : "neutral"}>{identifierScheme}</Badge>}
        </div>
        <h3>{item.title ?? "Χωρίς τίτλο"}</h3>
        <div className="result-meta">
          {identifierValue && <span>{identifierValue}</span>}
          {item.buyer_name && <span>{item.buyer_name}</span>}
          {item.cpv_codes.slice(0, 3).map((code) => <span key={code}>CPV {code}</span>)}
          {item.process_id && <span>Process {item.process_id}</span>}
        </div>
      </div>
      )}
      <div className="result-source-actions">
        {item.official_url && (
          <a className="icon-button" href={item.official_url} target="_blank" rel="noreferrer" aria-label="Άνοιγμα επίσημης εγγραφής" title="Επίσημη εγγραφή">
            <ExternalLink size={16} aria-hidden="true" />
          </a>
        )}
        {item.document_url && (
          <a className="icon-button" href={item.document_url} target="_blank" rel="noreferrer" aria-label="Άνοιγμα εγγράφου προκήρυξης" title="Έγγραφο προκήρυξης">
            <Download size={16} aria-hidden="true" />
          </a>
        )}
        {href && (
          <Link className="icon-button" href={href} aria-label="Άνοιγμα στην πλατφόρμα" title="Άνοιγμα στην πλατφόρμα">
            <ArrowUpRight size={17} aria-hidden="true" />
          </Link>
        )}
      </div>
    </article>
  );
}

const OPPORTUNITY_MODES: Array<{ mode: OpportunityMode; label: string; icon: typeof Home }> = [
  { mode: "radar", label: "Διαγωνισμοί", icon: Target },
  { mode: "direct", label: "Πριν την απευθείας ανάθεση", icon: Clock3 },
  { mode: "coming", label: "Τι έρχεται", icon: CalendarClock },
  { mode: "signals", label: "Πρώιμα σήματα", icon: Activity },
  { mode: "pipeline", label: "Παρακολούθηση", icon: ListTodo },
];


function ProfileHome({
  profile,
  appliedProfile,
  description,
  descriptionChanged,
  suggestions,
  onDescriptionChange,
  onProfileChange,
  onApply,
  onOpenSources,
  updatePhase,
  classifying,
  feedback,
  savedAt,
  dirty,
  companyRecords,
  bidEstimates,
}: {
  profile: BusinessProfile;
  appliedProfile: BusinessProfile;
  description: string;
  descriptionChanged: boolean;
  suggestions: ProfileSuggestion[];
  onDescriptionChange: (value: string) => void;
  onProfileChange: (profile: BusinessProfile) => void;
  onApply: () => void;
  onOpenSources: () => void;
  updatePhase: ProfileUpdatePhase;
  classifying: boolean;
  feedback: string | null;
  savedAt: string | null;
  dirty: boolean;
  companyRecords: string[];
  bidEstimates: { dayRate: number; marginPct: number; marginYear: number | null } | null;
}) {
  const updating = updatePhase === "saving" || updatePhase === "scoring";
  const [manualCpv, setManualCpv] = useState("");

  function setField(
    key: "nutsCode" | "municipality" | "amountMin" | "dateFrom" | "dateTo" | "companyAfm" | "bidCost" | "marginPct"
      | "bidDayRate",
    value: string,
  ) {
    onProfileChange({ ...profile, [key]: value });
  }

  function applySuggestion(suggestion: ProfileSuggestion) {
    const selected = profile.cpvPrefixes.includes(suggestion.cpvPrefix);
    const currentSuggestionCpvs = new Set(suggestions.map((item) => item.cpvPrefix));
    const currentSuggestionKeywords = new Set(suggestions.map((item) => item.keyword));
    const baselineCpvs = descriptionChanged && !selected
      ? profile.cpvPrefixes.filter((prefix) => currentSuggestionCpvs.has(prefix))
      : profile.cpvPrefixes;
    const cpvPrefixes = selected
      ? baselineCpvs.filter((prefix) => prefix !== suggestion.cpvPrefix)
      : Array.from(new Set([...baselineCpvs, suggestion.cpvPrefix]));
    const existingKeywords = activeKeywords(profile);
    const baselineKeywords = descriptionChanged && !selected
      ? existingKeywords.filter((keyword) => currentSuggestionKeywords.has(keyword))
      : existingKeywords;
    const keywords = selected
      ? baselineKeywords.filter((keyword) => keyword !== suggestion.keyword)
      : Array.from(new Set([...baselineKeywords, suggestion.keyword]));
    onProfileChange({
      ...profile,
      keyword: keywords.join(", "),
      keywords,
      cpvPrefixes,
      cpvPrefix: cpvPrefixes[0] ?? "",
    });
  }

  function addManualCpv() {
    const value = manualCpv.replace(/[^\d]/g, "").slice(0, 8);
    if (!value) return;
    const cpvPrefixes = Array.from(new Set([...profile.cpvPrefixes, value]));
    onProfileChange({
      ...profile,
      cpvPrefix: cpvPrefixes[0] ?? "",
      cpvPrefixes,
    });
    setManualCpv("");
  }

  function removeCpv(prefix: string) {
    const cpvPrefixes = profile.cpvPrefixes.filter((value) => value !== prefix);
    onProfileChange({
      ...profile,
      cpvPrefix: cpvPrefixes[0] ?? "",
      cpvPrefixes,
    });
  }

  function removeKeyword(keyword: string) {
    const keywords = activeKeywords(profile).filter((value) => value !== keyword);
    onProfileChange({ ...profile, keyword: keywords.join(", "), keywords });
  }

  return (
    <div className="home-workspace">
      <header className="home-heading">
        <div>
          <span className="eyebrow">Εταιρικό προφίλ</span>
          <h1>Δραστηριότητα και μόνιμη στόχευση</h1>
          <p>Το προφίλ ισχύει για Ευκαιρίες, Ανταγωνισμό, Ειδοποιήσεις και Αναλύσεις. Οι αλλαγές εφαρμόζονται μόνο μετά από ρητή επιβεβαίωση.</p>
        </div>
        <div className="radar-state" aria-label="Κατάσταση αναζήτησης ευκαιριών">
          <span className="live-dot" aria-hidden="true" />
          <div>
            <strong>Αναζήτηση ενεργή</strong>
            <small>
              {activeKeywords(appliedProfile)[0] || "Όλες οι κατηγορίες"}
              {" · "}
              {appliedProfile.municipality || regionName(appliedProfile.nutsCode)}
            </small>
          </div>
        </div>
      </header>

      <div className="profile-governance-note">
        <AlertTriangle size={17} aria-hidden="true" />
        <span><strong>Κεντρική ρύθμιση</strong><small>Επίλεξε όλα τα αντικείμενα που καλύπτει σταθερά η επιχείρηση. Οι προσωρινές λέξεις αναζήτησης μπαίνουν στις Ευκαιρίες και δεν αλλάζουν το εταιρικό προφίλ.</small></span>
        <Badge tone={dirty ? "amber" : "green"}>{dirty ? "Μη αποθηκευμένες αλλαγές" : "Αποθηκευμένο"}</Badge>
      </div>

      <SectorProfilePicker profile={profile} onApply={onProfileChange} />

      <section className="radar-builder" aria-labelledby="profile-builder-title">
        <div className="radar-editor">
          <div className="editor-heading">
            <span className="editor-icon" aria-hidden="true"><Sparkles size={18} /></span>
            <div>
              <h2 id="profile-builder-title">Προφίλ δραστηριότητας</h2>
              <p>Γράψε προϊόντα και υπηρεσίες. Οι προτάσεις δεν ενεργοποιούνται χωρίς δική σου επιλογή.</p>
            </div>
          </div>
          <label className="profile-description">
            <span className="sr-only">Περιγραφή δραστηριότητας</span>
            <textarea
              value={description}
              onChange={(event) => onDescriptionChange(event.target.value)}
              placeholder="Περιγράψτε τα προϊόντα, τις υπηρεσίες, τα έργα και τις ειδικότητες της επιχείρησης."
            />
          </label>
          <div className="classification-state" role="status" aria-live="polite">
            {classifying ? <><RefreshCw size={14} className="is-spinning" /> Ανάλυση περιγραφής…</> : suggestions.length ? <><CheckCircle2 size={14} /> {suggestions.length} κατηγορίες εντοπίστηκαν</> : "Πρόσθεσε προϊόντα ή υπηρεσίες για αυτόματη κατηγοριοποίηση."}
          </div>
          <div className="tag-suggestions" role="group" aria-label="Προτεινόμενες κατηγορίες CPV">
            {suggestions.map((suggestion) => (
              <button
                key={suggestion.label}
                type="button"
                className={profile.cpvPrefixes.includes(suggestion.cpvPrefix) ? "is-selected" : ""}
                onClick={() => applySuggestion(suggestion)}
                title={suggestion.evidence}
              >
                <span className="tag-check" aria-hidden="true"><CheckCircle2 size={15} /></span>
                <span><strong>{suggestion.label}</strong><small>CPV {suggestion.cpvPrefix}{suggestion.confidence ? ` · ${Math.round(suggestion.confidence * 100)}%` : ""}</small></span>
              </button>
            ))}
          </div>
          <div className="profile-selection-editor">
            <div>
              <span className="selection-label">Επιλεγμένες κατηγορίες CPV</span>
              <div className="profile-token-list" aria-label="Επιλεγμένοι κωδικοί CPV">
                {profile.cpvPrefixes.map((prefix) => (
                  <button key={prefix} type="button" onClick={() => removeCpv(prefix)} title={`Αφαίρεση CPV ${prefix}`}>
                    CPV {prefix}<X size={13} aria-hidden="true" />
                  </button>
                ))}
                {!profile.cpvPrefixes.length && <small>Δεν έχει επιλεγεί CPV.</small>}
              </div>
            </div>
            <div className="manual-cpv-control">
              <label htmlFor="manual-cpv">Προσθήκη CPV</label>
              <div>
                <input
                  id="manual-cpv"
                  inputMode="numeric"
                  value={manualCpv}
                  onChange={(event) => setManualCpv(event.target.value.replace(/[^\d]/g, "").slice(0, 8))}
                  onKeyDown={(event) => {
                    if (event.key === "Enter") {
                      event.preventDefault();
                      addManualCpv();
                    }
                  }}
                  placeholder="π.χ. 77312000"
                />
                <button className="icon-button" type="button" onClick={addManualCpv} disabled={!manualCpv} aria-label="Προσθήκη CPV">
                  <Plus size={16} aria-hidden="true" />
                </button>
              </div>
            </div>
          </div>
        </div>

        <aside className="radar-target" aria-label="Στόχευση">
          <div className="target-heading">
            <span>Στόχευση</span>
            <Badge tone="green">προεπισκόπηση</Badge>
          </div>
          <label className="target-field">
            <span>Αντικείμενα / λέξεις-κλειδιά, χωρισμένα με κόμμα</span>
            <input
              aria-label="Λέξη-κλειδί"
              value={profile.keyword}
              onChange={(event) => {
                const keywords = Array.from(new Set(
                  event.target.value.split(",").map((value) => value.trim()).filter(Boolean),
                ));
                onProfileChange({ ...profile, keyword: event.target.value, keywords });
              }}
            />
          </label>
          <label className="target-field">
            <span>Περιφέρεια</span>
            <select
              value={resolveRegionCode(profile.nutsCode)}
              onChange={(event) => onProfileChange({
                ...profile,
                nutsCode: event.target.value,
                municipality: "",
              })}
            >
              <option value="">Όλη η Ελλάδα</option>
              {NUTS_REGIONS.map((region) => <option key={region.code} value={region.code}>{region.name}</option>)}
            </select>
          </label>
          <div className="target-summary">
            <span><strong>{profile.cpvPrefixes.length || (profile.cpvPrefix ? 1 : "Όλα")}</strong><small>ενεργοί CPV</small></span>
            <span><strong>{formatCurrency(profile.amountMin)}</strong><small>ελάχιστη αξία</small></span>
          </div>
          {profile.cpvPrefixes.length > 0 && (
            <div className="active-cpv-list" aria-label="Ενεργοί κωδικοί CPV">
              {profile.cpvPrefixes.map((prefix) => (
                <button key={prefix} type="button" onClick={() => removeCpv(prefix)}>
                  CPV {prefix}<X size={12} aria-hidden="true" />
                </button>
              ))}
            </div>
          )}
          {activeKeywords(profile).length > 0 && (
            <div className="active-cpv-list active-keyword-list" aria-label="Ενεργές λέξεις κλειδιά">
              {activeKeywords(profile).map((keyword) => (
                <button key={keyword} type="button" onClick={() => removeKeyword(keyword)}>
                  {keyword}<X size={12} aria-hidden="true" />
                </button>
              ))}
            </div>
          )}
          <button className="button button-primary radar-apply" type="button" onClick={onApply} disabled={updating || classifying || !dirty}>
            <Target size={17} aria-hidden="true" />
            {updatePhase === "saving" ? "Αποθήκευση προφίλ…" : updatePhase === "scoring" ? "Ενημέρωση ευκαιριών…" : dirty ? "Έλεγχος και εφαρμογή" : "Το προφίλ είναι ενημερωμένο"}
            <ChevronRight size={17} aria-hidden="true" />
          </button>
          {feedback && <small className={`profile-feedback is-${updatePhase}`} role={updatePhase === "error" ? "alert" : "status"}>{feedback}</small>}
          {savedAt && <small className="profile-saved-state">Αποθηκεύτηκε {formatDate(savedAt)}</small>}
        </aside>
      </section>

      <details className="advanced-profile profile-economics">
        <summary><Euro size={16} aria-hidden="true" /> Η εταιρεία σας: ΑΦΜ, κόστος προσφοράς και κέρδος</summary>
        <p>
          Με το ΑΦΜ, η εκτίμηση ξέρει πού έχετε ήδη δουλέψει: τις δικές σας ανανεώσεις, τους φορείς που σας ξέρουν, και δεν σας βάζει στους ανταγωνιστές σας.
          Με το κόστος και το κέρδος, λέει αν ένας διαγωνισμός μπορεί να βγάλει το κόστος της προσφοράς σας.
        </p>
        <div className="compact-fields">
          <label className="field-control">
            <span>ΑΦΜ της εταιρείας σας</span>
            <input inputMode="numeric" maxLength={9} value={profile.companyAfm} onChange={(event) => setField("companyAfm", event.target.value.replace(/\D/g, ""))} placeholder="9 ψηφία" />
            {profile.companyAfm === appliedProfile.companyAfm && profile.companyAfm.length === 9 && (
              <small className="field-hint">
                {companyRecords.length
                  ? `Στα δεδομένα: ${companyRecords.join(", ")}`
                  : "Δεν βρέθηκαν συμβάσεις με αυτό το ΑΦΜ στα δεδομένα."}
              </small>
            )}
          </label>
          <label className="field-control">
            <span>Κόστος μιας προσφοράς σε διαγωνισμό (€)</span>
            <input inputMode="decimal" value={profile.bidCost ?? ""} onChange={(event) => setField("bidCost", event.target.value)} placeholder="κενό: εκτίμηση ανά διαγωνισμό" />
            <small className="field-hint">
              Κενό: το κόστος εκτιμάται για κάθε διαγωνισμό από τις ημέρες εργασίας που θέλει και την εγγυητική.
            </small>
          </label>
          <label className="field-control">
            <span>Κόστος μιας ημέρας εργασίας για προσφορά (€)</span>
            <input inputMode="decimal" value={profile.bidDayRate ?? ""} onChange={(event) => setField("bidDayRate", event.target.value)} placeholder={bidEstimates ? `κενό: ${formatCurrency(bidEstimates.dayRate)}` : "π.χ. 160"} />
            <small className="field-hint">Μισθός και εισφορές για μία ημέρα· χρησιμοποιείται όταν το κόστος προσφοράς είναι κενό.</small>
          </label>
          <label className="field-control">
            <span>Τι σας μένει από μια σύμβαση (%)</span>
            <input inputMode="decimal" value={profile.marginPct ?? ""} onChange={(event) => setField("marginPct", event.target.value)} placeholder={bidEstimates ? `κενό: ${`${formatNumber(Math.round(bidEstimates.marginPct))}%`}` : "π.χ. 12"} />
            {bidEstimates && (
              <small className="field-hint">
                {bidEstimates.marginYear
                  ? `Κενό: ${`${formatNumber(Math.round(bidEstimates.marginPct))}%`}, τα κέρδη προ φόρων στο σύνολο των εσόδων σας το ${bidEstimates.marginYear} (ισολογισμός ΓΕΜΗ).`
                  : `Κενό: ${`${formatNumber(Math.round(bidEstimates.marginPct))}%`}, υπόθεση· οι λογαριασμοί σας δεν έχουν διαβαστεί.`}
              </small>
            )}
          </label>
        </div>
      </details>

      <details className="advanced-profile">
        <summary><Filter size={16} aria-hidden="true" /> Προηγμένα φίλτρα αγοράς</summary>
        <div className="compact-fields">
          <label className="field-control">
            <span>Ελάχιστο ποσό</span>
            <input inputMode="numeric" value={profile.amountMin} onChange={(event) => setField("amountMin", event.target.value)} />
          </label>
          <label className="field-control">
            <span>Δήμος / πόλη εκτέλεσης</span>
            <input value={profile.municipality} onChange={(event) => setField("municipality", event.target.value)} placeholder="π.χ. Ηράκλειο" />
          </label>
          <label className="field-control">
            <span>Από</span>
            <input type="date" value={profile.dateFrom} onChange={(event) => setField("dateFrom", event.target.value)} />
          </label>
          <label className="field-control">
            <span>Έως</span>
            <input type="date" value={profile.dateTo} onChange={(event) => setField("dateTo", event.target.value)} />
          </label>
          <label className="field-control">
            <span>Εξαιρούμενες λέξεις</span>
            <input
              value={profile.excludedKeywords.join(", ")}
              onChange={(event) => onProfileChange({
                ...profile,
                excludedKeywords: event.target.value.split(",").map((value) => value.trim()).filter(Boolean),
              })}
              placeholder="π.χ. υλικό, εκτυπωτές"
            />
          </label>
          <label className="field-control">
            <span>Εξαιρούμενοι CPV</span>
            <input
              value={profile.excludedCpvPrefixes.join(", ")}
              onChange={(event) => onProfileChange({
                ...profile,
                excludedCpvPrefixes: event.target.value
                  .split(",")
                  .map((value) => value.replace(/\D/g, "").slice(0, 8))
                  .filter(Boolean),
              })}
              placeholder="π.χ. 302, 480"
            />
          </label>
        </div>
      </details>

      <CompanyFacts afm={appliedProfile.companyAfm} />

      <DataCoveragePanel compact onOpen={onOpenSources} />

    </div>
  );
}

function GreeceMap({
  focusCode,
  locations,
  overview,
  regions,
  expandedArchive,
  onFocus,
}: {
  focusCode: string;
  locations: GeocodedLocationAnalyticsResponse[];
  overview: MarketOverviewResponse | null;
  regions: RegionAnalyticsResponse[];
  expandedArchive: boolean;
  onFocus: (code: string) => void;
}) {
  const rankedRegions = [...regions].sort((left, right) => right.act_count - left.act_count);
  const maximum = Math.max(...rankedRegions.map((region) => region.act_count), 1);

  return (
    <section className="geo-intelligence" aria-labelledby="geo-intelligence-title">
      <div className="geo-map-column">
        <div className="geo-heading">
          <div>
            <span className="eyebrow">Γεωγραφική εικόνα</span>
            <h2 id="geo-intelligence-title">Περιφέρειες και τόποι εκτέλεσης</h2>
          </div>
          {expandedArchive ? <Badge tone="amber">συνολική φορτωμένη βάση</Badge> : null}
          <div className="map-legend" aria-label="Ένταση πράξεων">
            <span>λιγότερες</span><i /><i /><i /><i /><span>περισσότερες</span>
            <b aria-hidden="true" /><span>τόπος εκτέλεσης</span>
          </div>
        </div>
        <InteractiveGreeceMap focusCode={focusCode} locations={locations} regions={regions} onFocus={onFocus} />
      </div>
      <aside className="region-intelligence" aria-label="Κατάταξη περιφερειών">
        <div className="region-ranking">
          {(rankedRegions.length
            ? rankedRegions.map((region) => ({ nuts_code: region.nuts_code, region_name: region.region_name, act_count: region.act_count as number | null }))
            : NUTS_REGIONS.map((region) => ({ nuts_code: region.code, region_name: region.name, act_count: null as number | null }))
          ).map((region) => (
            <button
              key={region.nuts_code}
              type="button"
              className={focusCode === region.nuts_code ? "is-active" : ""}
              onClick={() => onFocus(region.nuts_code)}
            >
              <span><strong>{region.region_name ?? nutsName(region.nuts_code) ?? region.nuts_code}</strong></span>
              <span className="region-count"><strong>{formatNumber(region.act_count)}</strong><i style={{ width: `${Math.max(((region.act_count ?? 0) / maximum) * 100, 3)}%` }} /></span>
            </button>
          ))}
        </div>
        <p className="geo-coverage"><Database size={14} /> {formatNumber(overview?.acts_with_precise_geo)} ακριβή σημεία · {formatNumber(overview?.acts_with_geo)} με γεωγραφικό σήμα</p>
      </aside>
    </section>
  );
}

function RegionActivityPanel({
  focusCode,
  rows,
  loading,
  error,
  actType,
  onActTypeChange,
  quickFilter,
  onQuickFilterChange,
}: {
  focusCode: string;
  rows: RegionActivityResponse[];
  loading: boolean;
  error: unknown;
  actType: "CONTRACT" | "OPPORTUNITY" | "ALL";
  onActTypeChange: (value: "CONTRACT" | "OPPORTUNITY" | "ALL") => void;
  quickFilter: string;
  onQuickFilterChange: (value: string) => void;
}) {
  const selected = NUTS_REGIONS.find((region) => region.code === resolveRegionCode(focusCode)) ?? null;

  return (
    <section className="region-activity-panel" aria-labelledby="region-activity-title">
      <div className="section-heading compact-heading">
        <div>
          <span className="eyebrow">Δραστηριότητα περιοχής</span>
          <h2 id="region-activity-title">{selected?.name ?? "Όλη η Ελλάδα"} — τι υπάρχει εδώ</h2>
        </div>
        <div className="segmented-control" aria-label="Τύπος πράξης">
          <button type="button" className={actType === "CONTRACT" ? "is-active" : ""} onClick={() => onActTypeChange("CONTRACT")}>Συμβάσεις</button>
          <button type="button" className={actType === "OPPORTUNITY" ? "is-active" : ""} onClick={() => onActTypeChange("OPPORTUNITY")}>Προκηρύξεις</button>
          <button type="button" className={actType === "ALL" ? "is-active" : ""} onClick={() => onActTypeChange("ALL")}>Όλα</button>
        </div>
      </div>
      <div className="region-activity-filter">
        <Search size={15} aria-hidden="true" />
        <input
          type="text"
          value={quickFilter}
          onChange={(event) => onQuickFilterChange(event.target.value)}
          placeholder="Αναζήτηση ανά κωδικό CPV ή λέξη-κλειδί στον τίτλο…"
          aria-label="Αναζήτηση δραστηριότητας περιοχής ανά κωδικό CPV ή λέξη-κλειδί"
        />
      </div>
      {Boolean(error) && <ErrorState error={error} title="Δεν ήταν δυνατή η φόρτωση της δραστηριότητας περιοχής" />}
      {!error && loading && <LoadingState label="Ανάγνωση δραστηριότητας περιοχής" />}
      {!error && !loading && !rows.length && (
        <EmptyState title="Δεν βρέθηκαν εγγραφές" detail="Δοκιμάστε διαφορετικό τύπο πράξης, κωδικό CPV ή λέξη-κλειδί." />
      )}
      {!error && !loading && rows.length > 0 && (
        <div className="compact-list region-activity-list">
          {rows.map((row) => (
            <Link className="compact-row region-activity-row" key={row.act_id} href={row.process_id ? `/processes/${row.process_id}` : "#"}>
              <FileSearch size={15} aria-hidden="true" />
              <span>
                <strong>{row.title ?? "Χωρίς τίτλο"}</strong>
                <small>{row.buyer_name ?? "Άγνωστος φορέας"} · {codeLabel(row.act_type)} · {row.cpv_codes[0] ?? "χωρίς CPV"}</small>
              </span>
              <span className="region-activity-amount">
                <strong>{compactCurrency(row.amount_gross)}</strong>
                <small>{formatDate(row.event_date)}</small>
              </span>
            </Link>
          ))}
        </div>
      )}
    </section>
  );
}

function SupplierLeaderboard({ suppliers, loading }: { suppliers: TopSupplierResponse[]; loading: boolean }) {
  if (loading) return <LoadingState label="Φόρτωση αναδόχων" />;
  if (!suppliers.length) return <EmptyState title="Δεν υπάρχουν καταγεγραμμένοι ανάδοχοι" detail="Τα στοιχεία θα εμφανιστούν όταν φορτωθούν συμβάσεις της αγοράς." />;

  const maxValue = Math.max(...suppliers.map((supplier) => toNumber(supplier.recorded_value) ?? 0), 1);

  return (
    <div className="leaderboard compact-leaderboard">
      {suppliers.slice(0, 6).map((supplier, index) => {
        const value = toNumber(supplier.recorded_value) ?? 0;
        return (
          <Link className="supplier-row" key={supplier.supplier_id} href={`/companies/${supplier.supplier_id}`}>
            <span className="supplier-rank">{index + 1}</span>
            <span className="supplier-main">
              <strong>{supplier.supplier_name}</strong>
              <small>{supplier.afm ? `ΑΦΜ ${supplier.afm}` : "Χωρίς ΑΦΜ"}</small>
              <span className="supplier-bar" style={{ ["--bar-width" as string]: `${Math.max((value / maxValue) * 100, 4)}%` }} />
            </span>
            <span className="supplier-value">
              <strong>{compactCurrency(value)}</strong>
              <small>{supplier.act_count} συμβάσεις</small>
            </span>
          </Link>
        );
      })}
    </div>
  );
}

function BuyerLeaderboard({ buyers, loading }: { buyers: TopBuyerResponse[]; loading: boolean }) {
  if (loading) return <LoadingState label="Φόρτωση φορέων" />;
  if (!buyers.length) return <EmptyState title="Δεν υπάρχουν καταγεγραμμένοι φορείς" detail="Τα στοιχεία θα εμφανιστούν όταν φορτωθούν συμβάσεις της αγοράς." />;

  const maxValue = Math.max(...buyers.map((buyer) => toNumber(buyer.recorded_value) ?? 0), 1);

  return (
    <div className="leaderboard compact-leaderboard">
      {buyers.slice(0, 6).map((buyer, index) => {
        const value = toNumber(buyer.recorded_value) ?? 0;
        return (
          <Link className="supplier-row" key={buyer.buyer_id} href={`/buyers/${buyer.buyer_id}`}>
            <span className="supplier-rank">{index + 1}</span>
            <span className="supplier-main">
              <strong>{buyer.buyer_name}</strong>
              <small>{buyer.supplier_count} προμηθευτές</small>
              <span className="supplier-bar" style={{ ["--bar-width" as string]: `${Math.max((value / maxValue) * 100, 4)}%` }} />
            </span>
            <span className="supplier-value">
              <strong>{compactCurrency(value)}</strong>
              <small>{buyer.act_count} συμβάσεις</small>
            </span>
          </Link>
        );
      })}
    </div>
  );
}

function percentRange(values: Array<number | null>): string | null {
  const known = values.filter((value): value is number => value !== null).map((value) => Math.round(value));
  if (!known.length) return null;
  const low = Math.min(...known);
  const high = Math.max(...known);
  return low === high ? `${low}%` : `${low}–${high}%`;
}

function buyerDirectHistory(item: DirectAwardWatchResponse): string {
  if (!item.buyer_direct_awards) return "Ο φορέας δεν έδωσε άλλη απευθείας ανάθεση σε αυτό το αντικείμενο τον τελευταίο χρόνο";
  const top = item.top_supplier_is_you ? "εσάς" : item.top_supplier_name ?? "άγνωστος ανάδοχος";
  if (item.buyer_direct_awards === 1) return `Τον τελευταίο χρόνο ο φορέας έδωσε μία απευθείας ανάθεση σε αυτό το αντικείμενο, σε ${top}`;
  const who = item.buyer_suppliers === 1
    ? `όλες σε ${top}`
    : `σε ${item.buyer_suppliers} αναδόχους, συχνότερα σε ${top} (${item.top_supplier_awards})`;
  return `Τον τελευταίο χρόνο ο φορέας έδωσε ${item.buyer_direct_awards} απευθείας αναθέσεις σε αυτό το αντικείμενο, ${who}`;
}

/** How often repeats went to a newcomer, for the rows that say "μάλλον μένει". */
function repeatBasis(items: DirectAwardWatchResponse[]): string {
  const locked = items.slice(0, 8).filter((item) => item.likely_current_supplier && item.repeat_new_supplier_pct != null);
  if (!locked.length) return "";
  const share = percentRange(locked.map((item) => item.repeat_new_supplier_pct ?? null));
  return ` Όταν ένας φορέας ξαναγοράζει κάτι που έχει αγοράσει, εταιρεία νέα για αυτόν το πήρε μόνο στο ${share} των περιπτώσεων· γι' αυτό αυτά τα αιτήματα εμφανίζονται στο τέλος.`;
}

/** What the buyer bought before that this request repeats, if anything. */
function repeatNote(item: DirectAwardWatchResponse): { text: string; tone: "yours" | "locked" | "info" } | null {
  if (!item.earlier_signed_on) return null;
  const when = formatDate(item.earlier_signed_on);
  if (item.earlier_is_you) return { text: `Συνέχεια δικής σας σύμβασης: ο φορέας αγόρασε το ίδιο από εσάς στις ${when}`, tone: "yours" };
  const names = item.earlier_supplier_names ?? [];
  const who = names.length ? names.slice(0, 2).join(", ") + (names.length > 2 ? " κ.ά." : "") : "άλλον προμηθευτή";
  if (item.likely_current_supplier) {
    return { text: `Μάλλον μένει στον τωρινό προμηθευτή: ο φορέας αγόρασε το ίδιο από ${who} στις ${when}`, tone: "locked" };
  }
  return { text: `Ο φορέας αγόρασε κάτι παρόμοιο από ${who} στις ${when}`, tone: "info" };
}

/** Requests for funds that will most likely be given without a tender: the moment to ask to be invited. */
function DirectAwardSection({ items, loading, error = null }: { items: DirectAwardWatchResponse[]; loading: boolean; error?: unknown }) {
  const basis = items[0];
  const direct = percentRange(items.map((item) => item.direct_pct));
  const uninvited = percentRange(items.map((item) => item.uninvited_pct));
  const newInvited = percentRange(items.map((item) => item.new_supplier_pct_invited));
  const newUninvited = percentRange(items.map((item) => item.new_supplier_pct_uninvited));
  const inviteDays = percentRange(items.map((item) => item.invite_days))?.replaceAll("%", "");
  return (
    <section className="home-opportunities direct-award" aria-labelledby="direct-award-title">
      <div className="section-heading compact-heading">
        <div><span className="eyebrow">Πριν την απευθείας ανάθεση</span><h2 id="direct-award-title">Αιτήματα που μάλλον θα δοθούν χωρίς διαγωνισμό</h2></div>
      </div>
      {loading && <LoadingState label="Αναζήτηση πρόσφατων αιτημάτων" />}
      {Boolean(error) && <ErrorState error={error} title="Δεν φορτώθηκαν τα αιτήματα" />}
      {!loading && !error && !items.length && (
        <EmptyState
          title="Κανένα πρόσφατο αίτημα στο αντικείμενό σας δεν περιμένει απευθείας ανάθεση"
          detail="Εμφανίζονται αιτήματα για δαπάνη σε ποσά όπου η απευθείας ανάθεση είναι ο κανόνας, όσο δεν έχει βγει ακόμη πρόσκληση ή σύμβαση."
        />
      )}
      {!loading && items.length > 0 && (
        <>
          <div className="home-opportunity-list">
            {items.slice(0, 8).map((item) => (
              <Link key={item.request_act_id} className="home-opportunity-row" href={`/processes/${item.process_id}`}>
                <span className="home-opportunity-copy">
                  <strong>{item.title ?? "Χωρίς τίτλο"}</strong>
                  <small><Building2 size={13} /> {item.buyer_name ?? "Άγνωστος φορέας"}</small>
                  <small>Αίτημα {formatDate(item.requested_on)} · {buyerDirectHistory(item)}</small>
                  {repeatNote(item) && (
                    <small className={`repeat-note is-${repeatNote(item)?.tone}`}>{repeatNote(item)?.text}</small>
                  )}
                </span>
                <span className="home-opportunity-meta">
                  <strong>{formatCurrency(item.amount)}</strong>
                  <small><Clock3 size={13} /> σύμβαση συνήθως έως {formatDate(item.expected_to)}</small>
                </span>
                <ChevronRight size={17} aria-hidden="true" />
              </Link>
            ))}
          </div>
          {basis && (
            <p className="coming-up-basis">
              Αιτήματα για δαπάνη στο αντικείμενο και την περιοχή σας, χωρίς πρόσκληση ή σύμβαση ακόμη. Ποσά χωρίς ΦΠΑ.
              {basis.measured_since && basis.measured_until ? ` Από τα αιτήματα αυτού του ποσού (${formatDate(basis.measured_since)} – ${formatDate(basis.measured_until)}) που έφτασαν σε σύμβαση,` : " Από τα αιτήματα αυτού του ποσού που έφτασαν σε σύμβαση,"}
              {` το ${direct} δόθηκε με απευθείας ανάθεση.`}
              {inviteDays ? ` Συνήθως ο φορέας δημοσιεύει πρόσκληση για προσφορές ${inviteDays} ημέρες μετά το αίτημα· στο ${uninvited} δεν δημοσιεύει καμία.` : ` Στο ${uninvited} δεν δημοσιεύεται πρόσκληση.`}
              {newInvited && newUninvited ? ` Με πρόσκληση, το ${newInvited} πήγε σε ανάδοχο που ο φορέας δεν είχε ξαναχρησιμοποιήσει· χωρίς πρόσκληση, μόνο το ${newUninvited}.` : ""}
              {" "}Ζητήστε από τον φορέα να σας στείλει την πρόσκληση.
              {" "}Οι εκτελεστικές συμβάσεις συμφωνιών-πλαισίου δεν εμφανίζονται, γιατί τις παίρνουν μόνο τα μέλη της συμφωνίας.
              {repeatBasis(items)}
            </p>
          )}
        </>
      )}
    </section>
  );
}

function ComingUpSection({ items, loading, error = null }: { items: ComingUpResponse[]; loading: boolean; error?: unknown }) {
  const basis = items[0];
  return (
    <section className="home-opportunities coming-up" aria-labelledby="coming-up-title">
      <div className="section-heading compact-heading">
        <div><span className="eyebrow">Τι έρχεται</span><h2 id="coming-up-title">Μπορεί να ξαναγίνουν τους επόμενους 3 μήνες</h2></div>
      </div>
      {loading && <LoadingState label="Αναζήτηση συμβάσεων που κλείνουν χρόνο" />}
      {Boolean(error) && <ErrorState error={error} title="Δεν φορτώθηκαν οι συμβάσεις που κλείνουν χρόνο" />}
      {!loading && !error && !items.length && (
        <EmptyState
          title="Καμία ετήσια σύμβαση στο αντικείμενό σας δεν κλείνει χρόνο τους επόμενους 3 μήνες"
          detail="Εμφανίζονται μόνο ετήσιες συμβάσεις υπηρεσιών: μόνο σε αυτές η επέτειος προβλέπει πότε ξαναγίνεται η ανάθεση."
        />
      )}
      {!loading && items.length > 0 && (
        <>
          <div className="home-opportunity-list">
            {items.slice(0, 8).map((item) => (
              <Link key={item.contract_act_id} className="home-opportunity-row" href={`/processes/${item.announced_process_id ?? item.process_id}`}>
                <span className="home-opportunity-copy">
                  <strong>{item.title ?? "Χωρίς τίτλο"}</strong>
                  <small><Building2 size={13} /> {item.buyer_name ?? "Άγνωστος φορέας"}</small>
                  <small>
                    Προηγούμενη σύμβαση, {formatDate(item.signed_on)}: {item.supplier_name ?? "άγνωστος ανάδοχος"}
                    {item.supplier_count > 1 ? " και άλλοι" : ""}
                    {item.announced_process_id ? " · ο φορέας έχει ήδη προκηρύξει κάτι παρόμοιο" : ""}
                  </small>
                </span>
                <span className="home-opportunity-meta">
                  <strong>{formatCurrency(item.amount)}</strong>
                  <small><Clock3 size={13} /> {formatDate(item.expected_from)} – {formatDate(item.expected_to)}</small>
                </span>
                <ChevronRight size={17} aria-hidden="true" />
              </Link>
            ))}
          </div>
          {basis && (
            <p className="coming-up-basis">
              Ετήσιες συμβάσεις υπηρεσιών στο αντικείμενο και την περιοχή σας που κλείνουν χρόνο από την υπογραφή τους.
              Από {formatNumber(basis.sample)} τέτοιες συμβάσεις του 2025, το {Math.round(basis.signed_again_pct)}% ξαναϋπογράφηκε
              με παρόμοιο ποσό μέσα σε έναν μήνα από την επέτειο (το {Math.round(basis.before_pct)}% τους δύο μήνες πριν)
              {basis.same_supplier_pct !== null ? `, και το ${Math.round(basis.same_supplier_pct)}% από αυτές με τον ίδιο ανάδοχο` : ""}.
              Δεν είναι βεβαιότητα: είναι η στιγμή να μιλήσετε με τον φορέα.
            </p>
          )}
        </>
      )}
    </section>
  );
}

const RISK_INDICATOR_LABELS: Record<string, string> = {
  HIGH_BUYER_CONCENTRATION: "Υψηλή συγκέντρωση αναθέσεων",
  REPEAT_SAME_CONTRACTOR: "Επαναλαμβανόμενος ανάδοχος",
  FEW_DISTINCT_SUPPLIERS: "Λίγοι διαθέσιμοι προμηθευτές",
  REPEATED_MODIFICATIONS: "Επαναλαμβανόμενες τροποποιήσεις",
  LARGE_VALUE_INCREASE: "Μεγάλη αύξηση αξίας",
  UNUSUAL_AWARD_TO_CONTRACT_DELAY: "Ασυνήθιστη καθυστέρηση ανάθεσης→σύμβασης",
  COMPANY_INACTIVE_IN_LATER_SNAPSHOT: "Ανενεργή εταιρεία σε ενεργή σύμβαση",
};

function confidenceTone(confidence: string): "green" | "amber" | "neutral" {
  if (confidence === "HIGH") return "green";
  if (confidence === "MEDIUM") return "amber";
  return "neutral";
}

function RiskIndicatorsPanel({ indicators, loading }: { indicators: RiskIndicatorResponse[]; loading: boolean }) {
  if (loading) return <LoadingState label="Υπολογισμός δεικτών ρίσκου" />;
  if (!indicators.length) return <EmptyState title="Δεν εντοπίστηκαν ασυνήθιστα μοτίβα" detail="Κανένας δείκτης δεν ξεπέρασε το ελάχιστο δείγμα ή το όριο σύγκρισής του." />;

  return (
    <div className="compact-list risk-indicator-list">
      {indicators.slice(0, 8).map((indicator, index) => (
        <div className="compact-row risk-indicator-row" key={`${indicator.indicator_type}-${index}`}>
          <AlertTriangle size={15} />
          <span>
            <strong>{RISK_INDICATOR_LABELS[indicator.indicator_type] ?? indicator.indicator_type}</strong>
            <small>{indicator.message}</small>
          </span>
          <Badge tone={confidenceTone(indicator.confidence)}>{indicator.confidence}</Badge>
        </div>
      ))}
    </div>
  );
}

function MarketOperations({ data }: { data: MarketDashboardResponse | null }) {
  if (!data) return <LoadingState label="Σύνθεση δεικτών αγοράς" />;
  const modificationRate = Number(data.modifications.modification_rate ?? 0) * 100;
  const paymentRatio = Number(data.payment_execution.average_execution_ratio ?? 0) * 100;

  return (
    <section className="market-operations" aria-labelledby="market-operations-title">
      <div className="section-heading compact-heading">
        <div><span className="eyebrow">Λειτουργία της αγοράς</span><h2 id="market-operations-title">Κύκλος και μεταβολές</h2></div>
      </div>
      <div className="analytics-metrics analytics-metrics-secondary">
        <MetricCard label="Τροποποιημένες" value={`${modificationRate.toFixed(1)}%`} detail={`${formatNumber(data.modifications.modified_contracts)} συμβάσεις`} icon={RefreshCw} tone="amber" />
        <MetricCard label="Κάλυψη πληρωμών" value={`${paymentRatio.toFixed(1)}%`} detail={`${formatNumber(data.payment_execution.unknown_coverage)} χωρίς κάλυψη`} icon={ReceiptText} tone="green" />
        <MetricCard label="Από προκήρυξη σε ανάθεση" value={`${formatNumber(data.cycle_time.notice_to_award_days)} ημέρες`} detail={`${formatNumber(data.cycle_time.processes_observed)} διαδικασίες`} icon={Clock3} tone="blue" />
      </div>
      <div className="market-operation-tables">
        <div>
          <h3>Μίγμα διαδικασιών</h3>
          <div className="compact-list">
            {data.procedure_mix.slice(0, 6).map((row) => <div className="compact-row" key={String(row.procedure_type)}><Activity size={15} /><span>{String(row.procedure_type)}</span><strong>{formatNumber(row.contract_count)}</strong></div>)}
            {!data.procedure_mix.length && <EmptyState title="Δεν υπάρχουν ώριμα δεδομένα διαδικασιών" />}
          </div>
        </div>
        <div>
          <h3>Χρηματοδότηση και τρέχοντες ανάδοχοι</h3>
          <div className="compact-list">
            <div className="compact-row"><Database size={15} /><span>Χρηματοδοτούμενα έργα</span><strong>{formatNumber(data.signals.funding_projects)}</strong></div>
            <div className="compact-row"><Euro size={15} /><span>Καταγεγραμμένος προϋπολογισμός</span><strong>{compactCurrency(data.signals.funding_budget)}</strong></div>
            <div className="compact-row"><Target size={15} /><span>Ενδείξεις τρέχοντος αναδόχου</span><strong>{formatNumber(data.signals.incumbents)}</strong></div>
          </div>
        </div>
      </div>
    </section>
  );
}

function AnalyticsCopilot({
  messages,
  input,
  onInputChange,
  onSubmit,
  onAsk,
  busy,
}: {
  messages: ChatMessage[];
  input: string;
  onInputChange: (value: string) => void;
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
  onAsk: (question: string) => void;
  busy: boolean;
}) {
  const lastId = messages[messages.length - 1]?.id;
  const logRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const log = logRef.current;
    if (log) log.scrollTop = log.scrollHeight;
  }, [messages]);

  return (
    <section className="copilot-panel" aria-labelledby="copilot-title">
      <div className="copilot-heading">
        <div>
          <span className="eyebrow">Βοηθός</span>
          <h2 id="copilot-title">Ρώτα τα δεδομένα</h2>
        </div>
        <Badge tone="amber">με βάση τα δεδομένα</Badge>
      </div>
      <div className="chat-log" ref={logRef} aria-live="polite">
        {messages.map((message) => (
          <div key={message.id} className={`chat-message chat-${message.role}`}>
            <span className="chat-avatar" aria-hidden="true">
              {message.role === "system" ? <Bot size={16} /> : <MessageSquare size={16} />}
            </span>
            <div className="chat-body">
              <p>{message.text}</p>
              {message.unverified?.length ? (
                <small className="chat-warning">
                  Δεν επιβεβαιώθηκαν από τους υπολογισμούς: {message.unverified.join(", ")}. Δες τους πίνακες.
                </small>
              ) : null}
              {message.tables?.map((table, index) => <CopilotTable key={`${message.id}-${index}`} table={table} />)}
              {message.id === lastId && message.suggestions?.length ? (
                <div className="chat-suggestions" aria-label="Προτεινόμενες ερωτήσεις">
                  {message.suggestions.map((suggestion) => (
                    <button key={suggestion} type="button" onClick={() => onAsk(suggestion)} disabled={busy}>
                      {suggestion}
                    </button>
                  ))}
                </div>
              ) : null}
            </div>
          </div>
        ))}
        {busy ? <p className="chat-thinking">Ψάχνω στα δεδομένα…</p> : null}
      </div>
      <form className="chat-form" onSubmit={onSubmit}>
        <label className="sr-only" htmlFor="analytics-question">
          Ερώτηση
        </label>
        <input
          id="analytics-question"
          value={input}
          onChange={(event) => onInputChange(event.target.value)}
          placeholder="π.χ. Ποιοι ΑΦΜ πήραν τα περισσότερα; Δείξε Κρήτη στον χάρτη."
        />
        <button className="icon-button" type="submit" aria-label="Αποστολή ερώτησης" disabled={busy}>
          {busy ? <RefreshCw className="spin" size={17} aria-hidden="true" /> : <Send size={17} aria-hidden="true" />}
        </button>
      </form>
    </section>
  );
}

export default function IntelligencePage() {
  const searchParams = useSearchParams();
  const archiveInputRef = useRef<HTMLInputElement>(null);
  const focusArchiveRef = useRef(false);
  const openArchiveRef = useRef<() => void>(() => undefined);
  const initialArchiveQuery = searchParams.get("q") ?? "";
  const requestedView = searchParams.get("view") as WorkspaceView | null;
  const [profileDraft, setProfileDraft] = useState<BusinessProfile>(DEFAULT_PROFILE);
  const [appliedProfile, setAppliedProfile] = useState<BusinessProfile>(DEFAULT_PROFILE);
  // The view lives in the URL (/?view=…), so the sidebar on every page links to it and Back works.
  const activeView: WorkspaceView = searchParams.get("q") ? "archive" : requestedView && WORKSPACE_VIEWS.includes(requestedView) ? requestedView : "opportunities";
  function setActiveView(view: WorkspaceView) {
    if (view === activeView) return;
    // Native history: Next syncs useSearchParams without a server round trip.
    window.history.pushState(null, "", viewHref(view));
  }
  const [archiveInput, setArchiveInput] = useState(initialArchiveQuery);
  const [archiveQuery, setArchiveQuery] = useState(initialArchiveQuery);
  const [hiddenSavedSearchIds, setHiddenSavedSearchIds] = useState<string[]>([]);
  const [companyDescription, setCompanyDescription] = useState("");
  const [appliedDescription, setAppliedDescription] = useState("");
  const [appliedProfileVersion, setAppliedProfileVersion] = useState(1);
  const [profileConfirmationOpen, setProfileConfirmationOpen] = useState(false);
  const [descriptionRevision, setDescriptionRevision] = useState(0);
  const [profileSuggestions, setProfileSuggestions] = useState<ProfileSuggestion[]>([]);
  const [profileClassifying, setProfileClassifying] = useState(false);
  const [profileUpdatePhase, setProfileUpdatePhase] = useState<ProfileUpdatePhase>("idle");
  const [profileFeedback, setProfileFeedback] = useState<string | null>(null);
  const [profileSavedAt, setProfileSavedAt] = useState<string | null>(null);
  const [profileHydrated, setProfileHydrated] = useState(false);
  const [assistantLocations, setAssistantLocations] = useState<GeocodedLocationAnalyticsResponse[]>([]);
  const [assistantBusy, setAssistantBusy] = useState(false);
  const [opportunityMode, setOpportunityMode] = useState<OpportunityMode>("radar");
  const [opportunitySearchInput, setOpportunitySearchInput] = useState("");
  const [opportunitySearch, setOpportunitySearch] = useState("");
  const [analyticsMode, setAnalyticsMode] = useState<"market" | "geography" | "europe" | "relationships" | "sources" | "exports">("geography");
  const [archiveMode, setArchiveMode] = useState<"search" | "review">("search");
  const [mapFocusCode, setMapFocusCode] = useState("");
  const [regionActivityActType, setRegionActivityActType] = useState<"CONTRACT" | "OPPORTUNITY" | "ALL">("CONTRACT");
  const [regionActivityQuery, setRegionActivityQuery] = useState("");
  const [chatInput, setChatInput] = useState("");
  const [chatMessages, setChatMessages] = useState<ChatMessage[]>([
    {
      id: COPILOT_WELCOME_ID,
      role: "system",
      text: "Ρώτα με για ανάδοχους, φορείς, τιμές, περιοχές, ανοιχτούς διαγωνισμούς, τι έρχεται ή έναν συγκεκριμένο διαγωνισμό. Απαντώ με τους υπολογισμούς της εφαρμογής και κρατώ το θέμα στις επόμενες ερωτήσεις.",
      suggestions: [
        "Ποιοι ΑΦΜ πήραν τις περισσότερες συμβάσεις στο αντικείμενό μας;",
        "Ποιοι διαγωνισμοί είναι ανοιχτοί για εμάς;",
        "Τι έρχεται τους επόμενους 3 μήνες;",
      ],
    },
  ]);

  const archiveKind = useMemo(() => detectQueryKind(archiveInput), [archiveInput]);
  const profileQuery = useMemo(() => marketQuery(appliedProfile), [appliedProfile]);
  const regionalQuery = useMemo(() => marketQuery(appliedProfile), [appliedProfile]);
  const supplierQuery = useMemo(() => marketQuery(appliedProfile, 10), [appliedProfile]);
  const competitionQuery = useMemo(() => competitorsQuery(appliedProfile), [appliedProfile]);
  const historicalCompetitionQuery = useMemo(() => {
    const query = competitorsQuery(appliedProfile);
    delete query.date_from;
    delete query.date_to;
    return query;
  }, [appliedProfile]);
  const activeScopeKey = useMemo(() => businessScopeFingerprint(appliedProfile), [appliedProfile]);
  const profileDirty = useMemo(
    () => (
      businessScopeFingerprint(profileDraft) !== businessScopeFingerprint(appliedProfile)
      || companyDescription.trim() !== appliedDescription.trim()
    ),
    [appliedDescription, appliedProfile, companyDescription, profileDraft],
  );
  const profileCpvQuery = activeCpvPrefixes(appliedProfile).join(",");

  const health = useCustom<HealthResponse>({
    url: "/health",
    method: "get",
    queryOptions: {
      retry: 1,
      refetchInterval: 30_000,
    },
  });

  const dataFreshness = useCustom<DataFreshnessResponse>({
    url: "/v1/analytics/freshness",
    method: "get",
    queryOptions: {
      retry: 1,
      refetchInterval: 60_000,
    },
  });

  const meQuery = useCustom<{ tenant_name: string; plan: string; role: string }>({
    url: "/v1/workspace/me",
    method: "get",
    queryOptions: { retry: 1 },
  });
  const { mutate: logout } = useLogout();

  const persistedProfile = useCustom<BusinessProfileResponse>({
    url: "/v1/business-profile",
    method: "get",
    queryOptions: { retry: 1 },
  });

  const marketDashboard = useCustom<MarketDashboardResponse>({
    url: "/v1/intelligence/market-dashboard",
    method: "get",
    config: { query: {
      ...(profileCpvQuery ? { cpv_prefixes: profileCpvQuery } : {}),
      ...workspaceFilterQuery(appliedProfile),
    } },
    queryOptions: { retry: 1, enabled: activeView === "analytics" && analyticsMode === "market" },
  });
  const marketOverview = useCustom<MarketOverviewResponse>({
    url: "/v1/analytics/market-overview",
    method: "get",
    config: { query: profileQuery },
    queryOptions: {
      retry: 1,
      enabled: activeView === "analytics" && ["market", "geography"].includes(analyticsMode),
    },
  });

  const regionAnalytics = useCustom<RegionAnalyticsResponse[]>({
    url: "/v1/analytics/regions",
    method: "get",
    config: { query: regionalQuery },
    queryOptions: {
      retry: 1,
      enabled: activeView === "analytics" && analyticsMode === "geography",
    },
  });
  const locationAnalytics = useCustom<GeocodedLocationAnalyticsResponse[]>({
    url: "/v1/analytics/locations",
    method: "get",
    config: { query: { ...regionalQuery, limit: 500 } },
    queryOptions: {
      retry: 1,
      enabled: activeView === "analytics" && analyticsMode === "geography",
    },
  });
  const mapScopedRegions = Array.isArray(regionAnalytics.result.data) ? regionAnalytics.result.data : [];
  const mapScopedLocations = Array.isArray(locationAnalytics.result.data) ? locationAnalytics.result.data : [];

  const topSuppliers = useCustom<TopSupplierResponse[]>({
    url: "/v1/analytics/top-suppliers",
    method: "get",
    config: { query: supplierQuery },
    queryOptions: {
      retry: 1,
      enabled: activeView === "analytics" && analyticsMode === "market",
    },
  });

  const topBuyers = useCustom<TopBuyerResponse[]>({
    url: "/v1/analytics/top-buyers",
    method: "get",
    config: { query: supplierQuery },
    queryOptions: {
      retry: 1,
      enabled: activeView === "analytics" && analyticsMode === "market",
    },
  });

  const directAwardResults = useCustom<DirectAwardWatchResponse[]>({
    url: "/v1/intelligence/direct-award-watch",
    method: "get",
    config: { query: { limit: 20 } },
    queryOptions: { retry: 1, enabled: activeView === "opportunities" && opportunityMode === "direct" },
  });

  const comingUpResults = useCustom<ComingUpResponse[]>({
    url: "/v1/intelligence/coming-up",
    method: "get",
    config: { query: { limit: 20 } },
    queryOptions: { retry: 1, enabled: activeView === "opportunities" && opportunityMode === "coming" },
  });

  const riskIndicators = useCustom<RiskIndicatorResponse[]>({
    url: "/v1/intelligence/risk-indicators",
    method: "get",
    queryOptions: {
      retry: 1,
      enabled: activeView === "analytics" && analyticsMode === "market",
    },
  });

  const regionActivityQueryParams = useMemo(() => {
    const params: Record<string, string | number> = {
      ...regionalQuery,
    };
    delete params.nuts_code;
    delete params.municipality;
    const trimmedQuickFilter = regionActivityQuery.trim();
    if (trimmedQuickFilter) {
      delete params.cpv_prefixes;
      delete params.keywords;
      delete params.taxonomy_match;
      if (/^\d+$/.test(trimmedQuickFilter)) {
        params.cpv_prefixes = trimmedQuickFilter;
      } else {
        params.keywords = trimmedQuickFilter;
        params.taxonomy_match = "KEYWORD_REQUIRED";
      }
    }
    if (mapFocusCode) params.nuts_code = mapFocusCode;
    params.limit = 30;
    if (regionActivityActType === "CONTRACT") params.act_types = "CONTRACT";
    else if (regionActivityActType === "OPPORTUNITY") params.act_types = "REQUEST,APPROVED_REQUEST,NOTICE";
    return params;
  }, [regionalQuery, regionActivityQuery, regionActivityActType, mapFocusCode]);

  const regionActivity = useCustom<RegionActivityResponse[]>({
    url: "/v1/analytics/region-activity",
    method: "get",
    config: { query: regionActivityQueryParams },
    queryOptions: {
      retry: 1,
      enabled: activeView === "analytics" && analyticsMode === "geography",
    },
  });

  const opportunityResults = useCustom<OpportunityIntelligenceResponse[]>({
    url: "/v1/intelligence/opportunities",
    method: "get",
    config: {
      query: {
        profile_version: appliedProfileVersion,
        // Every open tender, whenever it was published: the period kept only those published in
        // it, so with the current month ITML's list lacked 27 worth-bidding tenders from November.
        ...openTenderFilterQuery(appliedProfile),
        ...(opportunitySearch ? { q: opportunitySearch } : {}),
      },
    },
    queryOptions: {
      retry: 1,
      // The list changes when scoring runs, and the page refetches it itself
      // after a profile re-score; polling every 15 s only loaded the database.
      refetchInterval: 300_000,
      // Waits for the saved profile: asked before it, with version 1 and no
      // filters, the API answered an empty list first and then the real one.
      enabled: profileHydrated && (activeView === "home" || activeView === "opportunities"),
    },
  });

  const pipelineResults = useCustom<PipelineItemResponse[]>({
    url: "/v1/workspace/pipeline",
    method: "get",
    queryOptions: { retry: 1, enabled: activeView === "opportunities" },
  });
  const relevanceFeedbackResults = useCustom<RelevanceFeedbackResponse[]>({
    url: "/v1/business-profile/relevance-feedback",
    method: "get",
    queryOptions: { retry: 1, enabled: activeView === "home" || activeView === "opportunities" },
  });
  const procurementSignals = useCustom<ProcurementSignalResponse[]>({
    url: "/v1/intelligence/signals",
    method: "get",
    config: { query: { ...workspaceFilterQuery(appliedProfile), limit: 60 } },
    queryOptions: { retry: 1, enabled: activeView === "opportunities" && opportunityMode === "signals" },
  });

  const archiveResults = useCustom<SearchResponse>({
    url: "/v1/search",
    method: "get",
    config: {
      query: {
        q: archiveQuery,
        ...(detectQueryKind(archiveQuery) === "TEXT" ? workspaceFilterQuery(appliedProfile) : {}),
        limit: 20,
        auto_fetch: false,
      },
    },
    queryOptions: {
      enabled: archiveQuery.trim().length > 0,
      retry: 1,
    },
  });
  const savedSearchResults = useCustom<SavedSearchResponse[]>({
    url: "/v1/workspace/saved-searches", method: "get", queryOptions: { retry: 1, enabled: activeView === "archive" },
  });

  const scopedOverview = marketOverview.query.isSuccess ? marketOverview.result.data : null;
  const overview = scopedOverview;
  const regions = mapScopedRegions;
  const geocodedLocations = mapScopedLocations;
  const selectedSuppliers = Array.isArray(topSuppliers.result.data) ? topSuppliers.result.data : [];
  const suppliers = selectedSuppliers;
  const supplierScope = "Ενεργό προφίλ";
  const suppliersLoading = topSuppliers.query.isLoading;
  const suppliersError = topSuppliers.query.isError;
  const buyers = Array.isArray(topBuyers.result.data) ? topBuyers.result.data : [];
  const buyersLoading = topBuyers.query.isLoading;
  const buyersError = topBuyers.query.isError;
  const riskIndicatorList = Array.isArray(riskIndicators.result.data) ? riskIndicators.result.data : [];
  const riskIndicatorsLoading = riskIndicators.query.isLoading;
  const riskIndicatorsError = riskIndicators.query.isError;
  const regionActivityRows = Array.isArray(regionActivity.result.data) ? regionActivity.result.data : [];
  const regionActivityLoading = regionActivity.query.isLoading;
  const regionActivityError = regionActivity.query.isError;
  const relevanceFeedback = Array.isArray(relevanceFeedbackResults.result.data) ? relevanceFeedbackResults.result.data : [];
  const relevanceByProcess = new Map(relevanceFeedback.map((item) => [item.process_id, item.label]));
  const opportunities = (Array.isArray(opportunityResults.result.data) ? opportunityResults.result.data : [])
    .filter((item) => relevanceByProcess.get(item.process_id) !== "IRRELEVANT");
  const pipeline = Array.isArray(pipelineResults.result.data) ? pipelineResults.result.data : [];
  const signals = Array.isArray(procurementSignals.result.data) ? procurementSignals.result.data : [];
  const pipelineByProcess = new Map(pipeline.map((item) => [item.process_id, item]));
  const archiveItems = archiveResults.query.isSuccess ? archiveResults.result.data.data : [];
  const savedSearches = (Array.isArray(savedSearchResults.result.data) ? savedSearchResults.result.data : [])
    .filter((item) => !hiddenSavedSearchIds.includes(item.id));
  const latestProcurementDate = dataFreshness.query.isSuccess
    ? dataFreshness.result.data.latest_procurement_date
    : null;
  const tenantName = meQuery.query.isSuccess ? meQuery.result.data.tenant_name : "Χώρος εργασίας";
  const scopedDashboard = marketDashboard.query.isSuccess ? marketDashboard.result.data : null;
  const dashboard = scopedDashboard;
  const mapLocations = assistantLocations.length ? assistantLocations : geocodedLocations;

  useEffect(() => {
    if (descriptionRevision === 0) return;
    const description = companyDescription.trim();
    if (description.length < 3) return;
    let active = true;
    const timer = window.setTimeout(() => {
      void api.classifyBusinessProfile(description)
        .then((terms) => {
          if (!active) return;
          setProfileSuggestions(suggestionsFromTerms(terms));
        })
        .catch(() => {
          if (active) setProfileSuggestions([]);
        })
        .finally(() => {
          if (active) setProfileClassifying(false);
        });
    }, 450);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [companyDescription, descriptionRevision]);

  useEffect(() => {
    if (persistedProfile.query.isError) {
      queueMicrotask(() => setProfileHydrated(true));
      return;
    }
    if (!persistedProfile.query.isSuccess) return;
    const saved = persistedProfile.result.data;
    const preferences = loadScopePreferences();
    const next: BusinessProfile = {
      ...DEFAULT_PROFILE,
      keyword: saved.keywords.join(", "),
      keywords: saved.keywords,
      cpvPrefix: saved.cpv_prefixes[0] ?? "",
      cpvPrefixes: saved.cpv_prefixes,
      excludedCpvPrefixes: saved.excluded_cpv_prefixes,
      excludedKeywords: saved.excluded_keywords,
      nutsCode: typeof preferences.nutsCode === "string" ? preferences.nutsCode : saved.nuts_codes[0] ?? "",
      municipality: typeof preferences.municipality === "string" ? preferences.municipality : saved.municipality ?? "",
      amountMin: saved.amount_min === null ? "0" : String(saved.amount_min),
      dateFrom: typeof preferences.dateFrom === "string" ? preferences.dateFrom : DEFAULT_PROFILE.dateFrom,
      dateTo: typeof preferences.dateTo === "string" ? preferences.dateTo : DEFAULT_PROFILE.dateTo,
      companyAfm: saved.company_afm ?? (typeof preferences.companyAfm === "string" ? preferences.companyAfm : ""),
      bidCost: savedNumber(saved.bid_cost),
      marginPct: savedNumber(saved.margin_pct),
      bidDayRate: savedNumber(saved.bid_day_rate),
    };
    let active = true;
    queueMicrotask(() => {
      if (!active) return;
      setCompanyDescription(saved.description);
      setAppliedDescription(saved.description);
      setProfileDraft(next);
      setAppliedProfile(next);
      setAppliedProfileVersion(saved.classification_version);
      setProfileSavedAt(saved.updated_at);
      setProfileSuggestions(suggestionsFromProfile(saved));
      setMapFocusCode(resolveRegionCode(next.nutsCode));
      setProfileHydrated(true);
    });
    return () => { active = false; };
  }, [persistedProfile.query.isError, persistedProfile.query.isSuccess, persistedProfile.result.data]);

  function changeCompanyDescription(value: string) {
    setCompanyDescription(value);
    setDescriptionRevision((revision) => revision + 1);
    setProfileSuggestions([]);
    setProfileClassifying(value.trim().length >= 3);
    setProfileUpdatePhase("idle");
    setProfileFeedback(null);
  }

  function changeProfileDraft(next: BusinessProfile) {
    setProfileDraft(next);
    setProfileUpdatePhase("idle");
    setProfileFeedback(null);
  }

  function applyWorkspaceScope(
    scope: Pick<BusinessProfile, "nutsCode" | "municipality" | "dateFrom" | "dateTo">,
  ) {
    const normalizedScope = {
      ...scope,
      nutsCode: resolveRegionCode(scope.nutsCode),
      municipality: scope.municipality.trim(),
    };
    const nextProfile = { ...appliedProfile, ...normalizedScope };
    setAppliedProfile(nextProfile);
    setProfileDraft((current) => ({ ...current, ...normalizedScope }));
    setMapFocusCode(normalizedScope.nutsCode);
    setAssistantLocations([]);
    saveScopePreferences(nextProfile);
  }

  function applyMapFocus(code: string) {
    applyWorkspaceScope({
      nutsCode: code,
      municipality: "",
      dateFrom: appliedProfile.dateFrom,
      dateTo: appliedProfile.dateTo,
    });
  }

  async function waitForOpportunityScoring(profileUpdatedAt: string) {
    const requestedAfter = new Date(profileUpdatedAt).getTime() - 1_000;
    const deadline = Date.now() + 45_000;
    while (Date.now() < deadline) {
      const job = await api.getBusinessProfileScoringStatus();
      const isCurrentJob = job.requested_at !== null && new Date(job.requested_at).getTime() >= requestedAfter;
      if (isCurrentJob && job.status === "SUCCEEDED") return;
      if (isCurrentJob && job.status === "FAILED") {
        const detail = typeof job.error?.message === "string" ? job.error.message : "Η βαθμολόγηση ευκαιριών απέτυχε.";
        throw new Error(detail);
      }
      await new Promise((resolve) => window.setTimeout(resolve, 500));
    }
    throw new Error("Η ενημέρωση του radar δεν ολοκληρώθηκε εντός 45 δευτερολέπτων.");
  }

  async function applyProfile() {
    setProfileConfirmationOpen(false);
    const nextRegion = resolveRegionCode(profileDraft.nutsCode);
    setProfileUpdatePhase("saving");
    setProfileFeedback("Αποθηκεύεται το νέο εταιρικό προφίλ…");
    try {
      const saved = await api.updateBusinessProfile({
        company_name: meQuery.query.isSuccess ? meQuery.result.data.tenant_name : null,
        description: companyDescription,
        cpv_prefixes: profileDraft.cpvPrefixes.length
          ? profileDraft.cpvPrefixes
          : profileDraft.cpvPrefix ? [profileDraft.cpvPrefix] : [],
        keywords: activeKeywords(profileDraft),
        excluded_cpv_prefixes: profileDraft.excludedCpvPrefixes,
        excluded_keywords: profileDraft.excludedKeywords,
        nuts_codes: nextRegion ? [nextRegion] : [],
        municipality: profileDraft.municipality || null,
        buyer_types: [], procedure_types: [],
        amount_min: Number(profileDraft.amountMin) || 0,
        amount_max: null,
        bid_cost: parseEuros(profileDraft.bidCost),
        margin_pct: parsePercent(profileDraft.marginPct),
        bid_day_rate: parseEuros(profileDraft.bidDayRate),
        // A half-typed ΑΦΜ is left out, so the saved one stays.
        ...(/^\d{9}$/.test(profileDraft.companyAfm) ? { company_afm: profileDraft.companyAfm }
          : profileDraft.companyAfm === "" ? { company_afm: null } : {}),
        classify: true,
      });
      const nextProfile = {
        ...profileDraft,
        cpvPrefix: saved.cpv_prefixes[0] ?? profileDraft.cpvPrefix,
        cpvPrefixes: saved.cpv_prefixes,
        keyword: saved.keywords.join(", "),
        keywords: saved.keywords,
        excludedCpvPrefixes: saved.excluded_cpv_prefixes,
        excludedKeywords: saved.excluded_keywords,
        nutsCode: saved.nuts_codes[0] ?? nextRegion,
        municipality: saved.municipality ?? "",
        bidCost: savedNumber(saved.bid_cost),
        marginPct: savedNumber(saved.margin_pct),
        bidDayRate: savedNumber(saved.bid_day_rate),
        companyAfm: saved.company_afm ?? profileDraft.companyAfm,
      };
      setProfileDraft(nextProfile);
      setAppliedProfile(nextProfile);
      setAppliedDescription(saved.description);
      setAppliedProfileVersion(saved.classification_version);
      saveScopePreferences(nextProfile);
      setProfileSavedAt(saved.updated_at);
      setProfileSuggestions(suggestionsFromProfile(saved));
      if (nextProfile.nutsCode) setMapFocusCode(resolveRegionCode(nextProfile.nutsCode));
      setProfileUpdatePhase("scoring");
      setProfileFeedback("Το προφίλ αποθηκεύτηκε. Επαναϋπολογίζονται οι ταιριαστές ευκαιρίες…");
      setActiveView("opportunities");
      await waitForOpportunityScoring(saved.updated_at);
      setProfileUpdatePhase("ready");
      setProfileFeedback("Το radar ενημερώθηκε με το νέο προφίλ. Φορτώνονται οι ταιριαστές ευκαιρίες…");
      const [refreshedOpportunities] = await Promise.all([
        api.getScoredOpportunities(undefined, opportunitySearch, saved.classification_version, nextProfile),
        pipelineResults.query.refetch(),
        relevanceFeedbackResults.query.refetch(),
      ]);
      const matchCount = refreshedOpportunities.length;
      setProfileFeedback(`Το radar ενημερώθηκε με ${matchCount} ταιριαστές ευκαιρίες για το νέο προφίλ.`);
    } catch (error) {
      setProfileUpdatePhase("error");
      setProfileFeedback(error instanceof Error ? error.message : "Δεν ολοκληρώθηκε η ενημέρωση του προφίλ.");
    }
  }

  function runArchiveSearch(value: string) {
    const nextQuery = value.trim();
    setArchiveInput(nextQuery);
    setArchiveQuery(nextQuery);
    setActiveView("archive");
    window.history.replaceState(null, "", nextQuery ? `/?view=archive&q=${encodeURIComponent(nextQuery)}` : "/?view=archive");
  }

  function onArchiveSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    runArchiveSearch(archiveInput);
  }

  function onOpportunitySearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setOpportunitySearch(opportunitySearchInput.trim());
  }

  function clearOpportunitySearch() {
    setOpportunitySearchInput("");
    setOpportunitySearch("");
  }

  async function saveArchiveSearch() {
    const value = archiveInput.trim();
    if (!value) return;
    await api.createSavedSearch(value, { q: value, kind: detectQueryKind(value) });
    await savedSearchResults.query.refetch();
  }

  async function deleteArchiveSearch(id: string) {
    setHiddenSavedSearchIds((current) => current.includes(id) ? current : [...current, id]);
    try {
      await api.deleteSavedSearch(id);
      await savedSearchResults.query.refetch();
    } catch {
      setHiddenSavedSearchIds((current) => current.filter((item) => item !== id));
    }
  }

  async function onChatSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    await askCopilot(chatInput);
  }

  async function askCopilot(text: string) {
    const question = text.trim();
    if (!question || assistantBusy) return;
    const history = chatMessages
      .filter((message) => message.id !== COPILOT_WELCOME_ID)
      .slice(-COPILOT_HISTORY)
      .map((message) => ({
        role: message.role === "system" ? "assistant" as const : "user" as const,
        text: message.memory ? `${message.text}\n${message.memory}` : message.text,
      }));
    setChatMessages((current) => [...current, { id: Date.now(), role: "user", text: question }]);
    setChatInput("");
    setAssistantBusy(true);
    try {
      const answer = await api.askAssistant(question, appliedProfile, history);
      const region = inferRegionCode(question);
      const regionAcknowledgement = region ? `Εστίασα τον χάρτη στην περιοχή ${regionName(region)}. ` : "";
      setChatMessages((current) => [...current, {
        id: Date.now() + 1,
        role: "system",
        text: `${regionAcknowledgement}${answer.answer}${answer.methodology ? ` ${answer.methodology}` : ""}`,
        tables: answer.tables ?? [],
        suggestions: answer.suggestions ?? [],
        unverified: answer.unverified_numbers ?? [],
        memory: answer.memory ?? "",
      }]);
      if (answer.visualization.type === "MAP") {
        setAssistantLocations(answer.data.flatMap((row) => {
          const latitude = Number(row.latitude);
          const longitude = Number(row.longitude);
          if (!Number.isFinite(latitude) || !Number.isFinite(longitude)) return [];
          return [{ label: String(row.label ?? "Τόπος εκτέλεσης"), nuts_code: null, municipality_name: null, regional_unit_name: null, region_name: null, latitude, longitude, act_count: Number(row.act_count ?? 0), opportunity_count: Number(row.act_count ?? 0), contract_count: 0, recorded_contract_value: Number(row.value ?? 0), minimum_confidence: null }];
        }));
      } else {
        setAssistantLocations([]);
      }
      if (region) {
        applyWorkspaceScope({
          nutsCode: region,
          municipality: "",
          dateFrom: appliedProfile.dateFrom,
          dateTo: appliedProfile.dateTo,
        });
      }
    } catch {
      setChatMessages((current) => [...current, { id: Date.now() + 1, role: "system", text: "Δεν μπόρεσα να εκτελέσω την ανάλυση. Οι υπόλοιπες ενότητες της αγοράς παραμένουν διαθέσιμες." }]);
    } finally {
      setAssistantBusy(false);
    }
  }

  async function saveOpportunity(item: OpportunityIntelligenceResponse) {
    if (pipelineByProcess.has(item.process_id)) return;
    await api.saveToPipeline(item.process_id);
    await pipelineResults.query.refetch();
  }

  async function setOpportunityFeedback(
    item: OpportunityIntelligenceResponse,
    label: RelevanceFeedbackResponse["label"],
  ) {
    await api.setRelevanceFeedback(item.process_id, label);
    await relevanceFeedbackResults.query.refetch();
    if (label === "RELEVANT") {
      await opportunityResults.query.refetch();
    }
  }

  async function changePipelineStage(item: PipelineItemResponse, stage: string) {
    await api.updatePipeline(item.id, { stage });
    await pipelineResults.query.refetch();
  }

  function openArchiveLookup() {
    focusArchiveRef.current = true;
    if (activeView === "archive") archiveInputRef.current?.focus();
    else setActiveView("archive");
  }

  // The archive renders after the URL changes; focus its search box once it is there.
  useEffect(() => {
    if (activeView !== "archive" || !focusArchiveRef.current) return;
    focusArchiveRef.current = false;
    window.setTimeout(() => archiveInputRef.current?.focus(), 0);
  }, [activeView]);

  useEffect(() => {
    openArchiveRef.current = openArchiveLookup;
  });

  useEffect(() => {
    function onGlobalShortcut(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLocaleLowerCase() === "k") {
        event.preventDefault();
        openArchiveRef.current();
      }
    }
    window.addEventListener("keydown", onGlobalShortcut);
    return () => window.removeEventListener("keydown", onGlobalShortcut);
  }, []);

  return (
    <>
      <OnboardingExperience onFinished={() => window.location.reload()} />
      <div id="workspace-content" className="workspace-content">
        <header className="workspace-topbar">
          <Link className="workspace-account" href="/settings" title="Ρυθμίσεις χώρου εργασίας">
            <span className="account-mark" aria-hidden="true">DI</span>
            <div><strong>{tenantName}</strong><small>{meQuery.query.isSuccess ? `${codeLabel(meQuery.result.data.plan)} · ${codeLabel(meQuery.result.data.role)}` : "Χώρος εργασίας"}</small></div>
          </Link>
          <button className="global-lookup" type="button" onClick={openArchiveLookup}>
            <Search size={16} aria-hidden="true" />
            <span>Αναζήτηση ΑΔΑ, ΑΔΑΜ, ΑΦΜ…</span>
            <kbd>⌘ K</kbd>
          </button>
          <div className="topbar-status">
            <span className="live-dot" />
            <span>{latestProcurementDate ? `Δεδομένα έως ${formatDate(latestProcurementDate)}` : "Έλεγχος ενημέρωσης…"}</span>
          </div>
          {meQuery.query.isError ? (
            <a className="button button-secondary" href="/login">Σύνδεση</a>
          ) : (
            <button className="button button-secondary topbar-logout" type="button" onClick={() => logout()} aria-label="Αποσύνδεση">
              <LogOut size={15} aria-hidden="true" />
              <span>Αποσύνδεση</span>
            </button>
          )}
        </header>

        {!profileHydrated && <LoadingState label="Φόρτωση εταιρικού προφίλ" />}

        {profileHydrated && activeView !== "home" && (
          <WorkspaceScopeBar
            key={`scope:${activeScopeKey}`}
            profile={appliedProfile}
            onApply={applyWorkspaceScope}
            onEdit={() => setActiveView("home")}
          />
        )}

        {profileHydrated && activeView === "home" && (
          <ProfileHome
            profile={profileDraft}
            appliedProfile={appliedProfile}
            description={companyDescription}
            descriptionChanged={companyDescription.trim() !== appliedDescription.trim()}
            suggestions={profileSuggestions}
            onDescriptionChange={changeCompanyDescription}
            onProfileChange={changeProfileDraft}
            onApply={() => setProfileConfirmationOpen(true)}
            onOpenSources={() => { setActiveView("analytics"); setAnalyticsMode("sources"); }}
            updatePhase={profileUpdatePhase}
            classifying={profileClassifying}
            feedback={profileFeedback}
            savedAt={profileSavedAt}
            dirty={profileDirty}
            companyRecords={(persistedProfile.result.data?.company_records ?? []).map((record) => record.name)}
            bidEstimates={persistedProfile.result.data ? {
              dayRate: Number(persistedProfile.result.data.default_day_rate ?? 160),
              marginPct: Number(persistedProfile.result.data.estimated_margin_pct ?? 10),
              marginYear: persistedProfile.result.data.estimated_margin_year ?? null,
            } : null}
          />
        )}

        {profileConfirmationOpen && (
          <div className="profile-confirmation-backdrop" role="presentation">
            <section className="profile-confirmation" role="dialog" aria-modal="true" aria-labelledby="profile-confirmation-title">
              <header>
                <span className="editor-icon" aria-hidden="true"><Target size={18} /></span>
                <div>
                  <span className="eyebrow">Εφαρμογή σε όλες τις σελίδες</span>
                  <h2 id="profile-confirmation-title">Επιβεβαίωση εταιρικού προφίλ</h2>
                </div>
              </header>
              <p>Η αλλαγή θα ξαναϋπολογίσει Ευκαιρίες, Ανταγωνισμό, Ειδοποιήσεις και Αναλύσεις. Όσα παρακολουθείτε δεν διαγράφονται.</p>
              <div className="profile-confirmation-scope">
                <div><span>CPV</span><strong>{activeCpvPrefixes(profileDraft).join(", ") || "Χωρίς περιορισμό"}</strong></div>
                <div><span>Αντικείμενα</span><strong>{activeKeywords(profileDraft).join(", ") || "Χωρίς περιορισμό"}</strong></div>
                <div><span>Γεωγραφία</span><strong>{profileDraft.municipality || regionName(profileDraft.nutsCode)}</strong></div>
              </div>
              <footer>
                <button className="button button-secondary" type="button" onClick={() => setProfileConfirmationOpen(false)}>Ακύρωση</button>
                <button className="button button-primary" type="button" onClick={() => void applyProfile()}>
                  <CheckCircle2 size={16} aria-hidden="true" />
                  Επιβεβαίωση και επαναϋπολογισμός
                </button>
              </footer>
            </section>
          </div>
        )}

        {profileHydrated && activeView === "opportunities" && (
          <div className="view-stack">
            <div className="view-heading">
              <div>
                <span className="eyebrow">Ευκαιρίες</span>
                <h1>Διαγωνισμοί για την εταιρεία σας</h1>
              </div>
              <div className="view-heading-actions">
                <div className="segmented-control" role="group" aria-label="Προβολή ευκαιριών">
                  {OPPORTUNITY_MODES.map(({ mode, label, icon: Icon }) => (
                    <button key={mode} type="button" className={opportunityMode === mode ? "is-active" : ""} aria-pressed={opportunityMode === mode} onClick={() => setOpportunityMode(mode)}>
                      <Icon size={15} aria-hidden="true" />{label}
                    </button>
                  ))}
                </div>
                <button className="icon-button" type="button" onClick={() => { if (opportunityMode === "signals") void procurementSignals.query.refetch(); else if (opportunityMode === "direct") void directAwardResults.query.refetch(); else if (opportunityMode === "coming") void comingUpResults.query.refetch(); else void opportunityResults.query.refetch(); }} aria-label="Ανανέωση λίστας"><RefreshCw size={17} aria-hidden="true" /></button>
              </div>
            </div>
            {profileFeedback && profileUpdatePhase !== "idle" && <div className={`profile-update-notice is-${profileUpdatePhase}`} role={profileUpdatePhase === "error" ? "alert" : "status"}>{profileUpdatePhase === "ready" ? <CheckCircle2 size={16} /> : <RefreshCw size={16} className={profileUpdatePhase === "scoring" ? "is-spinning" : ""} />}<span>{profileFeedback}</span>{profileUpdatePhase === "ready" && <button type="button" onClick={() => setActiveView("home")}>Προβολή προφίλ</button>}</div>}
            {opportunityMode === "radar" && (
              <form className="command-search opportunity-search" onSubmit={onOpportunitySearch}>
                <div className="search-input-wrap">
                  <Search size={19} aria-hidden="true" />
                  <input
                    value={opportunitySearchInput}
                    onChange={(event) => setOpportunitySearchInput(event.target.value)}
                    placeholder="Λεκτικό στον τίτλο, π.χ. τροφοδοσία, οδοποιία, κυβερνοασφάλεια"
                    aria-label="Λεκτική αναζήτηση ευκαιριών"
                  />
                  {opportunitySearchInput && (
                    <button className="icon-button search-clear" type="button" onClick={clearOpportunitySearch} aria-label="Καθαρισμός λεκτικής αναζήτησης">
                      <X size={16} aria-hidden="true" />
                    </button>
                  )}
                </div>
                <button className="button button-primary" type="submit">
                  <Search size={17} aria-hidden="true" />
                  Αναζήτηση
                </button>
              </form>
            )}
            {opportunityMode === "radar" && opportunityResults.query.isError && profileUpdatePhase !== "scoring" && <ErrorState error={opportunityResults.query.error} title="Δεν είναι διαθέσιμες οι ευκαιρίες" />}
            {opportunityMode === "radar" && (opportunityResults.query.isLoading || profileUpdatePhase === "saving" || profileUpdatePhase === "scoring") && <LoadingState label="Επαναϋπολογισμός ευκαιριών για το ενεργό προφίλ" />}
            {opportunityMode === "radar" && opportunityResults.query.isSuccess && !["saving", "scoring"].includes(profileUpdatePhase) && !opportunities.length && (
              <EmptyState title="Δεν υπάρχουν ακόμα ευκαιρίες για το προφίλ" detail={<IconLabel icon={Database}>Αλλάξτε κωδικό CPV ή περιοχή στο προφίλ.</IconLabel>} />
            )}
            {opportunityMode === "radar" && !["saving", "scoring"].includes(profileUpdatePhase) && opportunities.length > 0 && (
              <OpportunityTable
                opportunities={opportunities}
                savedIds={new Set(pipelineByProcess.keys())}
                feedback={relevanceByProcess}
                onSave={(item) => void saveOpportunity(item)}
                onFeedback={(item, label) => void setOpportunityFeedback(item, label)}
                onInvitation={async (item, status) => {
                  await api.markInvitation(item.process_id, status);
                  await opportunityResults.query.refetch();
                }}
              />
            )}
            {opportunityMode === "direct" && (
              <DirectAwardSection
                items={Array.isArray(directAwardResults.result.data) ? directAwardResults.result.data : []}
                loading={directAwardResults.query.isLoading}
                error={directAwardResults.query.error}
              />
            )}
            {opportunityMode === "coming" && (
              <ComingUpSection
                items={Array.isArray(comingUpResults.result.data) ? comingUpResults.result.data : []}
                loading={comingUpResults.query.isLoading}
                error={comingUpResults.query.error}
              />
            )}
            {opportunityMode === "signals" && procurementSignals.query.isLoading && <LoadingState label="Ανάγνωση πρώιμων σημάτων" />}
            {opportunityMode === "signals" && procurementSignals.query.isError && <ErrorState error={procurementSignals.query.error} title="Δεν είναι διαθέσιμα τα πρώιμα σήματα" />}
            {opportunityMode === "signals" && procurementSignals.query.isSuccess && !signals.length && <EmptyState title="Δεν υπάρχουν πρώιμα σήματα για το ενεργό προφίλ" detail="Τα αιτήματα, οι εγκρίσεις και οι λήξεις συμβάσεων ενημερώνονται στον καθημερινό κύκλο." />}
            {opportunityMode === "signals" && signals.length > 0 && (
              <div className="signal-list">
                {signals.map((signal) => (
                  <article className="signal-row" key={signal.id}>
                    <div className="signal-confidence"><strong>{Math.round(signal.confidence * 100)}</strong><small>confidence</small></div>
                    <div>
                      <div className="result-badges"><Badge tone="amber">{signal.signal_type.replaceAll("_", " ")}</Badge>{signal.cpv_codes.slice(0, 2).map((code) => <Badge key={code} tone="blue">CPV {code}</Badge>)}</div>
                      <h3>{signal.title}</h3>
                      <p>{signal.buyer_name ?? "Άγνωστος φορέας"} · εκτίμηση {formatCurrency(signal.estimated_value)}</p>
                      <small>Αναμενόμενη ενέργεια: {formatDate(signal.expected_notice_date)}{signal.source_identifier ? ` · ${signal.source_identifier}` : ""}</small>
                    </div>
                    <div className="signal-actions">
                      {signal.source_url && <a className="icon-button" href={signal.source_url} target="_blank" rel="noreferrer" title="Επίσημη πηγή" aria-label="Άνοιγμα επίσημης πηγής"><ExternalLink size={16} /></a>}
                      {signal.process_id && <Link className="icon-button" href={`/processes/${signal.process_id}`} title="Άνοιγμα διαδικασίας" aria-label="Άνοιγμα διαδικασίας"><ArrowUpRight size={17} /></Link>}
                    </div>
                  </article>
                ))}
              </div>
            )}
            {opportunityMode === "pipeline" && pipelineResults.query.isLoading && <LoadingState label="Φόρτωση όσων παρακολουθείτε" />}
            {opportunityMode === "pipeline" && pipelineResults.query.isSuccess && !pipeline.length && <EmptyState title="Δεν παρακολουθείτε ακόμη κανέναν διαγωνισμό" detail="Πατήστε το σελιδοδείκτη σε έναν διαγωνισμό της λίστας για να τον παρακολουθείτε εδώ." />}
            {opportunityMode === "pipeline" && pipeline.length > 0 && <div className="pipeline-table" role="table" aria-label="Διαγωνισμοί που παρακολουθείτε"><div className="pipeline-table-head" role="row"><span role="columnheader">Διαγωνισμός</span><span role="columnheader">Στάδιο</span><span role="columnheader">Προτεραιότητα</span><span role="columnheader">Ταίριασμα</span></div>{pipeline.map((item) => <div className="pipeline-table-row" role="row" key={item.id}><span role="cell" className="pipeline-title-cell"><Link href={`/processes/${item.process_id}`}><strong>{item.process_title ?? item.process_id}</strong><small>{item.next_action ?? "Χωρίς επόμενο βήμα"}</small></Link></span><span role="cell" className="pipeline-stage-cell"><select value={item.stage} onChange={(event) => void changePipelineStage(item, event.target.value)} aria-label={`Στάδιο για ${item.process_title}`}><option value="WATCHING">Παρακολούθηση</option><option value="QUALIFYING">Αξιολόγηση</option><option value="BID_NO_BID">Απόφαση συμμετοχής</option><option value="BIDDING">Προετοιμασία προσφοράς</option><option value="WON">Κερδήθηκε</option><option value="LOST">Χάθηκε</option><option value="DROPPED">Εγκαταλείφθηκε</option></select></span><span role="cell"><Badge tone={item.priority === "HIGH" || item.priority === "URGENT" ? "amber" : "neutral"}>{codeLabel(item.priority)}</Badge></span><strong role="cell">{item.opportunity_score ? Math.round(Number(item.opportunity_score)) : "-"}</strong></div>)}</div>}
          </div>
        )}

        {profileHydrated && activeView === "alerts" && <AlertsWorkspace profile={appliedProfile} />}

        {profileHydrated && activeView === "competitors" && (
          <CompetitorsWorkspace
            key={`competitors:${activeScopeKey}`}
            query={competitionQuery}
            historicalQuery={historicalCompetitionQuery}
            globalQuery={{ limit: 30 }}
            referenceAfm={appliedProfile.companyAfm}
            scopeLabel={`${activeCpvPrefixes(appliedProfile).length || "Όλα"} CPV · ${activeKeywords(appliedProfile).join(", ") || "όλα τα αντικείμενα"} · ${regionName(appliedProfile.nutsCode)} · ${shortDate(appliedProfile.dateFrom)} – ${shortDate(appliedProfile.dateTo)}`}
          />
        )}

        {profileHydrated && activeView === "frameworks" && <FrameworksWorkspace key={`frameworks:${activeScopeKey}`} profile={appliedProfile} />}

        {profileHydrated && activeView === "analytics" && (
          <div className="view-stack analytics-view">
            <div className="view-heading">
              <div>
                <span className="eyebrow">Αναλύσεις</span>
                <h1>Ανάλυση αγοράς</h1>
              </div>
              <div className="segmented-control analytics-segments" aria-label="Προβολή αναλύσεων">
                <button type="button" className={analyticsMode === "market" ? "is-active" : ""} onClick={() => setAnalyticsMode("market")}><BarChart3 size={14} />Αγορά</button>
                <button type="button" className={analyticsMode === "geography" ? "is-active" : ""} onClick={() => setAnalyticsMode("geography")}><MapPinned size={14} />Χάρτης</button>
                <button type="button" className={analyticsMode === "europe" ? "is-active" : ""} onClick={() => setAnalyticsMode("europe")}><Globe2 size={14} />Ευρώπη</button>
                <button type="button" className={analyticsMode === "relationships" ? "is-active" : ""} onClick={() => setAnalyticsMode("relationships")}><UsersRound size={14} />Σχέσεις</button>
                <button type="button" className={analyticsMode === "sources" ? "is-active" : ""} onClick={() => setAnalyticsMode("sources")}><Activity size={14} />Πηγές</button>
                <button type="button" className={analyticsMode === "exports" ? "is-active" : ""} onClick={() => setAnalyticsMode("exports")}><Database size={14} />Εξαγωγές</button>
              </div>
            </div>
            {analyticsMode === "market" && <>
              <section className="analytics-metrics" aria-label="Μετρήσεις αγοράς">
                <MetricCard label="Διαδικασίες" value={formatNumber(overview?.process_count)} detail={activeKeywords(appliedProfile).join(", ") || "όλα"} icon={Landmark} tone="blue" />
                <MetricCard label="Ευκαιρίες" value={formatNumber(overview?.opportunity_count)} detail={`${formatNumber(overview?.notice_count)} δημοσιευμένες προκηρύξεις`} icon={BellRing} tone="green" />
                <MetricCard label="Συμβάσεις" value={formatNumber(overview?.contract_count)} detail={formatCurrency(overview?.recorded_contract_value)} icon={Euro} tone="amber" />
                <MetricCard label="Ακριβής γεωγραφία" value={formatNumber(overview?.acts_with_precise_geo)} detail={`${formatNumber(overview?.acts_with_geo)} με NUTS ή τόπο`} icon={MapPinned} tone="neutral" />
              </section>
              <section className="market-method-strip" aria-label="Συγκέντρωση της αγοράς">
                <div><span>Δείκτης συγκέντρωσης (HHI)</span><strong>{dashboard?.concentration.maximum_hhi ? formatNumber(dashboard.concentration.maximum_hhi) : "χωρίς επαρκές δείγμα"}</strong></div>
                <div><span>Προμηθευτές</span><strong>{formatNumber(dashboard?.concentration.supplier_observations)}</strong></div>
                <div><span>Διάμεση σύμβαση</span><strong>{formatCurrency(dashboard?.summary.median_contract_value)}</strong></div>
                <div className="market-method-note">Υπολογισμός με καταγεγραμμένη καθαρή αξία. Ο δείκτης συγκέντρωσης δεν αποτελεί ένδειξη εύνοιας. <MetricMethodologyDrawer metric="hhi" /></div>
              </section>
              <div className="analytics-market-grid">
                <section className="analytics-card supplier-intelligence" aria-labelledby="supplier-title">
                  <div className="section-heading compact-heading"><div><span className="eyebrow">Ανάδοχοι</span><h2 id="supplier-title">ΑΦΜ με τη μεγαλύτερη καταγεγραμμένη αξία</h2></div><Badge tone={selectedSuppliers.length ? "blue" : "amber"}>{supplierScope}</Badge></div>
                  {suppliersError && <ErrorState error={topSuppliers.query.error} title="Δεν φορτώθηκαν οι ανάδοχοι" />}
                  {!suppliersError && <SupplierLeaderboard suppliers={suppliers} loading={suppliersLoading} />}
                </section>
                <MarketOperations data={dashboard} />
              </div>
              <div className="analytics-market-grid-secondary">
                <section className="analytics-card buyer-intelligence" aria-labelledby="buyer-title">
                  <div className="section-heading compact-heading"><div><span className="eyebrow">Φορείς</span><h2 id="buyer-title">Φορείς με τη μεγαλύτερη καταγεγραμμένη αξία</h2></div></div>
                  {buyersError && <ErrorState error={topBuyers.query.error} title="Δεν φορτώθηκαν οι φορείς" />}
                  {!buyersError && <BuyerLeaderboard buyers={buyers} loading={buyersLoading} />}
                </section>
                <section className="analytics-card risk-indicators" aria-labelledby="risk-title">
                  <div className="section-heading compact-heading"><div><span className="eyebrow">Δείκτες κινδύνου</span><h2 id="risk-title">Ασυνήθιστα μοτίβα προς εξέταση</h2></div></div>
                  {riskIndicatorsError && <ErrorState error={riskIndicators.query.error} title="Δεν είναι διαθέσιμοι οι δείκτες ρίσκου" />}
                  {!riskIndicatorsError && <RiskIndicatorsPanel indicators={riskIndicatorList} loading={riskIndicatorsLoading} />}
                </section>
              </div>
            </>}
            {analyticsMode === "geography" && <>
              <div className="analytics-command-grid"><GreeceMap focusCode={mapFocusCode} locations={mapLocations} overview={overview} regions={regions} expandedArchive={false} onFocus={applyMapFocus} /><AnalyticsCopilot messages={chatMessages} input={chatInput} onInputChange={setChatInput} onSubmit={onChatSubmit} onAsk={(question) => void askCopilot(question)} busy={assistantBusy} /></div>
              <RegionActivityPanel
                focusCode={mapFocusCode}
                rows={regionActivityRows}
                loading={regionActivityLoading}
                error={regionActivityError ? regionActivity.query.error : null}
                actType={regionActivityActType}
                onActTypeChange={setRegionActivityActType}
                quickFilter={regionActivityQuery}
                onQuickFilterChange={setRegionActivityQuery}
              />
            </>}
            {analyticsMode === "europe" && <EuropeanIntelligence key={`europe:${activeScopeKey}`} profile={appliedProfile} />}
            {analyticsMode === "relationships" && <RelationshipExplorer key={`relationships:${activeScopeKey}`} profile={appliedProfile} />}
            {analyticsMode === "sources" && <DataCoveragePanel />}
            {analyticsMode === "exports" && <ExportsPanel key={`exports:${activeScopeKey}`} profile={appliedProfile} />}
          </div>
        )}

        {profileHydrated && activeView === "archive" && (
          <div className="view-stack archive-view">
            <div className="view-heading">
              <div>
                <span className="eyebrow">Αρχείο</span>
                <h1>{archiveMode === "search" ? "Αναζήτηση στο φορτωμένο αρχείο" : "Έλεγχος διπλών εταιρειών"}</h1>
              </div>
              <div className="view-heading-actions"><div className="segmented-control"><button type="button" className={archiveMode === "search" ? "is-active" : ""} onClick={() => setArchiveMode("search")}><Search size={14} />Αναζήτηση</button>{meQuery.result.data?.role && ["OWNER", "ADMIN"].includes(meQuery.result.data.role) && <button type="button" className={archiveMode === "review" ? "is-active" : ""} onClick={() => setArchiveMode("review")}><CheckCircle2 size={14} />Διπλές εταιρείες</button>}</div>{archiveMode === "search" && <button className="button button-secondary" type="button" onClick={() => void saveArchiveSearch()} disabled={!archiveInput.trim()}><Bookmark size={15} />Αποθήκευση</button>}</div>
            </div>
            {archiveMode === "search" && <>
            <form className="command-search archive-search" onSubmit={onArchiveSubmit}>
              <div className="search-input-wrap">
                <Search size={21} aria-hidden="true" />
                <input ref={archiveInputRef} value={archiveInput} onChange={(event) => setArchiveInput(event.target.value)} placeholder="Λεκτικό τίτλου, ΑΔΑΜ, ΑΔΑ ή ΑΦΜ" aria-label="Αναζήτηση στο αρχείο" />
                <span className="query-kind">{queryKindLabel(archiveKind)}</span>
              </div>
              <button className="button button-primary" type="submit">
                <FileSearch size={18} aria-hidden="true" />
                Έλεγχος
              </button>
            </form>
            {savedSearches.length > 0 && <div className="saved-search-strip" aria-label="Αποθηκευμένες αναζητήσεις">{savedSearches.slice(0, 8).map((saved) => <span key={saved.id}><button type="button" onClick={() => runArchiveSearch(String(saved.query.q ?? saved.name))}>{saved.name}</button><button type="button" aria-label={`Διαγραφή ${saved.name}`} onClick={() => void deleteArchiveSearch(saved.id)}>×</button></span>)}</div>}
            <div className="archive-grid">
              <section>
                {health.query.isError && <ErrorState title="Η υπηρεσία δεν απαντά" error={health.query.error} />}
                {archiveResults.query.isError && <ErrorState error={archiveResults.query.error} title="Δεν είναι διαθέσιμη η αναζήτηση αρχείου" />}
                {archiveResults.query.isLoading && <LoadingState label="Ανάγνωση τοπικού αρχείου" />}
                {!archiveQuery && <EmptyState title="Δεν έχει γίνει αναζήτηση" detail={<IconLabel icon={Filter}>ΑΔΑΜ, ΑΔΑ, ΑΦΜ ή τίτλος</IconLabel>} />}
                {archiveQuery && !archiveResults.query.isLoading && !archiveResults.query.isError && archiveItems.length === 0 && (
                  <EmptyState title="Δεν υπάρχει στα φορτωμένα δεδομένα" detail="Θα εμφανιστεί μετά τον επόμενο κύκλο ενημέρωσης ή μετά από στοχευμένη εισαγωγή." />
                )}
                {archiveItems.length > 0 && (
                  <div className="result-list archive-results">
                    {archiveItems.slice(0, 8).map((item) => (
                      <SearchResultCard key={item.act_id} item={item} />
                    ))}
                  </div>
                )}
              </section>
              <DataCoveragePanel compact onOpen={() => { setActiveView("analytics"); setAnalyticsMode("sources"); }} />
            </div>
            </>}
            {archiveMode === "review" && <EntityReviewWorkspace />}
          </div>
        )}
      </div>
    </>
  );
}
