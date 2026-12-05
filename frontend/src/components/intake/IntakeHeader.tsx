"use client";

import { ErrorBanner } from "@/components/layout/ErrorBanner";
import type { HealthResponse } from "@/lib/types";

interface IntakeHeaderProps {
  health: HealthResponse | null;
  healthLoading: boolean;
  healthError: unknown;
  onRefreshHealth: () => void;
}

export function IntakeHeader({
  health,
  healthLoading,
  healthError,
  onRefreshHealth,
}: IntakeHeaderProps) {
  void health;

  return (
    <section
      aria-labelledby="intake-hero-heading"
      className="space-y-4 pb-1 pt-2"
    >
      <div className="max-w-3xl space-y-3">
        <h1
          id="intake-hero-heading"
          className="text-prism-title tracking-tight"
        >
          DPR Engineering Verification
        </h1>
        <p className="text-lg font-medium leading-relaxed text-[#2E4F6B]">
          Audit NHAI Detailed Project Reports across alignment geometry,
          typical cross-sections, pavement specifications, and BOQ schedules
          with source-linked verification.
        </p>
      </div>

      {healthError && !healthLoading ? (
        <ErrorBanner
          error={healthError}
          title="Verification Service Unreachable"
          onRetry={onRefreshHealth}
        />
      ) : null}
    </section>
  );
}
