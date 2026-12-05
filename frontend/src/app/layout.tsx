import { Suspense } from "react";
import type { Metadata } from "next";
import { Inter, JetBrains_Mono } from "next/font/google";
import "./globals.css";
import { VerificationAssistant } from "@/components/chat/VerificationAssistant";
import { PointerSpecularTracker } from "@/components/layout/PointerSpecularTracker";
import { TopNav } from "@/components/layout/TopNav";

const inter = Inter({
  subsets: ["latin"],
  weight: ["500", "600", "700", "800"],
  variable: "--font-inter",
  display: "swap",
});

const jetbrainsMono = JetBrains_Mono({
  subsets: ["latin"],
  weight: ["500", "600", "700"],
  variable: "--font-jetbrains-mono",
  display: "swap",
});

export const metadata: Metadata = {
  title: "ChainageVerify | National Highway DPR Verification Workbench",
  description:
    "Deterministic IRC/MoRTH compliance checking, cross-document schedule reconciliation, and evidence-grounded technical scrutiny for highway DPRs.",
  icons: {
    icon: "/brand-logo.png",
  },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="en"
      data-theme="chainage-light"
      className={`${inter.variable} ${jetbrainsMono.variable}`}
    >
      <body className="min-h-screen text-[#08131F] antialiased">
        <PointerSpecularTracker />
        <a
          href="#main-content"
          className="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-50 focus:rounded-lg focus:bg-[#16314A] focus:px-4 focus:py-2.5 focus:text-base focus:font-semibold focus:text-[#F5F9FB]"
        >
          Skip to main content
        </a>
        <TopNav />
        <main id="main-content" className="min-h-[calc(100vh-72px)]">
          {children}
        </main>
        <Suspense fallback={null}>
          <VerificationAssistant />
        </Suspense>
      </body>
    </html>
  );
}
