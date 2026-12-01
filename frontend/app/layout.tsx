import type { Metadata } from "next";
import { cookies } from "next/headers";
import { Inter, JetBrains_Mono } from "next/font/google";
import Sidebar, { MobileNav } from "@/components/Sidebar";
import AppChrome from "@/components/AppChrome";
import { AuthGate, ReauthDialog, SessionExpiredDialog } from "@/components/auth/Session";
import { AuthProvider } from "@/lib/auth";
import { parseTheme, THEME_COOKIE, themeAttribute } from "@/lib/theme";
import "./globals.css";

// S1.3b: every page is rendered per request so middleware.ts can give each response a fresh CSP nonce.
export const dynamic = "force-dynamic";

const inter = Inter({ subsets: ["latin"], variable: "--font-inter" });
const mono = JetBrains_Mono({ subsets: ["latin"], variable: "--font-mono" });

export const metadata: Metadata = {
  title: "AgentTrace",
  description: "Observe agents, evaluate them, review improvements and check release readiness.",
};

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  // W0: the theme preference is a first-party cookie, read here so the first paint already has the right theme.
  const theme = themeAttribute(parseTheme((await cookies()).get(THEME_COOKIE)?.value));
  return (
    <html lang="en" className={`${inter.variable} ${mono.variable}`} data-theme={theme}>
      <body className="font-sans antialiased">
        <a href="#main" className="sr-only z-50 rounded-lg bg-accent px-3 py-2 text-sm font-medium text-on-accent focus:not-sr-only focus:fixed focus:left-3 focus:top-3">
          Skip to content
        </a>
        <AuthProvider>
          <div className="flex min-h-screen">
            <Sidebar />
            <div className="min-w-0 flex-1">
              <MobileNav />
              <main id="main" tabIndex={-1} className="mx-auto max-w-[1600px] px-4 py-6 outline-none md:px-8 lg:px-10">
                <AuthGate><AppChrome />{children}</AuthGate>
              </main>
            </div>
          </div>
          <SessionExpiredDialog />
          <ReauthDialog />
        </AuthProvider>
      </body>
    </html>
  );
}
