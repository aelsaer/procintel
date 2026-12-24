"use client";

import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { useCustom } from "@refinedev/core";
import { Activity, BarChart3, Bell, BellRing, Building2, FileSearch, Landmark, Menu, RefreshCw, Route, Trophy, UsersRound, X } from "lucide-react";
import { useState, type MouseEvent, type ReactNode } from "react";

type Item = { view: string; label: string; icon: typeof Bell };

// The workspace views live at /?view=…, so every page can link to them and the
// browser's back button walks through them.
const ITEMS: Item[] = [
  { view: "opportunities", label: "Ευκαιρίες", icon: BellRing },
  { view: "competitors", label: "Ανταγωνισμός", icon: UsersRound },
  { view: "analytics", label: "Αναλύσεις", icon: BarChart3 },
  { view: "archive", label: "Αρχείο", icon: FileSearch },
  { view: "alerts", label: "Ειδοποιήσεις", icon: Bell },
  { view: "frameworks", label: "Συμφωνίες-πλαίσιο", icon: Route },
  { view: "home", label: "Εταιρικό προφίλ", icon: Building2 },
];

// Which sidebar entry a detail page belongs to.
function sectionFor(pathname: string, view: string | null, query: string | null): string {
  if (pathname === "/") return query ? "archive" : view ?? "opportunities";
  if (pathname.startsWith("/processes")) return "opportunities";
  if (pathname.startsWith("/companies")) return "competitors";
  if (pathname.startsWith("/buyers")) return "analytics";
  if (pathname.startsWith("/contracts")) return "archive";
  if (pathname.startsWith("/markets")) return "markets";
  if (pathname.startsWith("/settings")) return "home";
  return "";
}

export function viewHref(view: string): string {
  return view === "opportunities" ? "/" : `/?view=${view}`;
}

export function AppSidebar(): ReactNode {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const active = sectionFor(pathname, searchParams.get("view"), searchParams.get("q"));
  const health = useCustom<{ status: string }>({ url: "/health", method: "get", queryOptions: { retry: 1, refetchInterval: 60_000 } });
  const status = health.query.isSuccess ? "online" : health.query.isLoading ? "checking" : "offline";
  // On a phone the menu folds behind one button; the current section stays in view.
  const [menuOpen, setMenuOpen] = useState(false);
  // On the home page a view is only a search parameter: switch it in place,
  // without asking the server for the page again.
  function switchInPlace(event: MouseEvent<HTMLAnchorElement>, href: string) {
    if (pathname !== "/" || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return;
    event.preventDefault();
    window.history.pushState(null, "", href);
  }
  const current = active === "markets" ? "Αγορές ανά αντικείμενο" : ITEMS.find((item) => item.view === active)?.label ?? "";

  return (
    <header className="app-sidebar">
      <div className="sidebar-brand">
        <span className="brand-mark">
          <Landmark size={18} aria-hidden="true" />
        </span>
        <span>
          Procintel
          <small>Δημόσιες συμβάσεις</small>
        </span>
        {current && <span className="sidebar-current">{current}</span>}
        <button type="button" className="sidebar-menu-toggle" aria-expanded={menuOpen} aria-controls="main-navigation" onClick={() => setMenuOpen(!menuOpen)}>
          {menuOpen ? <X size={18} aria-hidden="true" /> : <Menu size={18} aria-hidden="true" />}
          <span>Μενού</span>
        </button>
      </div>
      <nav id="main-navigation" className="sidebar-nav" aria-label="Κύρια πλοήγηση" data-open={menuOpen ? "true" : "false"} onClick={() => setMenuOpen(false)}>
        {ITEMS.map(({ view, label, icon: Icon }) => (
          <Link key={view} href={viewHref(view)} onClick={(event) => switchInPlace(event, viewHref(view))} className={`sidebar-link${active === view ? " is-active" : ""}`} aria-current={active === view ? "page" : undefined}>
            <Icon size={18} aria-hidden="true" />
            <span>{label}</span>
          </Link>
        ))}
        <Link href="/markets" className={`sidebar-link${active === "markets" ? " is-active" : ""}`} aria-current={active === "markets" ? "page" : undefined}>
          <Trophy size={18} aria-hidden="true" />
          <span>Αγορές ανά αντικείμενο</span>
        </Link>
      </nav>
      <div className="sidebar-status">
        <Activity size={16} aria-hidden="true" />
        <span>{status === "online" ? "Σύνδεση ενεργή" : status === "checking" ? "Έλεγχος σύνδεσης…" : "Χωρίς σύνδεση"}</span>
        <button type="button" onClick={() => void health.query.refetch()} aria-label="Έλεγχος σύνδεσης">
          <RefreshCw size={14} aria-hidden="true" />
        </button>
      </div>
    </header>
  );
}
