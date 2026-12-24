"use client";

import { usePathname } from "next/navigation";
import { Suspense, type ReactNode } from "react";
import { AppSidebar } from "@/components/app-sidebar";

// Pages that stand on their own, without the workspace sidebar.
const STANDALONE = ["/login", "/callback", "/pricing", "/status", "/help"];

/** The sidebar and one main landmark around every signed-in page. */
export function AppFrame({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  if (STANDALONE.some((route) => pathname === route || pathname.startsWith(`${route}/`))) return children;
  return (
    <div className="procintel-shell">
      <a href="#app-content" className="skip-link">
        Μετάβαση στο περιεχόμενο
      </a>
      <Suspense fallback={<div className="app-sidebar" />}>
        <AppSidebar />
      </Suspense>
      <main id="app-content" className="app-frame-content">
        {children}
      </main>
    </div>
  );
}
