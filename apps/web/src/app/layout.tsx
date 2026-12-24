import type { Metadata } from "next";
import type { ReactNode } from "react";
import { AuthGate } from "@/components/auth-gate";
import { AppFrame } from "@/components/app-frame";
import { Providers } from "@/lib/providers";
import "leaflet/dist/leaflet.css";
import "./globals.css";

// Per-request rendering lets Next attach the CSP nonce supplied by proxy.ts
// to every framework and application script.
export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Procintel",
  description: "Πληροφόρηση για τους δημόσιους διαγωνισμούς στην Ελλάδα",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: ReactNode;
}>) {
  return (
    <html lang="el">
      <body>
        <Providers>
          <AuthGate>
            <div className="site-main">
              <AppFrame>{children}</AppFrame>
            </div>
          </AuthGate>
        </Providers>
      </body>
    </html>
  );
}
