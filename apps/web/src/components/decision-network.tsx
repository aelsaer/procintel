"use client";
import { bidLabel, lotName } from "@/lib/bid-display";
import { useState } from "react";
import { apiFetch } from "@/lib/api";
import styles from "./decision-desk.module.css";

type Edge = {
  lot?: string;
  act?: string;
  page?: number;
  observed?: string;
  locality?: string;
  origin: string;
  target: string;
  role: string;
  source: string;
  start: string;
  end: string;
  state: string;
  share: number | null;
  region: string;
};
type Graph = {
  root: string;
  events: { process_id: string; seq: number; occurred: string; category: string; title: string; source: string }[];
  labels: Record<string, string>;
  edges: Edge[];
  limited: boolean;
  processes: number;
  as_of: string;
  coverage: {
    award_processes: number;
    roles_with_awards: number;
    registry_observed: number;
    companies: number;
    candidates: number;
  };
  findings: {
    kind: string;
    subject: string;
    targets: string[];
    cases?: number;
    valued?: number;
    net_eur?: number;
    discount?: number;
    peer?: number;
    lot?: string;
  }[];
  repeated_roles: { actor: string; role: string; company: string; with_company: number; covered: number }[];
  connections: { subject: string; companies: string[]; decisions: string[]; paths: Record<string, Edge[]> }[];
  locations: { company: string; registered: string; region: string; observed: string }[];
};

