"use client";

import { Suspense, useCallback, useEffect, useState } from "react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import { ArrowLeft, ArrowUpRight, MapPinOff, MessageSquareText } from "lucide-react";
import {
  dispatchAssistantContext,
  dispatchOpenAssistant,
} from "@/components/chat/VerificationAssistant";
import { CorridorFallback2D } from "@/components/corridor/CorridorFallback2D";
import { EmptyState } from "@/components/layout/EmptyState";
import { ErrorBanner } from "@/components/layout/ErrorBanner";
import { RouteErrorBoundary } from "@/components/layout/RouteErrorBoundary";
import { fetchProjectCorridor, fetchProjectDetail } from "@/lib/api";
import {
  formatChainage,
  formatDistanceKm,
  formatReadableText,
  formatSuiteLabel,
  severityStyle,
} from "@/lib/format";
import type {
  CorridorPinDTO,
  CorridorResponse,
  ProjectDetail,
} from "@/lib/types";

const CorridorCanvas3D = dynamic(
  () =>
    import("@/components/corridor/CorridorCanvas3D").then(
      (mod) => mod.CorridorCanvas3D
    ),
  {
    ssr: false,
    loading: () => (
      <div className="drafting-grid flex h-full min-h-[480px] items-center justify-center p-6">
        <div className="skeleton h-10 w-64 animate-pulse rounded-xl bg-[#D5E1E8]/85" />
      </div>
    ),
  }
);

