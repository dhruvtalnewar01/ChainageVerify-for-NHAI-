"use client";

import { useState } from "react";
import Image from "next/image";
import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  BarChart3,
  ClipboardCheck,
  FileStack,
  FolderKanban,
  Menu,
  MessageSquareText,
  Route,
  X,
} from "lucide-react";
import { dispatchOpenAssistant } from "@/components/chat/VerificationAssistant";

export function TopNav() {
  const pathname = usePathname() || "/";
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  const projectMatch = pathname.match(/^\/projects\/([^/]+)/);
  const projectId = projectMatch ? projectMatch[1] : null;

  const isWorkspace = pathname === "/";
  const isBenchmarks = pathname.startsWith("/benchmarks");
  const isWorkbench =
    Boolean(projectId) &&
    !pathname.includes("/corridor") &&
    !pathname.includes("/manifest");
  const isCorridor = Boolean(projectId) && pathname.includes("/corridor");
  const isManifest = Boolean(projectId) && pathname.includes("/manifest");

  const navLinkClass = (active: boolean) =>
    `liquid-hover-btn inline-flex min-h-[44px] items-center gap-2 rounded-xl px-3.5 py-2 text-base font-semibold whitespace-nowrap ${
      active
        ? "liquid-glass-pill border-[#2E4F6B]/55 text-[#08131F] shadow-[0_6px_16px_-8px_rgba(8,19,31,0.22)]"
        : "border border-transparent text-[#2E4F6B] hover:bg-white/75 hover:text-[#08131F]"
    }`;

  const iconClass = (active: boolean) =>
    `h-4 w-4 shrink-0 ${active ? "text-[#16314A]" : "text-[#5F7F98]"}`;

  return (
    <header className="surface-glass sticky top-0 z-40 border-b border-[#5F7F98]/25">
      <div className="mx-auto max-w-[1360px] px-4 sm:px-6 lg:px-8">
        <div className="flex min-h-[68px] items-center justify-between gap-4 py-2">
          <div className="flex shrink-0 items-center">
            <Link
              href="/"
              className="liquid-hover-btn inline-flex min-h-[44px] shrink-0 items-center gap-3 rounded-xl px-2.5 py-1.5 text-[#08131F]"
            >
              <Image
                src="/brand-logo.png"
                alt="ChainageVerify"
                width={40}
                height={35}
                priority
                unoptimized
                className="h-9 w-auto shrink-0 object-contain"
              />
              <span className="shrink-0 whitespace-nowrap pr-1 text-lg font-bold tracking-tight text-[#08131F]">
                ChainageVerify
              </span>
            </Link>
          </div>

          <nav
            aria-label="Primary Navigation"
            className="hidden shrink-0 items-center gap-1.5 md:flex"
          >
            <Link href="/" className={navLinkClass(isWorkspace)}>
              <FolderKanban
                className={iconClass(isWorkspace)}
                strokeWidth={1.75}
                aria-hidden="true"
              />
              <span>Workspace</span>
            </Link>

            {projectId ? (
              <>
                <Link
                  href={`/projects/${projectId}`}
                  className={navLinkClass(isWorkbench)}
                >
                  <ClipboardCheck
                    className={iconClass(isWorkbench)}
                    strokeWidth={1.75}
                    aria-hidden="true"
                  />
                  <span>Workbench</span>
                </Link>
                <Link
                  href={`/projects/${projectId}/corridor`}
                  className={navLinkClass(isCorridor)}
                >
                  <Route
                    className={iconClass(isCorridor)}
                    strokeWidth={1.75}
                    aria-hidden="true"
                  />
                  <span>Corridor 3D</span>
                </Link>
                <Link
                  href={`/projects/${projectId}/manifest`}
                  className={navLinkClass(isManifest)}
                >
                  <FileStack
                    className={iconClass(isManifest)}
                    strokeWidth={1.75}
                    aria-hidden="true"
                  />
                  <span>Manifest</span>
                </Link>
              </>
            ) : null}

            <Link href="/benchmarks" className={navLinkClass(isBenchmarks)}>
              <BarChart3
                className={iconClass(isBenchmarks)}
                strokeWidth={1.75}
                aria-hidden="true"
              />
              <span>Benchmarks</span>
            </Link>

            <button
              type="button"
              onClick={() => dispatchOpenAssistant()}
              data-testid="open-assistant-btn"
              aria-label="Open DPR Scrutiny Assistant"
              className="btn liquid-glass-btn-primary liquid-hover-btn ml-1 inline-flex min-h-[44px] items-center gap-2 rounded-xl px-3.5 text-sm font-semibold whitespace-nowrap text-[#F5F9FB]"
            >
              <MessageSquareText className="h-4 w-4 shrink-0" strokeWidth={1.8} aria-hidden="true" />
              <span>Assistant</span>
            </button>
          </nav>

          <div className="flex shrink-0 items-center gap-2 md:hidden">
            <button
              type="button"
              onClick={() => dispatchOpenAssistant()}
              aria-label="Open DPR Scrutiny Assistant"
              className="btn liquid-glass-btn-primary liquid-hover-btn min-h-[44px] min-w-[44px] px-2.5 text-[#F5F9FB]"
            >
              <MessageSquareText className="h-4 w-4" strokeWidth={1.8} aria-hidden="true" />
            </button>
            <button
              type="button"
              onClick={() => setMobileMenuOpen((prev) => !prev)}
              aria-expanded={mobileMenuOpen}
              aria-label="Toggle navigation menu"
              className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] min-w-[44px] px-2.5 text-[#08131F]"
            >
              {mobileMenuOpen ? (
                <X className="h-5 w-5" strokeWidth={1.8} aria-hidden="true" />
              ) : (
                <Menu className="h-5 w-5" strokeWidth={1.8} aria-hidden="true" />
              )}
            </button>
          </div>
        </div>

        {mobileMenuOpen ? (
          <nav
            aria-label="Mobile Navigation"
            className="flex flex-col gap-1.5 border-t border-[#5F7F98]/20 py-3 md:hidden"
          >
            <Link
              href="/"
              onClick={() => setMobileMenuOpen(false)}
              className={navLinkClass(isWorkspace)}
            >
              <FolderKanban
                className={iconClass(isWorkspace)}
                strokeWidth={1.75}
                aria-hidden="true"
              />
              <span>Workspace</span>
            </Link>

            {projectId ? (
              <>
                <Link
                  href={`/projects/${projectId}`}
                  onClick={() => setMobileMenuOpen(false)}
                  className={navLinkClass(isWorkbench)}
                >
                  <ClipboardCheck
                    className={iconClass(isWorkbench)}
                    strokeWidth={1.75}
                    aria-hidden="true"
                  />
                  <span>Workbench</span>
                </Link>
                <Link
                  href={`/projects/${projectId}/corridor`}
                  onClick={() => setMobileMenuOpen(false)}
                  className={navLinkClass(isCorridor)}
                >
                  <Route
                    className={iconClass(isCorridor)}
                    strokeWidth={1.75}
                    aria-hidden="true"
                  />
                  <span>Corridor 3D</span>
                </Link>
                <Link
                  href={`/projects/${projectId}/manifest`}
                  onClick={() => setMobileMenuOpen(false)}
                  className={navLinkClass(isManifest)}
                >
                  <FileStack
                    className={iconClass(isManifest)}
                    strokeWidth={1.75}
                    aria-hidden="true"
                  />
                  <span>Manifest</span>
                </Link>
              </>
            ) : null}

            <Link
              href="/benchmarks"
              onClick={() => setMobileMenuOpen(false)}
              className={navLinkClass(isBenchmarks)}
            >
              <BarChart3
                className={iconClass(isBenchmarks)}
                strokeWidth={1.75}
                aria-hidden="true"
              />
              <span>Benchmarks</span>
            </Link>
          </nav>
        ) : null}
      </div>
    </header>
  );
}