const roles = new Set([
  "PUBLIC_OFFICE",
  "DELEGATION",
  "VOTE",
  "COMMITTEE",
  "RECUSAL",
  "PAYMENT_APPROVAL",
  "SPECIFICATIONS",
  "EVALUATES",
  "SIGNS",
  "ACCEPTS_DELIVERY",
]);
const normalize = (text: string) =>
  text
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/ς/g, "σ");
export function Network({
  url,
  buyer = false,
  standalone = false,
}: {
  url: string;
  buyer?: boolean;
  standalone?: boolean;
}) {
  const [loading, setLoading] = useState(false);
  const [view, setView] = useState("all");
  const [data, setData] = useState<Graph>();
  const root = url.split("/").pop() || "";
  const [path, setPath] = useState<string[]>([root]);
  const focus = path[path.length - 1];
  function follow(node: string) {
    setPath((nodes) => (nodes.includes(node) ? nodes.slice(0, nodes.indexOf(node) + 1) : [...nodes, node]));
    setFilter("");
    setView("all");
  }
  const [filter, setFilter] = useState("");
  const [error, setError] = useState("");
  const name = (id: string) => data?.labels[id] || "Χωρίς διαθέσιμη ονομασία";
  async function load(at = "") {
    if (loading) return;
    setError("");
    setLoading(true);
    setFilter("");
    setView("all");
    try {
      const result = await apiFetch<Graph>(url + "/network" + (at ? "?at=" + encodeURIComponent(at) : ""));
      setData(result);
      setPath([result.root || root]);
    } catch (e) {
      setData(undefined);
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }
  const visible = (data?.edges ?? []).filter((e) => {
    if (view === "roles" && !roles.has(e.role)) return false;
    if (view === "candidate" && e.state !== "CANDIDATE") return false;
    if (view === "verified" && !["DOCUMENTED", "OFFICIAL", "REGISTRY"].includes(e.state)) return false;
    return normalize(
      [
        bidLabel(e.role),
        e.role,
        bidLabel(e.state),
        e.origin,
        e.target,
        name(e.origin),
        name(e.target),
        e.source,
      ].join(" "),
    ).includes(normalize(filter.trim()));
  });
  function neighbors(direction: "origin" | "target") {
    const connected = data?.edges.filter((e) => e[direction] === focus) ?? [];
    const key = direction === "origin" ? "target" : "origin";
    return (
      <div className={styles.branches}>
        <strong>
          {direction === "target" ? "Προς τον κόμβο" : "Από τον κόμβο"} · {connected.length}
        </strong>
        {connected.map((edge, i) => (
          <button key={i} type="button" onClick={() => follow(edge[key])}>
            <small>
              {bidLabel(edge.role)} · {bidLabel(edge.state)} {edge.start && "· " + edge.start}
            </small>
            <span>{name(edge[key])}</span>
          </button>
        ))}
      </div>
    );
  }
  return (
    <details
      className={styles.desk}
      open={standalone || undefined}
      onToggle={(e) => {
        if (e.currentTarget.open && !data && !error && !loading) void load();
      }}
    >
      <summary>Δίκτυο φορέα · ανάδοχοι, διοίκηση και αποφάσεις</summary>
      <p>
        Οι συνωνυμίες δεν συνδέονται αυτόματα. Οι σχέσεις χρειάζονται τεκμηρίωση και δεν επηρεάζουν την πρόβλεψη.
      </p>
      <form
        className={styles.grid}
        onSubmit={async (e) => {
          e.preventDefault();
          const at = new FormData(e.currentTarget).get("at");
          await load(String(at || ""));
        }}
      >
        <label>
          Ημερομηνία ελέγχου
          <input name="at" type="date" />
        </label>
        <button disabled={loading}>{loading ? "Φόρτωση…" : "Εμφάνιση δικτύου"}</button>
      </form>
      {error && <p role="alert">{error}</p>}
      {data && (
        <>
          <p>
            {buyer
              ? "Διαδικασίες του φορέα σε όλα τα αντικείμενα"
              : "Ίδιος φορέας και αντικείμενο, μαζί με δαπάνες προβολής"}{" "}
            · έως 100 διαδικασίες
          </p>
          <p>
            {data.as_of} · {data.processes} διαδικασίες {data.limited && "(δείγμα)"} · {data.edges.length} σχέσεις.
            Το ΓΕΜΗ δείχνει την τελευταία παρατήρηση έως την ημερομηνία ελέγχου. Οι καταχωρίσεις της ομάδας
            ελέγχονται με βάση τις ημερομηνίες ισχύος.
          </p>
          <button
            type="button"
            className="button"
            onClick={() => {
              const file = URL.createObjectURL(
                new Blob([JSON.stringify({ path, ...data }, null, 2)], { type: "application/json" }),
              );
              const link = document.createElement("a");
              link.href = file;
              link.download = "network-" + data.as_of + ".json";
              link.click();
              URL.revokeObjectURL(file);
            }}
          >
            Αποθήκευση διαδρομής και πηγών
          </button>
          <p>
            Γνωστοί ανάδοχοι σε {data.coverage.award_processes}/{data.processes} διαδικασίες ·{" "}
            {data.coverage.roles_with_awards} αντιστοιχίσεις ρόλων με πράξεις · ΓΕΜΗ{" "}
            {data.coverage.registry_observed}/{data.coverage.companies} · {data.coverage.candidates} μη
            επιβεβαιωμένες σχέσεις.
          </p>
          <p>Ελέγξτε την κάλυψη πριν συγκρίνετε σύνολα. Οι ομάδες μπορεί να επικαλύπτονται.</p>
          {data.edges.length > 0 && (
            <>
              <nav className={styles.trail} aria-label="Διαδρομή δικτύου">
                {path.map((node) => (
                  <button type="button" key={node} onClick={() => follow(node)}>
                    {node === root ? (buyer ? "Αναθέτουσα αρχή" : "Αρχική διαδικασία") : name(node)}
                  </button>
                ))}
              </nav>
              <div className={styles.graph}>
                {neighbors("target")}
                <div className={styles.focus}>
                  <strong>{name(focus)}</strong>
                  <details>
                    <summary>Ταυτότητα κόμβου</summary>
                    <small>{focus}</small>
                  </details>
                  <button
                    type="button"
                    onClick={() => {
                      setFilter(focus);
                      setView("all");
                    }}
                  >
                    Πηγές κόμβου
                  </button>
                </div>
                {neighbors("origin")}
              </div>
            </>
          )}
          {data.connections.map((c) => (
            <details key={c.subject}>
              <summary>
                Προς διερεύνηση · {name(c.subject)} → {c.companies.map(name).join(", ")} ·{" "}
                {c.decisions.map(name).join(", ")}
              </summary>
              {Object.values(c.paths).map((links, i) => (
                <div key={i}>
                  {links.map((e) => name(e.origin) + " → " + name(e.target) + " (" + e.source + ")").join(" · ")}
                </div>
              ))}
            </details>
          ))}
          {data.findings.map((f, i) => (
            <article key={i}>
              {bidLabel(f.kind)} · {name(f.subject)} → {f.targets.map(name).join(", ")}
              {f.cases != null && " · " + f.cases + " περιπτώσεις"}
              {f.valued != null && " · " + f.valued + " με γνωστή καθαρή αξία"}
              {f.net_eur != null && " · " + Number(f.net_eur).toLocaleString("el-GR") + " €"}
              {f.discount != null && " · " + f.discount + "% / " + f.peer + "%"}
            </article>
          ))}
          {data.repeated_roles.map((r) => (
            <div key={r.actor + r.role + r.company}>
              {name(r.actor)} · {bidLabel(r.role)} · {name(r.company)} σε {r.with_company}/{r.covered} διαδικασίες
              με γνωστό ανάδοχο στο δείγμα
            </div>
          ))}
          <h4>Πηγές και χρονολόγιο σχέσεων</h4>
          <div className={styles.grid}>
            <label>
              Φίλτρο ονόματος, ΑΦΜ ή ρόλου{" "}
              <input type="search" value={filter} onChange={(e) => setFilter(e.target.value)} />
            </label>
            <label>
              Σχέσεις
              <select value={view} onChange={(e) => setView(e.target.value)}>
                <option value="all">Όλες οι καταγραφές</option>
                <option value="roles">Δημόσια αξιώματα και αποφάσεις</option>
                <option value="verified">Τεκμηριωμένες ή επίσημες</option>
                <option value="candidate">Ανεπιβεβαίωτες</option>
              </select>
            </label>
          </div>
          <p role="status">{visible.length} σχέσεις · Η συνύπαρξη προσώπων ή γεγονότων δεν τεκμηριώνει επιρροή.</p>
          {data.events?.length > 0 && (
            <details>
              <summary>Δημόσια γεγονότα · {data.events.length}</summary>
              {data.events.map((event) => (
                <article key={event.seq}>
                  {event.occurred} · {bidLabel(event.category)} · {event.title}
                  <div>Πηγή · {event.source}</div>
                  <button type="button" className="button" onClick={() => follow(event.process_id)}>
                    {name(event.process_id)}
                  </button>
                </article>
              ))}
            </details>
          )}
          <div
            style={{ maxHeight: 420, overflow: "auto" }}
            tabIndex={0}
            role="region"
            aria-label="Σχέσεις κατά ημερομηνία"
          >
            {visible
              .sort((a, b) => (b.start || b.observed || "").localeCompare(a.start || a.observed || ""))
              .map((e, i) => (
                <article key={i}>
                  <button type="button" onClick={() => follow(e.origin)}>
                    {name(e.origin)}
                  </button>{" "}
                  → {bidLabel(e.role)} {e.share != null && e.share + "%"} →{" "}
                  <button type="button" onClick={() => follow(e.target)}>
                    {name(e.target)}
                  </button>
                  <div>
                    {e.start || "—"} έως {e.end || "—"} · {e.region} ·{" "}
                    <strong className={e.state === "CANDIDATE" ? styles.candidate : ""}>{bidLabel(e.state)}</strong>{" "}
                    ·{" "}
                    {e.source.startsWith("https://") ? (
                      <a href={e.source} rel="noreferrer" target="_blank">
                        Πηγή
                      </a>
                    ) : e.role === "BUYER" ? (
                      <a href={"/processes/" + e.target}>Διαδικασία</a>
                    ) : (
                      <span>Πηγή · {e.source}</span>
                    )}
                  </div>
                  <details>
                    <summary>Λεπτομέρειες πηγής</summary>
                    <small>
                      {e.origin} → {e.target} · {e.locality} · Πράξη {e.act || "—"} · {e.lot ? lotName(e.lot) : "—"}{" "}
                      · σελ. {e.page || "—"} · Παρατήρηση {e.observed?.slice(0, 10) || "—"}
                    </small>
                  </details>
                </article>
              ))}
            {data.locations
              .filter((c) => c.observed)
              .map((c) => (
                <div key={c.company}>
                  {name(c.company)} · Έδρα {c.registered} {c.region} · {c.observed.slice(0, 10)}
                </div>
              ))}
          </div>
        </>
      )}
    </details>
  );
}
