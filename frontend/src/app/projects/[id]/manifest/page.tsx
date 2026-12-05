"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { ArrowLeft, FileCheck2, Files } from "lucide-react";
import { EmptyState } from "@/components/layout/EmptyState";
import { ErrorBanner } from "@/components/layout/ErrorBanner";
import { RouteErrorBoundary } from "@/components/layout/RouteErrorBoundary";
import {
  SkeletonRows,
  SkeletonStatCards,
} from "@/components/layout/SkeletonRows";
import { fetchProjectDetail, fetchProjectManifest } from "@/lib/api";
import { formatBytesToMb, parseStatusStyle } from "@/lib/format";
import type { ManifestResponse, ProjectDetail } from "@/lib/types";

function tierLabel(tier: number): string {
  switch (tier) {
    case 1:
      return "Tier 1: Structured";
    case 2:
      return "Tier 2: Schedules";
    case 3:
      return "Tier 3: Reports";
    case 4:
      return "Tier 4: CAD Drawings";
    default:
      return `Tier ${tier}`;
  }
}

function ManifestContent() {
  const params = useParams<{ id: string }>();
  const projectId = decodeURIComponent(params.id);

  const [project, setProject] = useState<ProjectDetail | null>(null);
  const [manifest, setManifest] = useState<ManifestResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);

  const retryLoad = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [projData, manData] = await Promise.all([
        fetchProjectDetail(projectId),
        fetchProjectManifest(projectId),
      ]);
      setProject(projData);
      setManifest(manData);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      fetchProjectDetail(projectId),
      fetchProjectManifest(projectId),
    ])
      .then(([projData, manData]) => {
        if (!cancelled) {
          setProject(projData);
          setManifest(manData);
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
  }, [projectId]);

  if (loading) {
    return (
      <div className="mx-auto max-w-[1360px] space-y-6 px-4 py-8 sm:px-6 lg:px-8">
        <div className="skeleton h-10 w-80 animate-pulse rounded-xl bg-[#D5E1E8]/85" />
        <SkeletonStatCards count={4} />
        <SkeletonRows rows={6} columns={7} />
      </div>
    );
  }

  if (error || !manifest) {
    return (
      <div className="mx-auto max-w-[1360px] px-4 py-8 sm:px-6 lg:px-8">
        <ErrorBanner
          error={error}
          title="Unable to Load Document Manifest"
          onRetry={() => void retryLoad()}
        />
      </div>
    );
  }

  const { summary, files } = manifest;
  const totalPagesAndSheets = files.reduce(
    (sum, item) => sum + (item.page_or_sheet_count || 0),
    0
  );

  return (
    <div className="mx-auto max-w-[1360px] space-y-8 px-4 py-8 sm:px-6 lg:px-8">
      <div className="liquid-glass-section liquid-hover-section flex flex-col gap-4 rounded-2xl p-6 sm:flex-row sm:items-end sm:justify-between">
        <div className="space-y-2">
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
              <li>
                <Link
                  href={`/projects/${encodeURIComponent(projectId)}`}
                  className="text-[#16314A] hover:text-[#08131F]"
                >
                  {project?.name ?? projectId}
                </Link>
              </li>
              <li className="text-[#2E4F6B]">Manifest</li>
            </ul>
          </nav>
          <h1 className="text-prism-title">Document Manifest & Coverage</h1>
          <p className="text-base font-medium text-[#2E4F6B]">
            Artifact classification across Tiers 1 through 4, SHA-256 checksums,
            text-density profiling, and extraction status.
          </p>
        </div>

        <Link
          href={`/projects/${encodeURIComponent(projectId)}`}
          className="btn liquid-glass-btn liquid-hover-btn min-h-[44px] shrink-0 px-4 text-base font-semibold text-[#08131F]"
        >
          <ArrowLeft className="h-4 w-4 text-[#2E4F6B]" strokeWidth={1.8} aria-hidden="true" />
          <span>Back to Workbench</span>
        </Link>
      </div>

      {/* ManifestSummaryCards with daisyUI v5 hover-3d */}
      <section
        aria-label="Manifest coverage summary"
        className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4"
      >
        <div className="hover-3d w-full">
          <div className="liquid-glass-card liquid-hover-3d-glow flex h-full flex-col justify-between rounded-2xl border-t-4 border-t-[#16314A] p-5">
            <span className="text-sm font-bold uppercase tracking-wider text-[#16314A]">
              Total Package Size
            </span>
            <p className="tabular-mono mt-2 text-4xl font-extrabold leading-none text-[#08131F]">
              {formatBytesToMb(summary.total_size_bytes)}
            </p>
            <p className="mt-2 text-sm font-medium text-[#2E4F6B]">
              Across {summary.total_files} profiled deliverables
            </p>
          </div>
          <div /><div /><div /><div /><div /><div /><div /><div />
        </div>

        <div className="hover-3d w-full">
          <div className="liquid-glass-card liquid-hover-3d-glow flex h-full flex-col justify-between rounded-2xl border-t-4 border-t-[#16654A] p-5">
            <span className="text-sm font-bold uppercase tracking-wider text-[#16654A]">
              Parsed Files
            </span>
            <p className="tabular-mono mt-2 text-4xl font-extrabold leading-none text-[#16654A]">
              {summary.parsed_files} / {summary.total_files}
            </p>
            <p className="mt-2 text-sm font-medium text-[#2E4F6B]">
              {summary.partial_files} partial, {summary.failed_files} failed,{" "}
              {summary.pending_files} pending
            </p>
          </div>
          <div /><div /><div /><div /><div /><div /><div /><div />
        </div>

        <div className="hover-3d w-full">
          <div className="liquid-glass-card liquid-hover-3d-glow flex h-full flex-col justify-between rounded-2xl border-t-4 border-t-[#92400E] p-5">
            <span className="text-sm font-bold uppercase tracking-wider text-[#92400E]">
              Scanned Pages Processed
            </span>
            <p className="tabular-mono mt-2 text-4xl font-extrabold leading-none text-[#92400E]">
              {summary.scanned_pages_total}
            </p>
            <p className="mt-2 text-sm font-medium text-[#2E4F6B]">
              Low-density PDF pages requiring OCR extraction
            </p>
          </div>
          <div /><div /><div /><div /><div /><div /><div /><div />
        </div>

        <div className="hover-3d w-full">
          <div className="liquid-glass-card liquid-hover-3d-glow flex h-full flex-col justify-between rounded-2xl border-t-4 border-t-[#2E4F6B] p-5">
            <span className="text-sm font-bold uppercase tracking-wider text-[#2E4F6B]">
              Total Pages &amp; Sheets
            </span>
            <p className="tabular-mono mt-2 text-4xl font-extrabold leading-none text-[#08131F]">
              {totalPagesAndSheets}
            </p>
            <p className="mt-2 text-sm font-medium text-[#2E4F6B]">
              Indexed across PDFs, workbooks, and CAD plates
            </p>
          </div>
          <div /><div /><div /><div /><div /><div /><div /><div />
        </div>
      </section>

      {/* Tier distribution bar with daisyUI v5 hover-3d */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {["1", "2", "3", "4"].map((tKey, idx) => {
          const numColors = [
            "text-[#16314A]",
            "text-[#16654A]",
            "text-[#155E75]",
            "text-[#92400E]",
          ];
          return (
            <div key={tKey} className="hover-3d w-full">
              <div className="liquid-glass-card liquid-hover-3d-glow flex items-center justify-between rounded-xl px-4 py-3.5">
                <span className="text-sm font-bold text-[#08131F]">
                  {tierLabel(Number(tKey))}
                </span>
                <span className={`tabular-mono text-base font-extrabold ${numColors[idx]}`}>
                  {summary.tier_counts[tKey] ?? 0}
                </span>
              </div>
              <div /><div /><div /><div /><div /><div /><div /><div />
            </div>
          );
        })}
      </div>

      {/* ManifestTable */}
      {files.length === 0 ? (
        <EmptyState
          icon={Files}
          title="No files in project manifest"
          description="No supported DPR files were cataloged for this project."
        />
      ) : (
        <div className="liquid-glass-table liquid-hover-panel overflow-hidden rounded-2xl">
          <div className="overflow-x-auto">
            <table
              className="table w-full [&_td]:px-3 [&_th]:px-3"
              data-testid="manifest-table"
            >
              <thead className="bg-gradient-to-r from-white/90 via-[#F4F8FA]/85 to-[#E8EFF3]/80">
                <tr>
                  <th scope="col">File Name</th>
                  <th scope="col">Tier</th>
                  <th scope="col">Artifact Role</th>
                  <th scope="col">Rev</th>
                  <th scope="col">Size</th>
                  <th scope="col">Pages / Sheets</th>
                  <th scope="col">Scanned</th>
                  <th scope="col">Parse Status</th>
                </tr>
              </thead>
              <tbody>
                {files.map((file) => {
                  const st = parseStatusStyle(file.parse_status);
                  return (
                    <tr key={file.id} className="liquid-hover-row bg-white/60">
                      <td className="max-w-[280px]">
                        <div className="space-y-0.5">
                          <div className="flex items-center gap-2">
                            <FileCheck2
                              className="h-4 w-4 shrink-0 text-[#16314A]"
                              strokeWidth={1.8}
                              aria-hidden="true"
                            />
                            <span className="truncate font-bold text-[#08131F]">
                              {file.file_name}
                            </span>
                          </div>
                          <p className="tabular-mono truncate text-sm font-medium text-[#2E4F6B]">
                            {file.rel_path}
                          </p>
                        </div>
                      </td>
                      <td>
                        <span className="tabular-mono liquid-glass-pill liquid-hover-pop whitespace-nowrap rounded-lg border-[#A9BDC9] px-2.5 py-0.5 text-sm font-semibold text-[#08131F]">
                          Tier {file.tier}
                        </span>
                      </td>
                      <td>
                        <span className="text-sm font-semibold text-[#16314A]">
                          {file.artifact_role}
                        </span>
                      </td>
                      <td>
                        <span className="tabular-mono text-sm font-semibold text-[#2E4F6B]">
                          {file.revision_tag || "-"}
                        </span>
                      </td>
                      <td>
                        <span className="tabular-mono whitespace-nowrap font-bold text-[#08131F]">
                          {formatBytesToMb(file.file_size_bytes)}
                        </span>
                      </td>
                      <td>
                        <span className="tabular-mono font-bold text-[#08131F]">
                          {file.page_or_sheet_count}
                        </span>
                      </td>
                      <td>
                        <span
                          className={`tabular-mono font-bold ${
                            file.scanned_page_count > 0
                              ? "text-[#92400E]"
                              : "text-[#2E4F6B]"
                          }`}
                        >
                          {file.scanned_page_count}
                        </span>
                      </td>
                      <td>
                        <span
                          className={`liquid-hover-pop inline-block rounded-lg border px-2.5 py-0.5 text-sm font-semibold ${st.bg} ${st.text} ${st.border}`}
                        >
                          {file.parse_status}
                        </span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}

export default function ProjectManifestPage() {
  return (
    <RouteErrorBoundary title="Manifest View Error">
      <ManifestContent />
    </RouteErrorBoundary>
  );
}
