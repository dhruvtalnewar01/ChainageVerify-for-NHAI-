"use client";

import { Suspense, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import {
  Compass,
  Files,
  Loader2,
  Play,
  RefreshCw,
} from "lucide-react";
import { PipelineProgress } from "@/components/intake/PipelineProgress";
import { EmptyState } from "@/components/layout/EmptyState";
import { ErrorBanner } from "@/components/layout/ErrorBanner";
import { RouteErrorBoundary } from "@/components/layout/RouteErrorBoundary";
import {
  SkeletonRows,
  SkeletonStatCards,
} from "@/components/layout/SkeletonRows";
import { EvidenceDrawer } from "@/components/workbench/EvidenceDrawer";
import { ExportMenu } from "@/components/workbench/ExportMenu";
import {
  FindingsTable,
  type FindingsFilterState,
} from "@/components/workbench/FindingsTable";
import { SeveritySummaryBar } from "@/components/workbench/SeveritySummaryBar";
import {
  fetchFindingEvidence,
  fetchProjectDetail,
  fetchProjectFindings,
  triggerAudit,
} from "@/lib/api";
import {
  formatBytesToMb,
  formatIrcLabel,
  formatTerrainLabel,
} from "@/lib/format";
import type {
  FindingDetailDTO,
  ProjectDetail,
  SeverityType,
} from "@/lib/types";

const INITIAL_FILTERS: FindingsFilterState = {
  q: "",
  severity: "",
  suite: "",
  review_status: "",
  provenance_verified: "true",
  page: 1,
  page_size: 50,
};

function WorkbenchContent() {
  const params = useParams<{ id: string }>();
  const searchParams = useSearchParams();
  const projectId = decodeURIComponent(params.id);
  const requestedFindingId = searchParams.get("findingId");

  const [project, setProject] = useState<ProjectDetail | null>(null);
  const [projectLoading, setProjectLoading] = useState(true);
  const [projectError, setProjectError] = useState<unknown>(null);

  const [findings, setFindings] = useState<FindingDetailDTO[]>([]);
  const [totalFindings, setTotalFindings] = useState(0);
  const [findingsLoading, setFindingsLoading] = useState(false);
  const [findingsError, setFindingsError] = useState<unknown>(null);

  const [filters, setFilters] = useState<FindingsFilterState>(INITIAL_FILTERS);
  const [selectedFinding, setSelectedFinding] =
    useState<FindingDetailDTO | null>(null);
  const [deepLinkedFinding, setDeepLinkedFinding] =
    useState<FindingDetailDTO | null>(null);
  const [dismissedDeepLink, setDismissedDeepLink] = useState(false);

  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [startingAudit, setStartingAudit] = useState(false);
  const [actionError, setActionError] = useState<unknown>(null);

  const applyProjectDetail = useCallback((detail: ProjectDetail) => {
    setProject(detail);
    if (
      detail.latest_audit &&
      (detail.latest_audit.status === "QUEUED" ||
        detail.latest_audit.status === "RUNNING")
    ) {
      setActiveRunId(detail.latest_audit.id);
    } else {
      setActiveRunId(null);
    }
  }, []);

  const refreshProject = useCallback(async () => {
    setProjectLoading(true);
    setProjectError(null);
    try {
      const detail = await fetchProjectDetail(projectId);
      applyProjectDetail(detail);
    } catch (err) {
      setProjectError(err);
    } finally {
      setProjectLoading(false);
    }
  }, [projectId, applyProjectDetail]);

  const refreshFindings = useCallback(async () => {
    setFindingsLoading(true);
    setFindingsError(null);
    try {
      const res = await fetchProjectFindings(projectId, filters);
      setFindings(res.items);
      setTotalFindings(res.total);
    } catch (err) {
      setFindingsError(err);
    } finally {
      setFindingsLoading(false);
    }
  }, [projectId, filters]);

  useEffect(() => {
    let cancelled = false;
    fetchProjectDetail(projectId)
      .then((detail) => {
        if (!cancelled) {
          applyProjectDetail(detail);
          setProjectError(null);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setProjectError(err);
        }
      })
      .finally(() => {
        if (!cancelled) {
          setProjectLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [projectId, applyProjectDetail]);

  const latestAuditId = project?.latest_audit?.id ?? null;
  const latestAuditStatus = project?.latest_audit?.status ?? null;

  useEffect(() => {
    if (!latestAuditId) {
      return;
    }
    let cancelled = false;
    fetchProjectFindings(projectId, filters)
      .then((res) => {
        if (!cancelled) {
          setFindings(res.items);
          setTotalFindings(res.total);
          setFindingsError(null);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setFindingsError(err);
        }
      })
      .finally(() => {
        if (!cancelled) {
          setFindingsLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [projectId, latestAuditId, latestAuditStatus, filters]);

  useEffect(() => {
    if (!requestedFindingId || dismissedDeepLink || selectedFinding) {
      return;
    }
    if (findings.some((f) => f.id === requestedFindingId)) {
      return;
    }
    let cancelled = false;
    fetchFindingEvidence(requestedFindingId)
      .then((res) => {
        if (!cancelled && res.finding.project_id === projectId) {
          setDeepLinkedFinding(res.finding);
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [requestedFindingId, dismissedDeepLink, selectedFinding, findings, projectId]);

  const handleStartAudit = async (forceReextract = false) => {
    setActionError(null);
    setStartingAudit(true);
    try {
      const res = await triggerAudit(projectId, {
        force_reextract: forceReextract,
        enable_cad_tile_sniper: true,
      });
      if (res.status === "QUEUED" || res.status === "RUNNING") {
        setActiveRunId(res.audit_run_id);
      } else {
        setActiveRunId(null);
      }
      await refreshProject();
      if (res.status === "FAILED") {
        setActionError(
          new Error(
            "Verification pipeline reported a failure. Inspect latest run details and retry."
          )
        );
      }
    } catch (err) {
      setActionError(err);
    } finally {
      setStartingAudit(false);
    }
  };

  const handlePipelineFinished = useCallback(
    (finalStage: "COMPLETE" | "FAILED") => {
      setActiveRunId(null);
      if (finalStage === "FAILED") {
        setActionError(
          new Error(
            "Verification pipeline reported a failure. Inspect latest run details and retry."
          )
        );
      }
      void refreshProject();
      void refreshFindings();
    },
    [refreshProject, refreshFindings]
  );

  const handleReviewSaved = (updated: FindingDetailDTO) => {
    setSelectedFinding(updated);
    setFindings((prev) =>
      prev.map((item) => (item.id === updated.id ? updated : item))
    );
    void fetchProjectDetail(projectId)
      .then((fresh) => setProject(fresh))
      .catch(() => undefined);
  };

  const handleFiltersChange = (patch: Partial<FindingsFilterState>) => {
    setFindingsLoading(true);
    setFilters((prev) => ({ ...prev, ...patch }));
  };

  const handleResetFilters = () => {
    setFindingsLoading(true);
    setFilters(INITIAL_FILTERS);
  };

  const handleSeverityCardClick = (sev: SeverityType | "") => {
    setFindingsLoading(true);
    setFilters((prev) => ({ ...prev, severity: sev, page: 1 }));
  };

  if (projectLoading && !project) {
    return (
      <div className="mx-auto max-w-[1360px] space-y-6 px-4 py-8 sm:px-6 lg:px-8">
        <div className="skeleton h-12 w-2/5 animate-pulse rounded-xl bg-[#D5E1E8]/85" />
        <SkeletonStatCards count={5} />
        <SkeletonRows rows={6} columns={6} />
      </div>
    );
  }

  if (projectError || !project) {
    return (
      <div className="mx-auto max-w-[1360px] space-y-6 px-4 py-8 sm:px-6 lg:px-8">
        <ErrorBanner
          error={projectError}
          title="Unable to Load DPR Project"
          onRetry={() => void refreshProject()}
        />
      </div>
    );
  }

  const latestAudit = project.latest_audit;
  const isRunning =
    activeRunId !== null ||
    latestAudit?.status === "QUEUED" ||
    latestAudit?.status === "RUNNING";
  const hasCompletedAudit =
    latestAudit?.status === "COMPLETED" || project.severity_tally.total > 0;

  const effectiveSelectedFinding =
    selectedFinding ??
    (!dismissedDeepLink && requestedFindingId
      ? findings.find((f) => f.id === requestedFindingId) ?? deepLinkedFinding
      : null);

  return (
    <div className="mx-auto max-w-[1360px] space-y-8 px-4 py-8 sm:px-6 lg:px-8">
      {/* Header Bar */}
      <div className="liquid-glass-section liquid-hover-panel space-y-4 rounded-2xl p-6">
        <nav
          aria-label="Breadcrumb"
          className="breadcrumbs overflow-visible text-sm font-semibold text-[#2E4F6B]"
        >
          <ul className="flex-wrap gap-y-1">
            <li>
              <Link href="/" className="text-[#08131F] hover:text-[#2E4F6B]">
                Workspace
              </Link>
            </li>
            <li className="text-[#2E4F6B]">{project.name}</li>
          </ul>
        </nav>

        <div className="flex flex-col gap-5 xl:flex-row xl:items-end xl:justify-between">
          <div className="space-y-2.5">
            <h1 className="text-prism-title">{project.name}</h1>
            <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-base font-medium text-[#08131F]">
              <span>
                {formatIrcLabel(
                  project.detected_irc_standard ?? project.irc_standard
                )}
              </span>
              <span aria-hidden="true" className="text-[#5F7F98]">
                ·
              </span>
              <span className="text-[#2E4F6B]">
                Terrain: {formatTerrainLabel(project.terrain_class)}
              </span>
              <span aria-hidden="true" className="text-[#5F7F98]">
                ·
              </span>
              <span className="tabular-mono text-[#16314A]">
                {project.manifest_counts.total_files} files (
                {formatBytesToMb(project.manifest_counts.total_size_bytes)})
              </span>
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <button
              type="button"
              disabled={isRunning || startingAudit}
              onClick={() => void handleStartAudit(Boolean(latestAudit))}
              data-testid="run-audit-btn"
              className="btn liquid-glass-btn-primary liquid-hover-btn min-h-[44px] px-5 text-base font-semibold text-[#F5F9FB] disabled:opacity-60"
            >
              {startingAudit || isRunning ? (
                <>
                  <Loader2
                    className="h-4 w-4 animate-spin"
                    strokeWidth={1.8}
                    aria-hidden="true"
                  />
                  <span>Audit Running...</span>
                </>
              ) : latestAudit ? (
                <>
                  <RefreshCw className="h-4 w-4" strokeWidth={1.8} aria-hidden="true" />
                  <span>Re-run Audit</span>
                </>
              ) : (
                <>
                  <Play className="h-4 w-4" strokeWidth={1.8} aria-hidden="true" />
                  <span>Run Full Verification</span>
                </>
              )}
            </button>

            <Link
              href={`/projects/${encodeURIComponent(project.id)}/corridor`}
              className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] px-4 text-base font-semibold text-[#08131F]"
            >
              <Compass className="h-4 w-4 text-[#2E4F6B]" strokeWidth={1.8} aria-hidden="true" />
              <span>Corridor 3D</span>
            </Link>

            <Link
              href={`/projects/${encodeURIComponent(project.id)}/manifest`}
              className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] px-4 text-base font-semibold text-[#08131F]"
            >
              <Files className="h-4 w-4 text-[#2E4F6B]" strokeWidth={1.8} aria-hidden="true" />
              <span>Manifest</span>
            </Link>

            <ExportMenu
              projectId={project.id}
              disabled={!hasCompletedAudit}
              onError={(err) => setActionError(err)}
            />
          </div>
        </div>
      </div>

      {actionError ? (
        <ErrorBanner
          error={actionError}
          title="Verification Action Error"
          onRetry={() => setActionError(null)}
          retryLabel="Dismiss"
        />
      ) : null}

      {latestAudit?.status === "FAILED" && latestAudit.error_message && !isRunning ? (
        <ErrorBanner
          error={latestAudit.error_message}
          title="Latest Audit Failed"
          onRetry={() => void handleStartAudit(true)}
          retryLabel="Retry Verification"
        />
      ) : null}

      {isRunning && activeRunId ? (
        <PipelineProgress
          projectId={project.id}
          runId={activeRunId}
          initialStage={latestAudit?.current_stage}
          initialProgress={latestAudit?.progress_pct ?? 0}
          onFinished={handlePipelineFinished}
        />
      ) : null}

      {/* Pre-Audit Empty State vs. Audited Workbench */}
      {!latestAudit && !isRunning ? (
        <EmptyState
          icon={Play}
          title="Package profiled and ready for deterministic verification"
          description={`${project.manifest_counts.total_files} deliverables (${formatBytesToMb(
            project.manifest_counts.total_size_bytes
          )}) are cataloged with ${
            project.manifest_counts.scanned_pages_total
          } scanned pages detected. Launch verification to run Suites A through E with source-linked verification.`}
          action={
            <button
              type="button"
              disabled={startingAudit}
              onClick={() => void handleStartAudit(Boolean(latestAudit))}
              className="btn liquid-glass-btn-primary liquid-hover-btn min-h-[44px] px-6 text-base font-semibold text-[#F5F9FB]"
            >
              <Play className="h-4 w-4" strokeWidth={2} aria-hidden="true" />
              <span>Run Verification Audit</span>
            </button>
          }
          testId="pre-audit-empty-state"
        />
      ) : null}

      {hasCompletedAudit ? (
        <>
          <SeveritySummaryBar
            tally={project.severity_tally}
            activeSeverity={filters.severity}
            onSelectSeverity={handleSeverityCardClick}
          />

          {findingsError ? (
            <ErrorBanner
              error={findingsError}
              title="Unable to Load Findings"
              onRetry={() => void refreshFindings()}
            />
          ) : (
            <FindingsTable
              items={findings}
              total={totalFindings}
              loading={findingsLoading}
              filters={filters}
              selectedFindingId={effectiveSelectedFinding?.id ?? null}
              onFiltersChange={handleFiltersChange}
              onResetFilters={handleResetFilters}
              onSelectFinding={(item) => setSelectedFinding(item)}
            />
          )}
        </>
      ) : null}

      <EvidenceDrawer
        finding={effectiveSelectedFinding}
        projectId={project.id}
        onClose={() => {
          setSelectedFinding(null);
          setDismissedDeepLink(true);
        }}
        onReviewSaved={handleReviewSaved}
      />
    </div>
  );
}

export default function ProjectWorkbenchPage() {
  return (
    <RouteErrorBoundary title="Workbench Rendering Error">
      <Suspense
        fallback={
          <div className="mx-auto max-w-[1360px] space-y-6 px-4 py-8 sm:px-6 lg:px-8">
            <SkeletonStatCards count={5} />
            <SkeletonRows rows={6} columns={6} />
          </div>
        }
      >
        <WorkbenchContent />
      </Suspense>
    </RouteErrorBoundary>
  );
}
