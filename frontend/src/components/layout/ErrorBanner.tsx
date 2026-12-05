"use client";

import { AlertTriangle, RefreshCw } from "lucide-react";
import { ApiClientError } from "@/lib/api";

interface ErrorBannerProps {
  error: unknown;
  title?: string;
  onRetry?: () => void;
  retryLabel?: string;
}

export function ErrorBanner({
  error,
  title = "Backend Request Error",
  onRetry,
  retryLabel = "Retry",
}: ErrorBannerProps) {
  const message =
    error instanceof ApiClientError
      ? error.message
      : error instanceof Error
      ? error.message
      : typeof error === "string" && error.trim().length > 0
      ? error
      : "An unexpected verification request error occurred.";

  const statusLabel =
    error instanceof ApiClientError && error.status
      ? `HTTP ${error.status}`
      : null;
  const codeLabel =
    error instanceof ApiClientError && error.code ? error.code : null;

  return (
    <div
      role="alert"
      className="liquid-glass-card liquid-hover-panel flex flex-col gap-3 rounded-2xl border border-[#E5B4B8]/80 bg-[#FDF2F2]/94 p-5 text-[#991B1B] sm:flex-row sm:items-center sm:justify-between"
    >
      <div className="flex items-start gap-3">
        <span className="inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-[#E5B4B8]/70 bg-white/85">
          <AlertTriangle
            className="h-5 w-5 text-[#991B1B]"
            strokeWidth={1.8}
            aria-hidden="true"
          />
        </span>
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-base font-bold text-[#08131F]">{title}</h3>
            {statusLabel ? (
              <span className="tabular-mono text-xs font-semibold uppercase tracking-wide text-[#991B1B]">
                {statusLabel}
              </span>
            ) : null}
            {codeLabel ? (
              <span className="tabular-mono text-xs font-semibold uppercase tracking-wide text-[#2E4F6B]">
                {codeLabel}
              </span>
            ) : null}
          </div>
          <p className="text-base font-medium text-[#08131F]">{message}</p>
        </div>
      </div>

      {onRetry ? (
        <button
          type="button"
          onClick={onRetry}
          className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] shrink-0 px-4 text-sm font-semibold text-[#08131F]"
        >
          <RefreshCw className="h-4 w-4 shrink-0" strokeWidth={1.8} aria-hidden="true" />
          <span>{retryLabel}</span>
        </button>
      ) : null}
    </div>
  );
}