function CorridorInspectorContent() {
  const params = useParams<{ id: string }>();
  const searchParams = useSearchParams();
  const projectId = decodeURIComponent(params.id);
  const requestedFindingId = searchParams.get("findingId");

  const [project, setProject] = useState<ProjectDetail | null>(null);
  const [corridor, setCorridor] = useState<CorridorResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);

  const [selectedPin, setSelectedPin] = useState<CorridorPinDTO | null>(null);
  const [mediaReady, setMediaReady] = useState(false);
  const [prefersReducedMotion, setPrefersReducedMotion] = useState(false);
  const [isNarrowViewport, setIsNarrowViewport] = useState(false);

  useEffect(() => {
    const motionMq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const widthMq = window.matchMedia("(max-width: 767px)");

    const sync = () => {
      setPrefersReducedMotion(motionMq.matches);
      setIsNarrowViewport(widthMq.matches);
      setMediaReady(true);
    };
    sync();

    motionMq.addEventListener("change", sync);
    widthMq.addEventListener("change", sync);
    return () => {
      motionMq.removeEventListener("change", sync);
      widthMq.removeEventListener("change", sync);
    };
  }, []);

  const applyCorridorPayload = useCallback(
    (projData: ProjectDetail, corData: CorridorResponse) => {
      setProject(projData);
      setCorridor(corData);
      if (corData.anomaly_pins.length > 0) {
        const matched = requestedFindingId
          ? corData.anomaly_pins.find(
            (p) => p.finding_id === requestedFindingId
          )
          : null;
        setSelectedPin(matched ?? corData.anomaly_pins[0]);
      } else {
        setSelectedPin(null);
      }
    },
    [requestedFindingId]
  );

  const retryLoad = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [projData, corData] = await Promise.all([
        fetchProjectDetail(projectId),
        fetchProjectCorridor(projectId),
      ]);
      applyCorridorPayload(projData, corData);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  }, [projectId, applyCorridorPayload]);

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      fetchProjectDetail(projectId),
      fetchProjectCorridor(projectId),
    ])
      .then(([projData, corData]) => {
        if (!cancelled) {
          applyCorridorPayload(projData, corData);
          setError(null);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err);
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [projectId, applyCorridorPayload]);

  if (loading || !mediaReady) {
    return (
      <div className="mx-auto max-w-[1360px] space-y-6 px-4 py-8 sm:px-6 lg:px-8">
        <div className="skeleton h-10 w-72 animate-pulse rounded-xl bg-[#D5E1E8]/85" />
        <div className="skeleton h-[520px] w-full animate-pulse rounded-2xl bg-[#E8EFF3]/90" />
      </div>
    );
  }

  if (error || !corridor) {
    return (
      <div className="mx-auto max-w-[1360px] px-4 py-8 sm:px-6 lg:px-8">
        <ErrorBanner
          error={error}
          title="Unable to Load Corridor Alignment"
          onRetry={() => void retryLoad()}
        />
      </div>
    );
  }

  const hasPoints =
    corridor.points.length > 0 ||
    Boolean(corridor.segments && corridor.segments.some((s) => s.length > 0));

  if (!corridor.has_alignment || !hasPoints) {
    return (
      <div className="mx-auto max-w-[1360px] space-y-6 px-4 py-8 sm:px-6 lg:px-8">
        <div className="space-y-2">
          <h1 className="text-prism-title">Corridor Alignment Inspector</h1>
          {project ? (
            <p className="text-base font-bold text-[#2E4F6B]">{project.name}</p>
          ) : null}
        </div>
        <EmptyState
          icon={MapPinOff}
          title="No KMZ alignment file detected in this DPR package"
          description="Upload or include a .kmz or .kml centerline alignment artifact in the DPR folder and run extraction to inspect the highway corridor geometry and discrepancy pins."
          action={
            <div className="flex flex-wrap gap-3">
              <Link
                href={`/projects/${encodeURIComponent(projectId)}/manifest`}
                className="btn liquid-glass-btn-primary liquid-hover-btn min-h-[44px] px-5 text-base font-semibold text-[#F5F9FB]"
              >
                Inspect File Manifest
              </Link>
              <Link
                href={`/projects/${encodeURIComponent(projectId)}`}
                className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] px-5 text-base font-semibold text-[#08131F]"
              >
                Back to Workbench
              </Link>
            </div>
          }
          testId="corridor-empty-state"
        />
      </div>
    );
  }

  const use2DFallback = prefersReducedMotion || isNarrowViewport;
  const fallbackReason = prefersReducedMotion
    ? "Reduced motion preference active; rendering interactive 2D alignment profile."
    : isNarrowViewport
      ? "Compact viewport detected; rendering interactive 2D alignment profile."
      : undefined;

  return (
    <div className="flex min-h-[calc(100vh-68px)] flex-col">
      <div className="liquid-glass-section border-b border-[#5F7F98]/25 px-4 py-4 sm:px-6 lg:px-8">
        <div className="mx-auto flex max-w-[1360px] flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2 text-sm font-semibold text-[#2E4F6B]">
              <Link
                href={`/projects/${encodeURIComponent(projectId)}`}
                className="inline-flex items-center gap-1.5 text-[#08131F] hover:text-[#2E4F6B]"
              >
                <ArrowLeft className="h-4 w-4" strokeWidth={1.8} aria-hidden="true" />
                <span>Workbench</span>
              </Link>
              <span className="text-[#5F7F98]">/</span>
              <span className="text-[#16314A]">{project?.name ?? projectId}</span>
            </div>
            <h1 className="text-prism-title font-bold tracking-tight">
              3D Alignment & Chainage Inspector
            </h1>
          </div>

          <div className="flex flex-wrap items-center gap-6 border-t border-[#5F7F98]/25 pt-2 sm:border-t-0 sm:pt-0">
            <div>
              <p className="text-xs font-bold uppercase tracking-wider text-[#2E4F6B]">
                Geodesic Length
              </p>
              <p className="tabular-mono text-lg font-extrabold text-[#08131F]">
                {formatDistanceKm(corridor.geodesic_length_m)}
              </p>
            </div>
            <div className="border-l border-[#5F7F98]/30 pl-6">
              <p className="text-xs font-bold uppercase tracking-wider text-[#2E4F6B]">
                TCS Intervals
              </p>
              <p className="tabular-mono text-lg font-extrabold text-[#16314A]">
                {corridor.tcs_segments.length}
              </p>
            </div>
          </div>
        </div>
      </div>

      {/* 70 / 30 Split Viewport */}
      <div className="grid flex-1 grid-cols-1 md:grid-cols-[7fr_3fr]">
        <div className="min-h-[480px] border-b border-[#5F7F98]/25 md:border-r md:border-b-0">
          {use2DFallback ? (
            <CorridorFallback2D
              points={corridor.points}
              segments={corridor.segments}
              tcsSegments={corridor.tcs_segments}
              anomalyPins={corridor.anomaly_pins}
              geodesicLengthM={corridor.geodesic_length_m}
              startChainageM={corridor.start_chainage_m ?? 0}
              selectedPinId={selectedPin?.finding_id ?? null}
              onSelectPin={(pin) => setSelectedPin(pin)}
              fallbackReason={fallbackReason}
            />
          ) : (
            <CorridorCanvas3D
              points={corridor.points}
              segments={corridor.segments}
              tcsSegments={corridor.tcs_segments}
              anomalyPins={corridor.anomaly_pins}
              geodesicLengthM={corridor.geodesic_length_m}
              startChainageM={corridor.start_chainage_m ?? 0}
              selectedPinId={selectedPin?.finding_id ?? null}
              onSelectPin={(pin) => setSelectedPin(pin)}
            />
          )}
        </div>

        {/* Right 30% Floating Liquid-Glass Chainage Inspector */}
        <aside
          aria-label="Chainage Inspector Panel"
          className="liquid-glass-section flex flex-col gap-5 p-5"
        >
          <div className="space-y-1 border-b border-[#5F7F98]/25 pb-4">
            <h2 className="text-prism-title text-xl font-bold">
              Chainage Inspector
            </h2>
            <p className="text-sm font-medium text-[#2E4F6B]">
              Select any pin or cluster beacon along the centerline to inspect
              its code discrepancy.
            </p>
          </div>

          {selectedPin ? (
            <div
              data-testid="selected-pin-card"
              className="liquid-glass-card liquid-hover-section space-y-3 rounded-2xl p-4"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span
                  className={`liquid-hover-pop rounded-lg border px-2.5 py-0.5 text-sm font-semibold ${severityStyle(selectedPin.severity).bg
                    } ${severityStyle(selectedPin.severity).text} ${severityStyle(selectedPin.severity).border
                    }`}
                >
                  {selectedPin.severity}
                </span>
                <span className="tabular-mono text-base font-bold text-[#08131F]">
                  {formatChainage(selectedPin.chainage_m)}
                </span>
              </div>

              <div className="space-y-1">
                <p className="tabular-mono text-sm font-semibold text-[#2E4F6B]">
                  {selectedPin.rule_id} | {formatSuiteLabel(selectedPin.suite)}
                </p>
                <p className="text-base font-bold text-[#08131F]">
                  {formatReadableText(selectedPin.title)}
                </p>
                <p className="tabular-mono text-sm font-semibold text-[#16314A]">
                  {formatReadableText(selectedPin.irc_clause_ref)}
                </p>
              </div>

              <div className="tabular-mono liquid-glass-pill rounded-xl px-3 py-2 text-sm font-semibold text-[#08131F]">
                WGS84: {selectedPin.lat.toFixed(5)}, {selectedPin.lon.toFixed(5)}
              </div>

              <div className="space-y-2">
                <Link
                  href={`/projects/${encodeURIComponent(
                    projectId
                  )}?findingId=${encodeURIComponent(selectedPin.finding_id)}`}
                  className="btn liquid-glass-btn-primary liquid-hover-btn min-h-[44px] w-full px-4 text-base font-semibold text-[#F5F9FB]"
                >
                  <span>Open Finding in Workbench</span>
                  <ArrowUpRight className="h-4 w-4" strokeWidth={1.8} aria-hidden="true" />
                </Link>
                <button
                  type="button"
                  onClick={() =>
                    dispatchOpenAssistant({
                      projectId,
                      findingId: selectedPin.finding_id,
                      findingLabel: selectedPin.rule_id,
                    })
                  }
                  className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] w-full px-4 text-sm font-semibold text-[#08131F]"
                >
                  <MessageSquareText className="h-4 w-4 text-[#2E4F6B]" strokeWidth={1.8} aria-hidden="true" />
                  <span>Ask Assistant about {selectedPin.rule_id}</span>
                </button>
              </div>
            </div>
          ) : (
            <div className="liquid-glass-card rounded-2xl p-4 text-sm font-medium text-[#2E4F6B]">
              No chainage-linked anomalies recorded for this corridor yet. Run a
              verification audit from the Workbench to map discrepancies.
            </div>
          )}

          {corridor.anomaly_pins.length > 0 ? (
            <div className="space-y-2">
              <h3 className="text-prism-sub text-base font-bold">
                Corridor Pins ({corridor.anomaly_pins.length})
              </h3>
              <ul className="max-h-72 space-y-2 overflow-y-auto pr-1">
                {corridor.anomaly_pins.map((pin) => {
                  const isSel = selectedPin?.finding_id === pin.finding_id;
                  const sev = severityStyle(pin.severity);
                  return (
                    <li key={pin.finding_id}>
                      <button
                        type="button"
                        onClick={() => {
                          setSelectedPin(pin);
                          dispatchAssistantContext({
                            projectId,
                            findingId: pin.finding_id,
                            findingLabel: pin.rule_id,
                          });
                        }}
                        className={`liquid-hover-btn flex min-h-[44px] w-full items-center justify-between gap-2 rounded-xl border px-3 py-2 text-left ${isSel
                          ? "border-[#16314A] bg-gradient-to-r from-white/95 to-[#E8EFF3]/92 shadow-[0_6px_16px_-8px_rgba(8,19,31,0.22)]"
                          : "liquid-glass-card"
                          }`}
                      >
                        <div className="min-w-0">
                          <p className="tabular-mono text-sm font-bold text-[#08131F]">
                            {formatChainage(pin.chainage_m)} ({pin.rule_id})
                          </p>
                          <p className="truncate text-sm font-medium text-[#2E4F6B]">
                            {pin.title}
                          </p>
                        </div>
                        <span
                          className={`shrink-0 rounded-lg border px-2 py-0.5 text-sm font-semibold ${sev.bg} ${sev.text} ${sev.border}`}
                        >
                          {pin.severity}
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            </div>
          ) : null}

          {corridor.tcs_segments.length > 0 ? (
            <div className="space-y-2 border-t border-[#5F7F98]/25 pt-4">
              <h3 className="text-prism-sub text-base font-bold">
                TCS Intervals ({corridor.tcs_segments.length})
              </h3>
              <ul className="max-h-48 space-y-1.5 overflow-y-auto pr-1">
                {corridor.tcs_segments.map((seg) => (
                  <li
                    key={seg.id}
                    className="liquid-glass-card liquid-hover-pop flex items-center justify-between gap-2 rounded-xl px-3 py-2 text-sm"
                  >
                    <span className="font-bold text-[#08131F]">
                      {seg.tcs_type}
                    </span>
                    <span className="tabular-mono font-medium text-[#2E4F6B]">
                      {formatChainage(seg.start_ch_m)} to{" "}
                      {formatChainage(seg.end_ch_m)}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </aside>
      </div>
    </div>
  );
}

export default function ProjectCorridorPage() {
  return (
    <RouteErrorBoundary title="Corridor Inspector Error">
      <Suspense
        fallback={
          <div className="mx-auto max-w-[1360px] space-y-6 px-4 py-8 sm:px-6 lg:px-8">
            <div className="skeleton h-10 w-72 animate-pulse rounded-xl bg-[#D5E1E8]/85" />
            <div className="skeleton h-[520px] w-full animate-pulse rounded-2xl bg-[#E8EFF3]/90" />
          </div>
        }
      >
        <CorridorInspectorContent />
      </Suspense>
    </RouteErrorBoundary>
  );
}
