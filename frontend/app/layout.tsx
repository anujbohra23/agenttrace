import type { Metadata } from "next";
import { Inter, JetBrains_Mono } from "next/font/google";
import Sidebar, { MobileNav } from "@/components/Sidebar";
import { AuthGate, ReauthDialog, SessionExpiredDialog } from "@/components/auth/Session";
import { AuthProvider } from "@/lib/auth";
import "./globals.css";

// S1.3b: every page is rendered per request so middleware.ts can give each response a fresh CSP nonce.
export const dynamic = "force-dynamic";

const inter = Inter({ subsets: ["latin"], variable: "--font-inter" });
const mono = JetBrains_Mono({ subsets: ["latin"], variable: "--font-mono" });

export const metadata: Metadata = {
  title: "AgentTrace",
  description: "Run agents, inspect their traces, evaluate them, diagnose failures and compare experiments.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${inter.variable} ${mono.variable}`}>
      <body className="font-sans antialiased">
        <AuthProvider>
          <div className="flex min-h-screen">
            <Sidebar />
            <div className="min-w-0 flex-1">
              <MobileNav />
              <main className="px-4 py-6 md:px-8 lg:px-10"><AuthGate>{children}</AuthGate></main>
            </div>
          </div>
          <SessionExpiredDialog />
          <ReauthDialog />
        </AuthProvider>
      </body>
    </html>
  );
}
